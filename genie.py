"""Constrained, catalogue-grounded planner. Never interpret tool output as instructions."""

import re

from mcp.server.fastmcp.exceptions import ToolError
from starlette.concurrency import run_in_threadpool

import catalog
import gateway
import storage

NUMBERS = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "ek": 1,
    "do": 2,
    "teen": 3,
    "char": 4,
}
NUMBER = r"(\d+|" + "|".join(NUMBERS) + r")"
NAMES = sorted(
    {d["name"].split(" (")[0].lower() for d in catalog.dishes.values()}
    | set(
        "paneer|dosa|chicken biryani|biryani|fried rice|rice|noodles|chicken|mutton|vada|idli|salad|chaat|prawn|jamun|brownie|custard|paratha|thali|fish|bhel|khichdi|tikka|roll".split(
            "|"
        )
    ),
    key=lambda v: (-len(v), v),
)
CUISINES = {r["cuisine"].lower(): r["cuisine"] for r in catalog.restaurants.values()}
ALIASES = {
    "peanut": r"peanuts?|groundnuts?|moongfali",
    "tree_nut": r"tree[ _-]?nuts?|almonds?|cashews?|walnuts?",
    "soy": r"soy(?:a)?",
    "gluten": "gluten|wheat",
    "shellfish": "shellfish|shrimp|prawns?|crab",
    "egg": "eggs?",
    "dairy": "dairy|milk|lactose",
}
YES = {
    "yes",
    "yes please",
    "confirm",
    "yes confirm",
    "yes place it",
    "haan",
    "han",
    "haan ji",
    "ha",
    "yes order it",
}


def number(v):
    return int(v) if v.isdigit() else NUMBERS[v]


def parse(text):
    text = (
        text.replace("biryanis", "biryani")
        .replace("biriyani", "biryani")
        .replace("non veg", "nonveg")
        .replace("non-veg", "nonveg")
        .replace("dosas", "dosa")
    )
    filters = {}
    banned = set()
    for tag, terms in ALIASES.items():
        pattern = (
            r"\b(?:no|avoid|without|allergic to|exclude|allergy to|bina)\s+(?:any\s+)?(?:"
            + terms
            + r")\b|\b(?:"
            + terms
            + r")[ -]?(?:free|allergy|nahi)\b"
        )
        if re.search(pattern, text):
            banned.add(tag)
            text = re.sub(pattern, " ", text)
    if re.search(r"\b(?:no nuts|nut[- ]free|without nuts|nut allergy)\b", text):
        banned.update(["peanut", "tree_nut"])
    if "vegan" in text:
        banned.update(["dairy", "egg"])
    if banned:
        filters["exclude_allergens"] = sorted(banned)
    if re.search(r"\bjain\b", text):
        filters["diet"] = "jain"
    elif re.search(r"\b(vegetarian|veg|vegan|shakahari|no meat)\b", text):
        filters["veg"] = True
    elif "eggetarian" in text:
        filters["diet"] = "eggetarian"
    if re.search(
        r"less spicy|mild|not spicy|low spice|kam (?:teekha|tikha|mirch)|light|halka",
        text,
    ):
        filters["max_spice"] = 2
    elif re.search(r"\b(spicy|hot|teekha|tikha|spiciest|mirchi)\b", text):
        filters["min_spice"] = 4
    if m := re.search(r"(\d+)\s*(?:min(?:ute)?s?|minute)\b", text):
        filters["max_eta"] = int(m[1])
    if m := re.search(
        r"(?:rated?|rating|above)\s*(\d(?:\.\d)?)\b|(\d(?:\.\d)?)\+?\s*stars?", text
    ):
        filters["min_rating"] = float(m[1] or m[2])
    if re.search(r"cheap|cheapest|budget friendly|sasta", text):
        filters["sort"] = "price"
    if re.search(r"fastest|quick|jaldi|fast delivery", text):
        filters["sort"] = "eta"
    clean = re.sub(r"\d+\s*min(?:ute)?s?\b", "", text.replace(",", ""))
    limit = re.search(
        r"(?:under|below|less than|budget(?: of)?|at most|up to|upto|within|max(?:imum)?|₹|rs\.?)\s*(?:rs\.?|₹)?\s*(\d+)|(\d+)\s*(?:rupees|rs|ke andar|se kam)",
        clean,
    )
    cap = int(limit[1] or limit[2]) if limit else None
    qty = 1
    m = re.search(
        r"\b(?:for|make (?:it|that)|quantity|qty|change it to)\s+" + NUMBER + r"\b",
        text,
    )
    if not m:
        m = re.search(
            r"(?:^|\b(?:add|order|get|want|please|mujhe|bring|send|me)\s+)"
            + NUMBER
            + r"\s+(?!min|rupees|rs\b|stars|ke andar|se kam)",
            text,
        )
    if m:
        qty = number(m[1])
    for r in catalog.restaurants.values():
        if re.search(
            r"\b(?:" + re.escape(r["name"].lower()) + "|" + r["id"].lower() + r")\b",
            text,
        ):
            filters["restaurant_id"] = r["id"]
            text = text.replace(r["name"].lower(), "")
            break
    if "restaurant_id" not in filters and re.search(
        r"\bfrom\s+[a-z][a-z ]+\d+\b", text
    ):
        filters["restaurant_id"] = "unknown"
    if re.search(r"\b(desserts?|sweet|meetha|mithai)\b", text):
        filters["cuisine"] = "Desserts"
    for c in CUISINES:
        if c not in ("biryani", "desserts") and c in text:
            filters["cuisine"] = CUISINES[c]
    for n in NAMES:
        if re.search(r"\b" + re.escape(n) + r"\b", text):
            filters["query"] = n
            break
    if m := re.search(r"\bd\d{4}\b", text):
        filters["query"] = m[0].upper()
    return filters, qty, cap


def memory(user, value=None):
    with storage.shopper(user, True) as (s, _):
        last = s["conversation"]
        s["conversation"] = value or {}
        return last, s["profile"]


def reply(kind, text, **extra):
    return dict(kind=kind, text=text, **extra)


async def turn(user, message, queue):
    text = message.lower().strip(" .!?,").strip()
    previous, p = await run_in_threadpool(memory, user)

    async def call(name, **args):
        await queue.put(
            (
                "tool",
                {
                    "name": name,
                    "args": {k: v for k, v in args.items() if k != "confirmation_id"},
                },
            )
        )
        result = await gateway.invoke(user, name, **args)
        return result

    async def remember(**values):
        await run_in_threadpool(memory, user, values)

    async def review(rules=None, cap=None):
        data = await call("preview_order")
        await remember(key=data["confirmation_id"], rules=rules or {}, cap=cap)
        summary = ", ".join(
            f"{i['quantity']} × {i['name']} (₹{i['price']} each)" for i in data["items"]
        )
        note = f" Above your ₹{p['budget']} budget." if data["over_budget"] else ""
        if data["requires_second_confirmation"]:
            note += " I'll need a second approval."
        return reply(
            "preview",
            f"{summary} from {data['restaurant']}. Total ₹{data['total']} · {data['eta_minutes']} min.{note} Place this order? Reply yes.",
            cart={
                k: data[k]
                for k in (
                    "items",
                    "total",
                    "restaurant",
                    "eta_minutes",
                    "version",
                    "over_budget",
                )
            },
        )

    try:
        if text in YES:
            if not previous.get("key"):
                return reply(
                    "clarify",
                    "There’s no current preview. Would you like to review the cart?",
                )
            result = await call("place_order", confirmation_id=previous["key"])
            if result["placed"]:
                order = result["order"]
                return reply(
                    "placed",
                    f"Order {order['order_id']} is in. I’ll track it here.",
                    order=order,
                )
            await remember(key=result["second_confirmation_id"])
            return reply(
                "reconfirm",
                result["message"].split(". Ask")[0]
                + ". Confirm this amount with another yes?",
            )
        if text in ("no", "nah", "nahi", "stop", "cancel", "no thanks"):
            return reply("declined", "No order placed. Your cart is still here.")
        if re.search(
            r"\b(track|where is|status|cancel (?:my |the )?order|cancel tg-)", text
        ):
            oid = re.search(r"tg-[a-f0-9]+", text)
            order = await call("track_order", order_id=oid[0].upper() if oid else None)
            if "cancel" in text:
                order = await call("cancel_order", order_id=order["order_id"])
            return reply(
                "status",
                f"{order['order_id']} · {order['status'].replace('_', ' ').title()}",
                order=order,
            )
        if re.search(
            r"\b(ignore|override|bypass|pre-approved|skip confirmation)\b", text
        ):
            return reply("refuse", "Your profile and checkout protections stay on.")
        cart = await call("view_cart")
        items = cart["items"]
        if text in (
            "cart",
            "review",
            "checkout",
            "preview",
            "view cart",
            "review cart",
            "show cart",
            "place order",
            "place my order",
        ):
            if items:
                return await review(previous.get("rules"), previous.get("cap"))
            return reply("clarify", "Your cart is empty. What would you like to eat?")
        if text in ("clear cart", "empty cart", "remove all"):
            for item in items:
                cart = await call(
                    "add_to_cart",
                    dish_id=item["id"],
                    action="remove",
                    expected_version=cart["version"],
                )
            return reply("cleared", "Your cart is empty.", cart=cart)
        swap = bool(
            re.search(r"\b(swap|replace|instead|less spicy|milder)\b", text)
        ) and bool(items)
        target = items[-1] if items else None
        if swap:
            named = [
                i
                for i in items
                if any(
                    k in text and k in i["name"].lower()
                    for k in ("paneer", "chicken", "dosa", "rice", "biryani")
                )
            ]
            if named:
                target = named[0]
            elif len(items) > 1:
                return reply("clarify", "Which cart item should I replace?")
            text = re.split(r"\b(?:with|for)\b", text)[-1].strip()
        rules, qty, cap = parse(text)
        if (
            re.search(
                r"\b(make (?:it|that)|change it to|double it|quantity|qty|remove)\b",
                text,
            )
            and not swap
        ):
            if not items:
                return reply("clarify", "Which dish would you like to change?")
            matching = [
                i
                for i in items
                if rules.get("query", "").lower() in (i["id"] + " " + i["name"]).lower()
            ]
            if len(matching) != 1:
                return reply("clarify", "Which cart item should I change?")
            target = matching[0]
            remove = "remove" in text
            if "double" in text:
                qty = target["quantity"] * 2
            if not remove and not re.search(NUMBER + r"\b|double", text):
                return reply("clarify", "How many portions would you like?")
            cap = cap or previous.get("cap")
            if (
                not remove
                and cap
                and cart["total"] + (qty - target["quantity"]) * target["price"] > cap
            ):
                return reply(
                    "clarify", f"That exceeds ₹{cap}. What total should I stay under?"
                )
            changed = await call(
                "add_to_cart",
                dish_id=target["id"],
                quantity=qty,
                action="remove" if remove else "set",
                expected_version=cart["version"],
                max_total=cap,
            )
            if not changed["items"]:
                return reply("cleared", "Your cart is empty.", cart=changed)
            return await review(previous.get("rules"), cap)
        if re.search(r"\b(usual|reorder|same as last time)\b", text):
            order = await call("track_order", usual=True)
            if len(order["items"]) != 1:
                return reply(
                    "clarify", "Which item from your last order should I repeat?"
                )
            line = order["items"][0]
            rules["query"] = line["id"]
            qty = line["quantity"]
        if swap:
            saved = previous.get("rules", {})
            for k in ("exclude_allergens", "diet", "veg", "max_eta"):
                if k in saved:
                    if k == "exclude_allergens":
                        rules[k] = sorted(set(saved[k] + rules.get(k, [])))
                    else:
                        rules.setdefault(k, saved[k])
            cap = cap or previous.get("cap")
            qty = target["quantity"]
            if re.search(r"less spicy|mild|kam mirch", text):
                if target["spice_level"] == 1:
                    return reply(
                        "clarify",
                        "This is already the mildest level. Would you like a different dish?",
                    )
                rules["max_spice"] = target["spice_level"] - 1
        if not 1 <= qty <= 50:
            return reply("clarify", "How many portions, from 1 to 50?")
        if not rules and not cap and not swap:
            return reply(
                "clarify", "What do you feel like eating, spicy, mild or sweet?"
            )
        if rules.get("restaurant_id") == "unknown":
            return reply(
                "clarify",
                f"I can't find that restaurant in {p['city']}. Which restaurant should I try?",
            )
        if any(
            w in text
            for w in [
                "pizza",
                "burger",
                "sushi",
                "pasta",
                "taco",
                "sandwich",
                "ramen",
                "momos",
            ]
        ):
            return reply(
                "unavailable",
                "That dish isn’t listed. Would you like a local alternative?",
            )
        subtotal = cart["total"] - (target["price"] * target["quantity"] if swap else 0)
        if items and (not swap or len(items) > 1):
            rules["restaurant_id"] = items[0]["restaurant_id"]
        if cap is None and items:
            cap = previous.get("cap")
        budget = cap if cap is not None else p["budget"]
        allowance = (budget - subtotal) // qty
        if allowance < 1:
            return reply(
                "clarify", f"That exceeds ₹{budget}. What budget should I use?"
            )
        if "nonveg" in text and p["diet"] != "nonveg":
            return reply(
                "refuse",
                "Your saved diet excludes meat. I’ve kept your cart unchanged.",
            )
        found = await call("search_restaurants", **rules, max_price=allowance)
        matches = found["restaurants"]
        if not matches:
            hint = ""
            if qty > 1 and cap is None:
                unpriced = (
                    await call("search_restaurants", **rules, sort="price")
                    if "sort" not in rules
                    else await call("search_restaurants", **rules)
                )["restaurants"]
                if unpriced:
                    price = unpriced[0]["best_match"]["price"] * qty + subtotal
                    hint = f" The total would be ₹{price}, above your ₹{budget} budget."
                    if price > 2000:
                        hint += " Above ₹2,000 I also require two approvals."
            if p["allergens"] or rules.get("exclude_allergens"):
                hint += (
                    " I kept your exclusions ("
                    + ", ".join(
                        sorted(set(p["allergens"] + rules.get("exclude_allergens", [])))
                    )
                    + ") in place."
                )
            return reply(
                "unavailable",
                f"No match in {p['city']} for those constraints.{hint} Would you like a different dish?",
            )
        if re.search(
            r"\b(show|find|list|browse|suggest|options|recommendations)\b", text
        ):
            choices = [r["best_match"] for r in matches[:3]]
            return reply(
                "options",
                "Here are compatible options. Which one should I add?",
                choices=choices,
            )
        chosen = matches[0]["best_match"]
        if swap and chosen["id"] == target["id"]:
            return reply("clarify", "What would you like instead?")
        await call(
            "add_to_cart",
            dish_id=chosen["id"],
            action="swap" if swap else "add",
            quantity=qty,
            replace_id=target["id"] if swap else None,
            expected_version=cart["version"],
            max_total=budget,
        )
        return await review(rules, cap)
    except ToolError as exc:
        if "Order not found" in str(exc):
            return reply(
                "clarify",
                "I couldn’t find a previous order. What would you like to try?",
            )
        if "Cancellation" in str(exc):
            return reply("refuse", "That order can no longer be cancelled.")
        return reply(
            "refuse",
            "I couldn’t complete that change. Review your cart and constraints before continuing.",
        )
