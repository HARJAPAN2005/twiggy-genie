import json
import os
import secrets
import time
from typing import Literal

from pydantic import BaseModel

import storage
from catalog import Dish, dishes, enrich, fits, restaurants, safe


def clock():
    return time.time()


class Line(Dish):
    quantity: int


class Cart(BaseModel):
    destination: str = ""
    items: list[Line]
    total: int
    restaurant: str | None
    eta_minutes: int
    version: int
    over_budget: bool


class Preview(Cart):
    confirmation_id: str
    expires_at: int
    requires_second_confirmation: bool
    message: str


class Order(Cart):
    order_id: str
    status: Literal[
        "PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED", "CANCELLED"
    ]
    placed_at: float


class Placement(BaseModel):
    placed: bool
    order_id: str | None = None
    order: Order | None = None
    second_confirmation_id: str | None = None
    message: str


def invalidate(s):
    s["version"] += 1
    s["preview"] = None
    s["conversation"] = {}
    s.pop("max_total", None)


def enforce(s, c):
    memory = s["conversation"]
    rules = memory.get("rules", {})
    for cap in (memory.get("cap"), s.get("max_total")):
        if cap is not None and c.total > cap:
            raise ValueError("That would exceed your limit")
    for line in c.items:
        if (
            set(line.allergens).intersection(rules.get("exclude_allergens", []))
            or not fits(dishes[line.id], rules.get("diet", "nonveg"))
            or (rules.get("veg") and line.veg_type != "veg")
            or line.eta_minutes > rules.get("max_eta", 100000)
        ):
            raise ValueError(
                "Cart conflicts with your chat restrictions. Remove the conflicting item."
            )


def cart(s):
    p = s["profile"]
    lines = []
    rid = None
    for did, n in s["cart"].items():
        d = dishes.get(did)
        if not d or not 1 <= n <= 50:
            raise ValueError("Invalid dish or quantity")
        if not safe(d, p):
            raise ValueError("Blocked by your diet or allergen settings")
        if rid and d["restaurant_id"] != rid:
            raise ValueError("Choose one restaurant per order")
        rid = d["restaurant_id"]
        r = restaurants[rid]
        if r["city"] != p["city"] or not r["is_open"]:
            raise ValueError("Restaurant closed or outside your delivery city")
        lines.append(Line(**enrich(d, p).model_dump(), quantity=n))
    total = sum(i.price * i.quantity for i in lines)
    return Cart(
        destination=f"{p['address']} · {p['city']} · "
        + ("city-centre ETA" if p.get("lat") is None else "pinned ETA"),
        items=lines,
        total=total,
        restaurant=restaurants[rid]["name"] if rid else None,
        eta_minutes=max((i.eta_minutes for i in lines), default=0),
        version=s["version"],
        over_budget=total > p["budget"],
    )


def edit(uid, dish_id, quantity, action, replace_id, expected_version, max_total):
    with storage.shopper(uid, True) as (s, _):
        if expected_version is not None and expected_version != s["version"]:
            raise ValueError("Cart changed. Review it again.")
        items = s["cart"]
        if action == "remove":
            if dish_id not in items:
                raise ValueError("Item missing")
            del items[dish_id]
        else:
            if action == "swap":
                if replace_id not in items:
                    raise ValueError("Select an existing item to swap")
                del items[replace_id]
            items[dish_id] = quantity + (
                0 if action == "set" else items.get(dish_id, 0)
            )
        keep = {k: v for k, v in s["conversation"].items() if k in ("rules", "cap")}
        caps = [v for v in (s.get("max_total"), max_total) if v is not None]
        invalidate(s)
        if items:
            s["conversation"] = keep
            if caps:
                s["max_total"] = min(caps)
        updated = cart(s)
        if action != "remove":
            enforce(s, updated)
        return updated


def preview(uid):
    with storage.shopper(uid, True) as (s, _):
        c = cart(s)
        if not c.items:
            raise ValueError("Your cart is empty")
        enforce(s, c)
        raw = secrets.token_urlsafe(24)
        expires = int(clock()) + 300
        extra = c.total > 2000 or c.over_budget
        s["preview"] = dict(
            digest=storage.digest(raw),
            cart=c.model_dump(),
            profile=s["profile"],
            expires=expires,
            stage=1,
        )
        return Preview(
            **c.model_dump(),
            confirmation_id=raw,
            expires_at=expires,
            requires_second_confirmation=extra,
            message="Show the full cart and ask for yes. "
            + ("A separate approval is required for this total." if extra else ""),
        )


def place(uid, confirmation_id):
    with storage.shopper(uid, True) as (s, sql):
        receipt = s["preview"]
        if (
            not receipt
            or not secrets.compare_digest(
                receipt["digest"], storage.digest(confirmation_id)
            )
            or receipt["expires"] <= clock()
            or receipt.get("profile") != s["profile"]
        ):
            raise ValueError("Invalid or expired confirmation. Preview again.")
        c = cart(s)
        enforce(s, c)
        if not c.items or receipt["cart"] != c.model_dump():
            raise ValueError("The cart changed. Preview again.")
        if (c.total > 2000 or c.over_budget) and receipt["stage"] == 1:
            second = secrets.token_urlsafe(24)
            receipt.update(digest=storage.digest(second), stage=2)
            reasons = []
            if c.over_budget:
                reasons.append(f"your ₹{s['profile']['budget']} budget")
            if c.total > 2000:
                reasons.append("₹2,000")
            return Placement(
                placed=False,
                second_confirmation_id=second,
                message=f"₹{c.total} exceeds {' and '.join(reasons)}. Ask again and use the new ID only after a second yes.",
            )
        oid = "TG-" + secrets.token_hex(6).upper()
        now = clock()
        snapshot = json.dumps(dict(cart=c.model_dump(), delivery=s["profile"]))
        sql(
            "INSERT INTO orders(id,uid,placed,snapshot) VALUES(?,?,?,?)",
            (oid, uid, now, snapshot),
        )
        s["cart"] = {}
        invalidate(s)
        return Placement(
            placed=True,
            order_id=oid,
            order=Order(**c.model_dump(), order_id=oid, placed_at=now, status="PLACED"),
            message="Order placed",
        )


STAGES = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]


def from_row(row):
    if not row:
        raise ValueError("Order not found")
    oid, start, snapshot, cancelled = row
    step = max(1, float(os.getenv("STEP_SECONDS", "20")))
    stage = min(4, max(0, int((clock() - start) / step)))
    return Order(
        **json.loads(snapshot)["cart"],
        order_id=oid,
        placed_at=start,
        status="CANCELLED" if cancelled else STAGES[stage],
    )


def track(uid, order_id=None, cancel=False, usual=False):
    with storage.shopper(uid, cancel) as (_, sql):
        q = "SELECT id,placed,snapshot,cancelled FROM orders WHERE uid=?"
        params = [uid]
        if order_id is not None:
            q += " AND id=?"
            params.append(order_id)
        if usual:
            q += " AND cancelled=0"
        order = from_row(sql(q + " ORDER BY placed DESC LIMIT 1", params).fetchone())
        if cancel:
            if order.status not in STAGES[:2]:
                raise ValueError("Cancellation is available only before preparation")
            sql(
                "UPDATE orders SET cancelled=1 WHERE uid=? AND id=?",
                (uid, order.order_id),
            )
            order.status = "CANCELLED"
        return order
