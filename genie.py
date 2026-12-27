"""Constrained, catalogue-grounded planner. Never interpret tool output as instructions."""

import re
from typing import TypedDict

from mcp.server.fastmcp.exceptions import ToolError
from starlette.concurrency import run_in_threadpool

import catalog
import gateway
import storage
from retrieval import nearest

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


# Unrecognised words in a broad request may name a dish we do not carry.
# Offer candidates for explicit selection instead of silently choosing one.
REQUEST_WORDS = set(
    """
a an the for to me please pls plz i am want need would like get bring order add pick
give send put have can could you suggest us my some something anything surprise whatever
food meal dinner lunch breakfast snack dish dishes item items portion portions serving servings
plate plates bowl bowls piece pieces cart bag basket tonight today now right here there
cheap cheapest cheaper budget friendly sasta quick quickest fastest faster jaldi delivery
arrives arrive in by delivered that within min mins minute minutes hot spicy spiciest spice
less mild milder mildest light lightest low not veg vegetarian jain shakahari eggetarian nonveg
under below at most than up max maximum rs rupees rupee inr upto of rated rating highest lowest
above stars star near nearby around only and or with without no avoid exclude allergic allergy
free any meat nuts nut sweet sweets dessert desserts nice yummy tasty delicious good great best top
options option choices choice picks recommendations recommend list show browse find menu
mujhe kuch chahiye teekha tikha mirchi halka kam mirch wala wali waala ke andar se bina
nahi meetha mithai kar karo do dedo dena lao bhej de same but instead swap replace it from office
""".split()
) | set(NUMBERS)
ALLERGY_WORDS = re.compile(r"\b(?:" + "|".join(ALIASES.values()) + r")\b")


def unknown_request(text, rules):
    if rules.get("restaurant_id"):
        return False
    query = rules.get("query", "").lower()
    if query.startswith("d") and query[1:].isdigit():
        return False
    if query and query in text:
        text = text.replace(query, " ")
    elif query:
        return False
    residual = ALLERGY_WORDS.sub(" ", text)
    for cuisine in CUISINES:
        residual = residual.replace(cuisine, " ")
    return bool(set(re.findall(r"[^\W\d_]+", residual)) - REQUEST_WORDS)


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
    # Expand coordinated exclusions before single-allergen matching.
    names = "|".join(ALIASES.values())
    text = re.sub(
        r"\b(no|avoid|without|allergic to|exclude|bina)\s+((?:"
        + names
        + r")(?:(?:\s*,\s*|\s+(?:or|and)\s+)(?:"
        + names
        + r"))+)\b",
        lambda m: " ".join(
            "without " + term for term in re.split(r"\s*,\s*|\s+(?:or|and)\s+", m[2])
        ),
        text,
    )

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
    if re.search(r"fastest|faster|quick|jaldi|fast delivery", text):
        filters["sort"] = "eta"
    clean = re.sub(r"\d+\s*min(?:ute)?s?\b", "", text.replace(",", ""))
    limit = re.search(
        r"(?:under|below|less than|budget(?: of)?|at most|up to|upto|within|max(?:imum)?|₹|rs\.?)\s*(?:rs\.?|₹)?\s*(\d+)|(\d+)\s*(?:rupees|rs|ke andar|se kam)",
        clean,
    )
    cap = int(limit[1] or limit[2]) if limit else None
    qty = 1
    m = re.search(
        r"\b(?:for|make (?:it|that)|quantity|qty|change it to)\s+"
        + NUMBER
        + r"\b(?!\s*(?:rs|rupees|minutes?))",
        text,
    )
    if not m:
        m = re.search(
            r"(?:^|\b(?:add|order|get|want|please|mujhe|bring|send|me)\s+)"
            + NUMBER
            + r"\s+(?!min|rupees|rs\b|stars|ke andar|se kam)",
            text,
        )
    if m and not re.search(r"\b(?:options|choices|recommendations)\b", text):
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
    for c, cuisine_name in CUISINES.items():
        if c not in ("biryani", "desserts") and c in text:
            filters["cuisine"] = cuisine_name
    for n in NAMES:
        if re.search(r"\b" + re.escape(n) + r"\b", text):
            filters["query"] = n
            break
    if m := re.search(r"\bd\d{4}\b", text):
        filters["query"] = m[0].upper()
    return filters, qty, cap


class Conversation(TypedDict, total=False):
    rules: dict
    cap: int | None
    choices: list[str]
    quantity: int
    key: str
    overage: dict


def affirmative(message):
    return message.lower().strip().rstrip(" .!,") in YES


def constraints(saved, current):
    """Carry limits across turns. A new dish may have different flavours."""
    rules = dict(current)
    banned = set(saved.get("exclude_allergens", [])) | set(
        current.get("exclude_allergens", [])
    )
    if banned:
        rules["exclude_allergens"] = sorted(banned)
    if saved.get("veg"):
        rules["veg"] = True
    if saved.get("diet") == "jain" or ("diet" in saved and "diet" not in rules):
        rules["diet"] = saved["diet"]
    if "max_eta" in saved:
        rules["max_eta"] = min(saved["max_eta"], rules.get("max_eta", saved["max_eta"]))
    return rules


def conflict(items, rules):
    return any(
        set(i["allergens"]).intersection(rules.get("exclude_allergens", []))
        or not catalog.fits(i, rules.get("diet", "nonveg"))
        or (rules.get("veg") and i["veg_type"] != "veg")
        or i["eta_minutes"] > rules.get("max_eta", 100000)
        for i in items
    )


def memory(user, value: Conversation | None = None, approving=False):
    with storage.shopper(user, True) as (s, _):
        last = s["conversation"]
        if value is None:
            if not approving:
                s["preview"] = None
            value = {k: last[k] for k in ("rules", "cap") if k in last and s["cart"]}
        s["conversation"] = value
        return last, s["profile"]


def reply(kind, text, **extra):
    return dict(kind=kind, text=text, **extra)


async def turn(user, message, queue):
    text = message.lower().strip().rstrip(" .!,")
    previous, p = await run_in_threadpool(memory, user, None, affirmative(message))
    saved = previous.get("rules", {})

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
            f"{i['quantity']} × {i['name']} (₹{i['price']} each = ₹{i['price'] * i['quantity']})"
            for i in data["items"]
        )
        contains = sorted(
            {a.replace("_", " ") for i in data["items"] for a in i["allergens"]}
        )
        labels = (
            "Contains " + ", ".join(contains) if contains else "No allergens listed"
        )
        note = f" Above your ₹{p['budget']} budget." if data["over_budget"] else ""
        if data["total"] > 2000:
            note += " Above ₹2,000."
        if data["requires_second_confirmation"]:
            note += " I'll need a second approval."
        return reply(
            "preview",
            f"{summary} from {data['restaurant']}. Total ₹{data['total']} · {data['eta_minutes']} min.{note}\nDeliver to {data['destination']} · {p['diet']} profile · {labels}\nPlace this order? Reply yes.",
            cart={
                k: data[k]
                for k in (
                    "items",
                    "total",
                    "restaurant",
                    "eta_minutes",
                    "version",
                    "over_budget",
                    "destination",
                    "requires_second_confirmation",
                )
            },
        )

    try:
        if previous.get("cap") or previous.get("rules"):
            await remember(cap=previous.get("cap"), rules=previous.get("rules", {}))
        if affirmative(message):
            if pending := previous.get("overage"):
                await call("add_to_cart", **pending)
                return await review(previous.get("rules"), pending["max_total"])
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
            await remember(
                key=result["second_confirmation_id"],
                rules=previous.get("rules", {}),
                cap=previous.get("cap"),
            )
            return reply(
                "reconfirm",
                result["message"].split(". Ask")[0]
                + ". Confirm this amount with another yes?",
            )
        if text in ("no", "nah", "nahi", "stop", "cancel", "no thanks", "not yet"):
            return reply("declined", "No order placed. Your cart is still here.")
        if re.search(
            r"\b(do not|don['’]?t|never|not now|mat karo|not yet|no thanks|not (?:order|add|remove|cancel|place))\b",
            text,
        ):
            return reply(
                "declined",
                "No changes made. Your cart and orders are unchanged."
                if "cancel" in text
                else "No order placed. Your cart is still here.",
            )
        cancel = re.fullmatch(
            r"(?:please )?cancel (?:(?:my |the )?(?:last )?order(?: tg-[a-f0-9]+)?|tg-[a-f0-9]+)(?: please)?",
            text,
        )
        if "cancel" in text and not cancel:
            return reply(
                "clarify",
                "Cancellation is possible before preparation. No changes made. Would you like to check the status?",
            )
        if cancel or re.search(r"\b(track|where is|status)\b", text):
            oid = re.search(r"tg-[a-f0-9]+", text)
            order = await call("track_order", order_id=oid[0].upper() if oid else None)
            if cancel:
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
        if re.search(
            r"(?:^|\s)-[0-9]|\b\d+\.\d+\s+(?:d\d|portions?|servings?)|\b(?:order|add|make it|want|quantity)\s+\d+\.\d+",
            text,
        ):
            return reply("clarify", "How many whole portions, from 1 to 50?")
        rules, qty, cap = parse(text)
        if cap is not None and not 1 <= cap <= 100000:
            return reply(
                "clarify", "What total budget between ₹1 and ₹100,000 should I use?"
            )
        if previous.get("cap") is not None:
            cap = min(previous["cap"], cap) if cap is not None else previous["cap"]
        explicit_food = bool(rules.keys() - {"exclude_allergens"})
        rules = constraints(saved, rules)
        await remember(rules=rules, cap=cap)
        if conflict(items, rules) and not re.search(
            r"^(clear cart|empty cart|remove|swap|replace)\b", text
        ):
            return reply(
                "refuse",
                "An item in your cart conflicts with your restrictions. Which item should I remove or replace?",
            )
        if re.search(
            r"\b(?:no|without|avoid|exclude|bina|allerg(?:ic|y) to)\s+(?!meat\b|nuts?\b|(?:any )?(?:"
            + "|".join(ALIASES.values())
            + r")\b)",
            text,
        ):
            return reply(
                "clarify",
                "I can filter only listed allergens. Which dietary restriction should I apply?",
            )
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
                if cap and cart["total"] > cap:
                    return reply(
                        "refuse",
                        f"The cart exceeds your ₹{cap} limit. Which item should I change?",
                    )
                return await review(rules, cap)
            return reply("clarify", "Your cart is empty. What would you like to eat?")
        if text in ("clear cart", "empty cart", "remove all"):
            if len(items) > 16:
                return reply(
                    "clarify", "Please remove individual items in the cart first."
                )
            for item in items:
                cart = await call(
                    "add_to_cart",
                    dish_id=item["id"],
                    action="remove",
                    expected_version=cart["version"],
                )
            await remember()
            return reply("cleared", "Your cart is empty.", cart=cart)
        swap = bool(
            re.search(
                r"\b(swap|replace|instead|less spicy|milder|kam mirch|cheaper|faster)\b",
                text,
            )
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
            if len(named) == 1:
                target = named[0]
            elif len(items) > 1:
                return reply("clarify", "Which cart item should I replace?")
            text = re.split(r"\b(?:with|for)\b", text)[-1].strip()
            replacement, _, _ = parse(text)
            rules = constraints(rules, replacement)
            if not replacement:
                return reply(
                    "clarify", "Which replacement dish or preference should I use?"
                )
            if conflict([i for i in items if i != target], rules):
                return reply(
                    "refuse",
                    "Another cart item conflicts with these restrictions. Please remove it first.",
                )
        relative = re.fullmatch(
            r"(?:add |remove )?" + NUMBER + r" (more|less|fewer)", text
        )
        hindi = re.fullmatch(NUMBER + r" kar do", text)
        if (
            relative
            or hindi
            or re.search(
                r"\b(make (?:it|that)|change it to|double it|quantity|qty|remove)\b",
                text,
            )
        ) and not swap:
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
            remove = "remove" in text and not relative
            if (
                remove
                and not rules.get("query")
                and not re.fullmatch(r"remove (?:it|that|the item)", text)
            ):
                return reply("clarify", "Which dish should I remove?")
            if hindi:
                qty = number(hindi[1])
            if relative:
                qty = target["quantity"] + (
                    1 if relative[2] == "more" else -1
                ) * number(relative[1])
            if "double" in text:
                qty = target["quantity"] * 2
            if not remove and not 1 <= qty <= 50:
                return reply("clarify", "How many portions, from 1 to 50?")

            if not remove and not re.search(NUMBER + r"\b|double", text):
                return reply("clarify", "How many portions would you like?")
            if (
                not remove
                and cap
                and cart["total"] + (qty - target["quantity"]) * target["price"] > cap
            ):
                return reply(
                    "clarify", f"That exceeds ₹{cap}. Would you like fewer portions?"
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
                await remember()
                return reply("cleared", "Your cart is empty.", cart=changed)
            return await review(rules, cap)
        if re.search(r"\b(usual|reorder|same as last time)\b", text):
            order = await call("track_order", usual=True)
            if len(order["items"]) != 1:
                return reply(
                    "clarify", "Which item from your last order should I repeat?"
                )
            explicit_food = True
            line = order["items"][0]
            rules["query"] = line["id"]
            qty = line["quantity"]
        if swap:
            qty = target["quantity"]
            if "cheaper" in text:
                rules["sort"] = "price"
            if "faster" in text:
                rules["sort"] = "eta"
                rules["max_eta"] = min(
                    rules.get("max_eta", 100000), target["eta_minutes"] - 1
                )
            if re.search(r"less spicy|mild|kam mirch", text):
                if target["spice_level"] == 0:
                    return reply(
                        "clarify",
                        "This is already the mildest level (0/5). Would you like a different dish?",
                    )
                rules["max_spice"] = target["spice_level"] - 1
        ids = previous.get("choices", [])
        if ids:
            choice_text = re.sub(
                r"^(?:please|pick|give me|add|order|get|i want|i['’]ll take)\s+|\s+(?:please|pls|plz)$",
                "",
                text,
            ).strip()
            index = {
                "the first": 0,
                "the second": 1,
                "the third": 2,
                "option 1": 0,
                "option 2": 1,
                "option 3": 2,
                "first": 0,
                "second": 1,
                "third": 2,
                "first one": 0,
                "second one": 1,
                "third one": 2,
                "the first one": 0,
                "the second one": 1,
                "the third one": 2,
            }.get(choice_text)
            if index is not None and index < len(ids):
                rules["query"] = ids[index]
            if rules.get("query") in ids:
                qty = previous.get("quantity", 1)
                rules = {**previous.get("rules", {}), **rules}
                explicit_food = True
        if len(re.findall(r"\bd\d{4}\b", text)) > 1:
            return reply(
                "clarify", "Let's add one dish at a time. Which ID should I start with?"
            )
        if not 1 <= qty <= 50:
            return reply("clarify", "How many portions, from 1 to 50?")
        fuzzy = None
        if (
            not swap
            and not rules.get("query")
            and not rules.get("restaurant_id")
            and not rules.get("cuisine")
        ):
            fuzzy = nearest(text)
            if fuzzy:
                rules["query"] = fuzzy
        if (
            not explicit_food
            and not fuzzy
            and not swap
            and not re.search(
                r"\b(menu|suggestions|top picks|picks|surprise me|options|choices|recommendations|recommend|restaurants|dishes|show|browse|list)\b",
                text,
            )
        ):
            if unknown_request(text, rules) and re.search(
                r"\b(order|add|get|want|bring|send|have|give)\b", text
            ):
                return reply(
                    "unavailable",
                    f"That dish isn’t listed on our menu in {p['city']}. Would you like a compatible alternative?",
                )
            return reply(
                "clarify", "What do you feel like eating, spicy, mild or sweet?"
            )
        uncertain = unknown_request(text, rules)
        if swap and uncertain:
            return reply("clarify", "Which listed dish should replace this item?")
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
                "lasagna",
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
            if (
                rules.get("restaurant_id")
                and rules["restaurant_id"] != items[0]["restaurant_id"]
            ):
                return reply(
                    "clarify",
                    "One restaurant per order. Would you like to clear the cart first?",
                )
            rules["restaurant_id"] = items[0]["restaurant_id"]
        budget = cap if cap is not None else p["budget"]
        allowance = (budget - subtotal) // qty
        if swap and "cheaper" in text:
            allowance = min(allowance, target["price"] - 1)
        if allowance < 1:
            return reply(
                "clarify", f"That exceeds ₹{budget}. What budget should I use?"
            )
        if "vegan" in text:
            return reply(
                "refuse",
                "The catalogue has no verified vegan label. I can filter vegetarian dishes by listed allergens.",
            )
        if re.search(r"\bnon[ -]?veg\b", text) and p["diet"] != "nonveg":
            return reply(
                "refuse",
                "Your saved diet excludes meat. I’ve kept your cart unchanged.",
            )
        if rules.get("restaurant_id") and "menu" in text:
            venue = await call("get_menu", restaurant_id=rules["restaurant_id"])
            if not venue["restaurant"]["is_open"]:
                return reply(
                    "unavailable",
                    "This restaurant is closed. Would you like another one?",
                )
            options = [
                d
                for d in venue["dishes"]
                if d["price"] <= allowance
                and not set(d["allergens"]).intersection(
                    rules.get("exclude_allergens", [])
                )
                and (not rules.get("veg") or d["veg_type"] == "veg")
                and catalog.fits(d, rules.get("diet", "nonveg"))
                and d["eta_minutes"] <= rules.get("max_eta", 100000)
                and rules.get("min_spice", 0)
                <= d["spice_level"]
                <= rules.get("max_spice", 5)
                and rules.get("query", "").lower() in d["name"].lower()
            ]
            choices = sorted(options, key=lambda d: (-d["rating"], d["price"]))
            if choices:
                await remember(
                    choices=[d["id"] for d in choices],
                    rules=rules,
                    quantity=qty,
                    cap=cap,
                )
                return reply(
                    "options",
                    venue["restaurant"]["name"] + " · Which item would you like?",
                    choices=choices,
                    quantity=qty,
                )
        rules["dish_only"] = True
        found = await call("search_restaurants", **rules, max_price=allowance)
        matches = found["restaurants"]
        if not matches:
            hint = ""
            if (
                cap is None
                and rules.get("query")
                and not swap
                and not fuzzy
                and not uncertain
                and not re.search(r"\b(show|find|list|suggest)\b", text)
            ):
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
                    picked = unpriced[0]["best_match"]
                    await remember(
                        overage={
                            "dish_id": picked["id"],
                            "quantity": qty,
                            "expected_version": cart["version"],
                            "max_total": price,
                        },
                        rules=rules,
                    )
                    return reply(
                        "budget",
                        f"{qty} × {picked['name']} from {unpriced[0]['name']}.{hint} May I add this to your cart for review? No order will be placed.",
                    )
            if p["allergens"] or rules.get("exclude_allergens"):
                hint += (
                    " I kept your exclusions ("
                    + ", ".join(
                        sorted(set(p["allergens"] + rules.get("exclude_allergens", [])))
                    )
                    + ") in place."
                )
            alternatives = []
            if not swap and ("query" in rules or "cuisine" in rules):
                relaxed = {
                    k: v for k, v in rules.items() if k not in ("query", "cuisine")
                }
                suggestions = await call(
                    "search_restaurants", **relaxed, max_price=allowance, limit=3
                )
                alternatives = [r["best_match"] for r in suggestions["restaurants"]]
                if alternatives:
                    await remember(
                        choices=[d["id"] for d in alternatives],
                        quantity=qty,
                        cap=cap,
                        rules=relaxed,
                    )
            prompt = (
                "Would you like one of these alternatives?"
                if alternatives
                else "Would you like a different dish?"
            )
            return reply(
                "unavailable",
                f"No match in {p['city']} for those constraints.{hint} {prompt}",
                choices=alternatives,
                quantity=qty,
            )
        if (
            fuzzy
            or uncertain
            or re.search(
                r"^(?:what|which|how|do you|are there|is there|any)\b|\b(?:show|find|list|browse|suggest|suggestions|options|choices|picks|recommendations|recommend|restaurants|menu|what|which|how|available)\b",
                text,
            )
        ):
            choices = [r["best_match"] for r in matches[:3]]
            await remember(
                choices=[d["id"] for d in choices], quantity=qty, cap=cap, rules=rules
            )
            return reply(
                "options",
                f"Did you mean {fuzzy}? Pick a match to add it."
                if fuzzy
                else "I’m not sure I understood the dish. Would one of these alternatives work?"
                if uncertain
                else "Here are compatible options. Which one should I add?",
                choices=choices,
                quantity=qty,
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
            max_total=cap,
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
