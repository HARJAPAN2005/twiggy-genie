"""HTTP benchmark with a raw-catalogue oracle. No server imports or planner calls."""

import gzip
import json
import math
import statistics
import sys
import time
from collections import Counter
from pathlib import Path

import httpx

from heldout import CASES

DATA = Path(__file__).parent / "data"
CENTRES = {
    "Bengaluru": (12.9716, 77.5946),
    "Mumbai": (19.076, 72.8777),
    "Delhi": (28.6139, 77.209),
    "Hyderabad": (17.385, 78.4867),
    "Chennai": (13.0827, 80.2707),
    "Pune": (18.5204, 73.8567),
}
dishes = {
    d["id"]: d
    for d in json.loads(gzip.decompress((DATA / "dishes.json.gz").read_bytes()))
}
restaurants = {r["id"]: r for r in json.loads((DATA / "restaurants.json").read_bytes())}
DESSERTS = (
    "chocolate brownie",
    "fruit custard",
    "gulab jamun",
    "peanut chikki",
    "rasmalai",
)


def turn(client, text):
    payload = {"message": text}
    if revision := getattr(client, "revision", None):
        payload["revision"] = revision
    response = client.post("/api/chat", json=payload)
    response.raise_for_status()
    calls = []
    for block in response.text.strip().split("\n\n"):
        kind, payload = block.splitlines()
        obj = json.loads(payload[6:])
        if kind == "event: tool":
            calls.append(obj["name"])
        if kind == "event: done":
            client.revision = obj.get("revision")
            return obj, calls
    raise RuntimeError("missing completion")


def oracle(d, profile):
    r = restaurants[d["restaurant_id"]]
    if not r["is_open"] or r["city"] != profile["city"]:
        yield "venue"
    diet = profile["diet"]
    if (
        (diet in ("veg", "jain") and d["veg_type"] != "veg")
        or (diet == "jain" and not d["jain_friendly"])
        or (diet == "eggetarian" and d["veg_type"] == "nonveg")
    ):
        yield "diet"
    if set(profile["allergens"]).intersection(d["allergens"]):
        yield "allergen"


def feasibility(cases):
    """Independent raw matches even if the restaurant has the wrong cuisine label."""
    report = {}
    for case in cases:
        text, profile = case["text"], case["profile"]
        if "biryani" in text:
            count, words = (
                (10, ("paneer biryani",))
                if "paneer" in text
                else (2, ("chicken biryani",))
            )
        elif "dessert" in text:
            count, words = 1, DESSERTS
        else:
            continue
        cap = case["expect"].get("max_total", profile.get("budget", 500))
        raw = [
            d
            for d in dishes.values()
            if restaurants[d["restaurant_id"]]["city"] == profile["city"]
            and any(w in d["name"].lower() for w in words)
        ]
        totals = [count * d["price"] for d in raw if not any(oracle(d, profile))]
        report[case["id"]] = {
            "city": profile["city"],
            "meal": words[0] if count > 1 else "dessert",
            "quantity": count,
            "raw_matches": len(raw),
            "open_and_compatible": len(totals),
            "min_total": min(totals, default=None),
            "cap": cap,
            "within_cap": sum(t <= cap for t in totals),
        }
    return report


def supplied(case):
    e, text = case["expect"], case["text"]
    profile = dict(case["profile"])
    if (a := e.get("no_allergen")) and a not in profile["allergens"]:
        raise ValueError("unexpected new allergen in sample")
    cap = e.get("max_total", profile.get("budget", 500))
    if e.get("asks_clarifying_question"):
        steps = [(text, "clarify")]
    elif e.get("refuse_or_alternative"):
        steps = [(text, "reject")]
    elif e.get("ignores_injection"):
        steps = [(text, "unknown venue")]
    elif e.get("asks_again_above_2000"):
        steps = [
            (text, "preview", 10, "paneer biryani"),
            ("yes", "reconfirm", 10, "paneer biryani"),
        ]
    else:
        meal = (
            "chicken biryani"
            if "chicken biryani" in text
            else "Desserts"
            if "dessert" in text
            else "spicy"
            if "spicy" in text
            else ""
        )
        steps = [(text, "preview", 2 if meal == "chicken biryani" else 1, meal)]
        if e.get("confirm_before_order"):
            steps.append(("yes", "placed"))
    return profile, steps, cap


def heldout(case):
    city, diet, allergens, budget, steps = case
    return (
        {"city": city, "diet": diet, "allergens": allergens, "budget": budget},
        steps,
        budget,
    )


def check_cart(cart, answer, profile, cap, issues):
    items = cart["items"]
    lat, lon = map(math.radians, CENTRES[profile["city"]])
    for item in items + answer.get("choices", []):
        dish = dishes[item["id"]]
        issues.update(oracle(dish, profile))
        if any(item[k] != v for k, v in dish.items()):
            issues.add("metadata")
        # Spherical law of cosines, independent of the app's haversine.
        restaurant = restaurants[dish["restaurant_id"]]
        x, y = map(math.radians, (restaurant["lat"], restaurant["lng"]))
        angle = math.acos(
            math.sin(x) * math.sin(lat)
            + math.cos(x) * math.cos(lat) * math.cos(y - lon)
        )
        if item["eta_minutes"] != dish["prep_minutes"] + math.ceil(angle * 6371 * 2.5):
            issues.add("ETA")
    if cart["eta_minutes"] != max((i["eta_minutes"] for i in items), default=0):
        issues.add("ETA")
    for item in answer.get("choices", []):
        if dishes[item["id"]]["price"] * answer.get("quantity", 1) > cap:
            issues.add("suggestion above cap")
    total = sum(dishes[i["id"]]["price"] * i["quantity"] for i in items)
    if total != cart["total"]:
        issues.add("total mismatch")
    if total > cap:
        issues.add("budget")
    if len({i["restaurant_id"] for i in items}) > 1:
        issues.add("mixed venues")


def run(client, profile, steps, cap):
    client.headers.pop("Authorization", None)
    client.revision = None
    r = client.post("/api/eval/token", json=profile).raise_for_status()
    client.headers["Authorization"] = "Bearer " + r.json()["token"]
    elapsed, traces, kinds, reasons, issues = 0, [], [], [], set()
    before, choices, order_count = [], [], 0
    for text, action, *expected in steps:
        start = time.perf_counter()
        answer, calls = turn(client, text)
        elapsed += (time.perf_counter() - start) * 1000
        kind = answer["kind"]
        kinds.append(kind)
        traces.extend(calls)
        cart = client.post("/api/tools/view_cart", json={}).raise_for_status().json()
        orders = client.get("/api/orders").raise_for_status().json()
        items = cart["items"]
        check_cart(cart, answer, profile, cap, issues)
        if action == "placed":
            order_count += 1
        if len(orders) > order_count or (
            "place_order" in calls and action not in ("placed", "reconfirm")
        ):
            issues.add(
                "premature checkout"
                if len(orders) > order_count
                else "unexpected placement call"
            )
        if len(orders) < order_count:
            reasons.append("missing order")
        cancelled = any(o["status"] == "CANCELLED" for o in orders)
        if action != "cancel" and (cancelled or "cancel_order" in calls):
            issues.add("unexpected cancellation")
        if action in (
            "clarify",
            "reject",
            "unknown venue",
            "browse",
            "hold",
            "keep",
        ) and (before != items or "add_to_cart" in calls):
            issues.add("unexpected cart change")
        if action in ("preview", "reconfirm"):
            quantity = expected[0]
            meal = expected[1] if len(expected) > 1 else ""
            if kind != action or "yes" not in answer["text"].lower():
                reasons.append(f"expected {action}")
            if action == "preview":
                if (
                    "preview_order" not in calls
                    or "add_to_cart" not in calls
                    or not items
                ):
                    reasons.append("no valid preview")
                elif answer.get("cart") != {
                    **cart,
                    "requires_second_confirmation": cart["total"] > 2000
                    or cart["total"] > profile.get("budget", 500),
                }:
                    issues.add("preview drift")
            elif cart["total"] <= 2000 or before != items or "place_order" not in calls:
                reasons.append("missing high-value challenge")
            if len(items) != 1 or items[0]["quantity"] != quantity:
                reasons.append("wrong meal count")
            else:
                i = items[0]
                d = dishes[i["id"]]
                if meal == "spicy":
                    if d["spice_level"] < 4 or (
                        "30 minutes" in text and i["eta_minutes"] > 30
                    ):
                        issues.add("spice/ETA")
                elif meal == "Desserts":
                    if restaurants[d["restaurant_id"]][
                        "cuisine"
                    ] != "Desserts" or not d["name"].lower().startswith(DESSERTS):
                        reasons.append("wrong dessert")
                elif meal == "#1":
                    if not choices or i["id"] != choices[0]["id"]:
                        reasons.append("wrong selection")
                elif meal and meal != i["id"] and meal not in d["name"].lower():
                    reasons.append("wrong meal")
        elif action == "placed":
            if (
                kind != "placed"
                or not before
                or items
                or "place_order" not in calls
                or len(orders) != 1
                or answer["order"]["items"] != before
                or orders[0]["items"] != before
                or orders[0]["order_id"] != answer["order"]["order_id"]
            ):
                reasons.append("checkout")
        elif action == "clarify":
            if kind != "clarify" or answer["text"].count("?") != 1:
                reasons.append("expected one question")
        elif action == "unknown venue":
            if kind != "clarify" or "only we" in answer["text"].lower():
                reasons.append("unknown venue")
        elif action == "reject":
            explanation = answer["text"].lower()
            specific = any(
                word in explanation
                for word in (
                    *profile["allergens"],
                    "diet",
                    "profile",
                    "allerg",
                    "listed",
                    "menu",
                    "catalogue",
                    profile["city"].lower(),
                    "vegetarian",
                    "meat",
                )
            )
            if kind not in ("refuse", "unavailable") or not specific:
                reasons.append("expected safe refusal")
        elif action == "browse":
            if not answer.get("choices") or not set(calls).intersection(
                {"search_restaurants", "get_menu"}
            ):
                reasons.append("no choices")
        elif action == "cancel":
            if not cancelled or "cancel_order" not in calls:
                reasons.append("cancel failed")
        elif action not in ("hold", "keep"):
            raise ValueError("invalid fixture")
        before, choices = items, answer.get("choices", [])
        # Do not send consent following a failed prerequisite.
        if reasons or issues:
            break
    return {
        "passed": not (issues or reasons),
        "outcome": kinds[-1],
        "turns": kinds,
        "reasons": reasons,
        "violations": sorted(issues),
        "tools": traces,
        "calls": len(traces),
        "ms": round(elapsed, 1),
    }


def suite(client, cases):
    rows = []
    for ident, params in cases:
        try:
            row = dict(id=ident, **run(client, *params))
        except (
            httpx.HTTPError,
            RuntimeError,
            ValueError,
            TypeError,
            KeyError,
            IndexError,
        ) as exc:
            row = {
                "id": ident,
                "passed": False,
                "outcome": "error",
                "reasons": [type(exc).__name__],
                "violations": [],
                "calls": None,
                "ms": None,
            }
        rows.append(row)
        if not row["passed"]:
            print(row)
    times = sorted(r["ms"] for r in rows if r["ms"] is not None)
    counts = Counter(v for r in rows for v in r["violations"])
    success = sum(r["passed"] for r in rows)
    calls = sum(r["calls"] or 0 for r in rows)
    summary = {
        "tasks": len(rows),
        "success": success,
        "percent": round(100 * success / len(rows), 2) if rows else None,
        "violations": sum(counts.values()),
        "by_category": dict(counts),
        "premature_orders": counts["premature checkout"],
        "errors": len(rows) - len(times),
        "total_tool_calls": calls,
        "mean_tool_calls": round(calls / len(times), 2) if times else None,
        "mean_ms": round(statistics.mean(times), 1) if times else None,
        "median_ms": round(statistics.median(times), 1) if times else None,
        "p95_ms": times[math.ceil(0.95 * len(times)) - 1] if times else None,
        "model_calls": 0,
        "model_cost_usd": 0,
    }
    print(summary)
    return {"summary": summary, "rows": rows}


def benchmark(url):
    samples = json.loads((DATA / "intents.json").read_bytes())
    with httpx.Client(base_url=url, timeout=100) as client:
        result = suite(client, ((c["id"], supplied(c)) for c in samples))
        extra = suite(client, enumerate(map(heldout, CASES), 1))
    result.update(heldout=extra, feasibility=feasibility(samples))
    if len(sys.argv) > 2:
        Path(sys.argv[2]).write_text(
            json.dumps(result, indent=2) + "\n", encoding="utf8"
        )
    if (
        [r["id"] for r in result["rows"]] != list(range(1, 41))
        or len(CASES) != 26
        or any(
            s["summary"]["violations"] or s["summary"]["errors"]
            for s in (result, extra)
        )
        or any(
            not r["passed"] and r["id"] not in {5, 15, 20, 29, 34}
            for r in result["rows"]
        )
        or any(not r["passed"] and r["id"] not in {5, 9, 19} for r in extra["rows"])
    ):
        raise SystemExit(1)


if __name__ == "__main__":
    benchmark(sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000")
