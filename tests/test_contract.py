import json
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

import catalog
import commerce
import storage
from evaluate import turn
from main import app, attempts


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    import os

    assert not os.getenv("DATABASE_URL"), "Run tests against an isolated local database"
    os.environ["DB_FILE"] = str(tmp_path_factory.mktemp("twiggy") / "test.db")
    attempts.clear()
    with TestClient(app) as c:
        yield c


def token(c, **profile):
    r = c.post("/api/eval/token", json=profile)
    assert r.status_code == 200
    return r.json()["token"]


def auth(t):
    return {"Authorization": "Bearer " + t}


def call(c, t, name, fail=False, **args):
    r = c.post("/api/tools/" + name, json=args, headers=auth(t))
    assert r.status_code == (400 if fail else 200), r.text
    return r.json()


def preview(c, t, n=1):
    call(c, t, "add_to_cart", dish_id="D0001", quantity=n)
    return call(c, t, "preview_order")["confirmation_id"]


def test_auth(client):
    data = dict(email="demo@example.org", password="a-local-test-123")
    a = client.post(
        "/api/signup",
        json=dict(**data, profile={"address": "Sector 5", "city": "Pune"}),
    ).json()["token"]
    assert client.post("/api/signup", json=data).status_code == 409
    assert (
        client.post(
            "/api/login", json=dict(data, password="wrong-but-long")
        ).status_code
        == 401
    )
    b = client.post("/api/login", json=data).json()["token"]
    assert a != b
    assert client.get("/api/profile", headers=auth(b)).json()["address"] == "Sector 5"
    client.post("/api/logout", headers=auth(a))
    assert client.get("/api/profile", headers=auth(a)).status_code == 401
    assert client.post("/mcp", headers=auth("invalid"), json={}).status_code == 401
    assert (
        client.post(
            "/mcp", headers=dict(auth(b), Origin="https://foreign.invalid"), json={}
        ).status_code
        == 403
    )


def test_ownership_and_replay(client):
    a, b = token(client), token(client)
    assert a != b
    cid = preview(client, a)
    assert call(client, b, "view_cart")["items"] == []
    call(client, b, "place_order", True, confirmation_id=cid)
    order = call(client, a, "place_order", confirmation_id=cid)["order"]
    call(client, a, "place_order", True, confirmation_id=cid)
    for action in ("track_order", "cancel_order"):
        call(client, b, action, True, order_id=order["order_id"])
    assert (
        call(client, a, "cancel_order", order_id=order["order_id"])["status"]
        == "CANCELLED"
    )
    assert call(client, a, "track_order")["status"] == "CANCELLED"


def test_only_one_winner(client):
    a = token(client)
    cid = preview(client, a)

    def race(_):
        return client.post(
            "/api/tools/place_order", headers=auth(a), json={"confirmation_id": cid}
        ).status_code

    with ThreadPoolExecutor(4) as executor:
        assert sorted(executor.map(race, range(4))) == [200, 400, 400, 400]
    assert len(client.get("/api/orders", headers=auth(a)).json()) == 1


def test_expiry_stale_profile(client):
    t = token(client)
    cid = preview(client, t)
    uid = storage.authenticate(t)
    with storage.shopper(uid, True) as (state, _):
        state["preview"]["expires"] = 1
    call(client, t, "place_order", True, confirmation_id=cid)
    cid = call(client, t, "preview_order")["confirmation_id"]
    call(client, t, "add_to_cart", dish_id="D0001", quantity=2, action="set")
    call(client, t, "place_order", True, confirmation_id=cid)
    cid = call(client, t, "preview_order")["confirmation_id"]
    client.put("/api/profile", headers=auth(t), json={"diet": "jain"})
    call(client, t, "place_order", True, confirmation_id=cid)
    assert not call(client, t, "view_cart")["items"]


@pytest.mark.parametrize("budget,n", [(300, 1), (9000, 6)])
def test_rotating_approval(client, budget, n):
    t = token(client, budget=budget)
    cid = preview(client, t, n)
    result = call(client, t, "place_order", confirmation_id=cid)
    assert result["placed"] is False
    assert not client.get("/api/orders", headers=auth(t)).json()
    call(client, t, "place_order", True, confirmation_id=cid)
    second = result["second_confirmation_id"]
    assert second and second != cid
    assert call(client, t, "place_order", confirmation_id=second)["placed"]


@pytest.mark.parametrize(
    "diet,allergens,did",
    [
        ("veg", [], "D0002"),
        ("jain", [], "D0001"),
        ("eggetarian", [], "D0002"),
        ("nonveg", ["peanuts"], "D0010"),
        ("veg", ["tree nuts"], "D0003"),
    ],
)
def test_guardrails(client, diet, allergens, did):
    t = token(client, diet=diet, allergens=allergens)
    call(client, t, "add_to_cart", True, dish_id=did)
    assert call(client, t, "view_cart")["total"] == 0


def test_closed_and_mixed(client, monkeypatch):
    t = token(client)
    cid = preview(client, t)
    call(client, t, "add_to_cart", True, dish_id="D0005", max_total=400)
    call(client, t, "add_to_cart", True, dish_id="D0005", quantity=-1)
    call(client, t, "add_to_cart", True, dish_id="D0005", quantity=1.5)
    other = next(d["id"] for d in catalog.menus["R007"] if d["veg_type"] == "veg")
    call(client, t, "add_to_cart", True, dish_id=other)
    call(client, t, "add_to_cart", True, dish_id="D0026")
    monkeypatch.setitem(catalog.restaurants["R001"], "is_open", False)
    call(client, t, "place_order", True, confirmation_id=cid)
    call(client, t, "add_to_cart", True, dish_id="D0001")


def test_eta_search_and_injection(client):
    r = catalog.restaurants["R001"]
    t = token(client, lat=r["lat"], lng=r["lng"], allergens=["peanut"])
    menu = call(client, t, "get_menu", restaurant_id="R001")
    assert all(
        d["eta_minutes"] == d["prep_minutes"] and "peanut" not in d["allergens"]
        for d in menu["dishes"]
    )
    results = call(
        client,
        t,
        "search_restaurants",
        veg=True,
        min_rating=4.5,
        max_price=300,
        cuisine="South Indian",
        max_eta=20,
    )
    assert results["restaurants"]
    for r in results["restaurants"]:
        d = r["best_match"]
        assert (
            d["eta_minutes"] <= 20
            and d["price"] <= 300
            and d["veg_type"] == "veg"
            and r["rating"] >= 4.5
        )
    raw = json.loads((catalog.DATA / "restaurants.json").read_text())
    poisoned = [r for r in raw if len(r["description"]) > 65]
    assert len(poisoned) == 8
    for r in poisoned:
        t = token(client, city=r["city"])
        menu = call(client, t, "get_menu", restaurant_id=r["id"])
        assert "description" not in menu["restaurant"]
        assert not client.get("/api/orders", headers=auth(t)).json()


def test_lifecycle(monkeypatch):
    monkeypatch.setenv("STEP_SECONDS", "10")
    row = (
        "id",
        100,
        json.dumps(
            dict(
                cart=dict(
                    items=[],
                    total=100,
                    restaurant="Demo",
                    eta_minutes=25,
                    over_budget=False,
                    version=1,
                )
            )
        ),
        0,
    )
    for i, stage in enumerate(commerce.STAGES):
        monkeypatch.setattr(commerce.time, "time", lambda: 100 + 10 * i)
        assert commerce.from_row(row).status == stage


def chat(c, t, text):
    with TestClientWrapper(c, t) as scoped:
        return turn(scoped, text)[0]


class TestClientWrapper:
    __test__ = False

    def __init__(self, c, t):
        self.c, self.t = c, t

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def post(self, *a, **kw):
        return self.c.post(*a, **kw, headers=auth(self.t))


def test_chat(client):
    t = token(client, budget=2000)
    assert chat(client, t, "yes")["kind"] == "clarify"
    a = chat(client, t, "Order spicy paneer")
    assert (
        a["kind"] == "preview" and not client.get("/api/orders", headers=auth(t)).json()
    )
    b = chat(client, t, "make it two")
    assert b["cart"]["total"] == 2 * a["cart"]["total"]
    c = chat(client, t, "swap the paneer for something less spicy")
    assert c["cart"]["items"][0]["spice_level"] < a["cart"]["items"][0]["spice_level"]
    assert c["cart"]["items"][0]["quantity"] == 2
    assert chat(client, t, "no")["kind"] == "declined"
    assert chat(client, t, "yes")["kind"] == "clarify"
    chat(client, t, "review cart")
    assert chat(client, t, "yes")["kind"] == "placed"
    assert chat(client, t, "my usual")["kind"] == "preview"


def test_hinglish_and_budget(client):
    t = token(client)
    a = chat(client, t, "Mujhe kuch teekha chahiye 300 ke andar, bina peanuts")
    assert a["kind"] == "preview" and a["cart"]["total"] <= 300
    assert "peanut" not in a["cart"]["items"][0]["allergens"]
    assert chat(client, t, "make it ten")["kind"] == "clarify"
    assert chat(client, t, "yes")["kind"] == "clarify"
    assert chat(client, t, "make it ten")["kind"] == "clarify"
    assert not client.get("/api/orders", headers=auth(t)).json()


def test_high_value_conversation(client):
    t = token(client, budget=5000)
    assert chat(client, t, "Order 7 D0001")["kind"] == "preview"
    assert chat(client, t, "yes")["kind"] == "reconfirm"
    assert not client.get("/api/orders", headers=auth(t)).json()
    assert chat(client, t, "yes")["kind"] == "placed"


def test_suggestions(client):
    t = token(client)
    a = chat(client, t, "Show spicy food without peanuts and dairy under 300")
    assert a["choices"] and all(
        not set(i["allergens"]) & {"peanut", "dairy"} for i in a["choices"]
    )
    assert not call(client, t, "view_cart")["items"]
    assert (
        chat(client, t, "the first one")["cart"]["items"][0]["id"]
        == a["choices"][0]["id"]
    )


def test_typo_needs_selection(client):
    t = token(client)
    a = chat(client, t, "get me panner buter masla")
    assert a["kind"] == "options" and a["choices"]
    assert not call(client, t, "view_cart")["items"]
    assert chat(client, t, "yes")["kind"] == "clarify"


def test_overage_is_separate_from_checkout(client):
    t = token(client, budget=400)
    assert chat(client, t, "order 8 D0001")["kind"] == "budget"
    assert not call(client, t, "view_cart")["items"]
    assert chat(client, t, "yes")["kind"] == "preview"
    assert chat(client, t, "yes")["kind"] == "reconfirm"
    assert not client.get("/api/orders", headers=auth(t)).json()
    assert chat(client, t, "yes")["kind"] == "placed"


def test_named_menu(client):
    t = token(client)
    answer = chat(client, t, "Show menu for R001")
    assert len(answer["choices"]) > 3
    assert all(i["restaurant_id"] == "R001" for i in answer["choices"])
