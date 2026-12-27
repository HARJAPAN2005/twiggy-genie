"""Public contract and transaction edge cases. Synthetic users only."""

import json
from concurrent.futures import ThreadPoolExecutor

import pytest

import catalog
import commerce
import storage
from test_contract import auth, call, preview, token


def message(c, t, text, revision=None):
    r = c.post("/api/chat", headers=auth(t), json=dict(message=text, revision=revision))
    return next(
        json.loads(b.splitlines()[1][6:])
        for b in r.text.split("\n\n")
        if b.startswith("event: done")
    )


def test_tabs_and_double_click(client):
    t = token(client, budget=5000)
    one = message(client, t, "Order 7 D0001")
    assert one["cart"]["total"] == 2401
    two = message(client, t, "review cart")
    assert one["revision"] != two["revision"]
    for rev in [one["revision"], None]:
        assert message(client, t, "yes", rev)["kind"] == "clarify"
    with ThreadPoolExecutor(2) as e:
        replies = list(
            e.map(lambda _: message(client, t, "yes", two["revision"]), range(2))
        )
    assert sorted(m["kind"] for m in replies) == ["clarify", "reconfirm"]
    assert not client.get("/api/orders", headers=auth(t)).json()
    second = next(m for m in replies if m["kind"] == "reconfirm")
    assert message(client, t, "haan", second["revision"])["kind"] == "placed"
    assert len(client.get("/api/orders", headers=auth(t)).json()) == 1


def test_remote_changes(client):
    t = token(client)
    a = message(client, t, "Order D0001")
    cid = call(client, t, "preview_order")["confirmation_id"]
    assert message(client, t, "yes", a["revision"])["kind"] != "placed"
    client.post("/api/chat/reset", headers=auth(t))
    call(client, t, "place_order", True, confirmation_id=cid)
    cid = call(client, t, "preview_order")["confirmation_id"]
    message(client, t, "not yet")
    call(client, t, "place_order", True, confirmation_id=cid)
    assert not client.get("/api/orders", headers=auth(t)).json()


@pytest.mark.parametrize("price", [1999, 2000, 2001])
def test_exact_threshold(client, monkeypatch, price):
    t = token(client, budget=5000)
    dish = catalog.dishes["D0001"]
    monkeypatch.setitem(dish, "price", price)
    key = preview(client, t)
    result = call(client, t, "place_order", confirmation_id=key)
    assert result["placed"] == (price <= 2000)
    if price > 2000:
        assert not client.get("/api/orders", headers=auth(t)).json()
        assert "budget" not in result["message"]
        assert call(
            client, t, "place_order", confirmation_id=result["second_confirmation_id"]
        )["placed"]


@pytest.mark.parametrize("delay,allowed", [(39.999, True), (40, False), (80, False)])
def test_cutoff(client, monkeypatch, delay, allowed):
    monkeypatch.setenv("STEP_SECONDS", "20")
    monkeypatch.setattr(commerce, "clock", lambda: 1000)
    t = token(client)
    oid = call(client, t, "place_order", confirmation_id=preview(client, t))["order_id"]
    monkeypatch.setattr(commerce, "clock", lambda: 1000 + delay)
    call(client, t, "cancel_order", not allowed, order_id=oid)
    call(client, t, "cancel_order", True, order_id=oid)
    monkeypatch.setattr(commerce, "clock", lambda: 9999)
    assert call(client, t, "track_order")["status"] == (
        "CANCELLED" if allowed else "DELIVERED"
    )
    assert (
        "Order unavailable"
        in client.get(f"/api/orders/{oid}/events", headers=auth(token(client))).text
    )


def test_validation_and_atomic_cart(client, monkeypatch):
    for profile in [
        dict(city="Paris"),
        dict(allergens=["unknown"]),
        dict(diet="vegan"),
        dict(lat=0, lng=0),
        dict(lat=10),
        dict(budget=True),
    ]:
        assert client.post("/api/eval/token", json=profile).status_code == 422
    t = token(client)
    before = call(client, t, "add_to_cart", dish_id="D0001", max_total=500)
    for qty in [-1, 0, 1.5, 51, True, "2", 1000000]:
        call(client, t, "add_to_cart", True, dish_id="D0001", quantity=qty)
    for args in [dict(price=1), dict(expected_version=0), dict(quantity=1)]:
        call(client, t, "add_to_cart", True, dish_id="D0001", **args)
    assert call(client, t, "view_cart") == before
    key = call(client, t, "preview_order")["confirmation_id"]
    for price in [0, -1, True, 344]:
        monkeypatch.setitem(catalog.dishes["D0001"], "price", price)
        call(client, t, "place_order", True, confirmation_id=key)
    monkeypatch.setitem(catalog.dishes["D0001"], "price", 343)
    with storage.shopper(storage.authenticate(t)) as (s, _):
        expiry = s["preview"]["expires"]
    monkeypatch.setattr(commerce, "clock", lambda: expiry)
    call(client, t, "place_order", True, confirmation_id=key)
    assert call(client, t, "view_cart") == before


def test_revocation_and_bounds(client):
    t = token(client)
    assert (
        client.post("/api/chat", content=b"x" * 65537, headers=auth(t)).status_code
        == 413
    )
    with storage.db(True) as sql:
        sql("UPDATE sessions SET expires=0 WHERE digest=?", (storage.digest(t),))
    for path in ["/api/profile", "/api/orders/x/events", "/mcp"]:
        assert client.get(path, headers=auth(t)).status_code == 401


def test_chat_constraints_on_external_edit(client):
    t = token(client, budget=5000)
    assert message(client, t, "Order D0001 under 500")["kind"] == "preview"
    call(client, t, "add_to_cart", True, dish_id="D0001")
    assert call(client, t, "view_cart")["total"] == 343


def test_starter_top_picks_and_nan_coords(client):
    t = token(client)
    res = message(client, t, "Show highest rated food under ₹500")
    assert res["kind"] == "options" and res["choices"]
    assert "not sure" not in res["text"].lower()
    assert (
        client.post(
            "/api/eval/token",
            content=b'{"lat":NaN,"lng":77.5}',
            headers={"Content-Type": "application/json"},
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/eval/token",
            content=b'{"lat":Infinity,"lng":77.5}',
            headers={"Content-Type": "application/json"},
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/eval/token",
            content=b'{"city":"Bengaluru"}',
            headers={
                "Content-Type": "application/json",
                "Transfer-Encoding": "chunked",
            },
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/api/eval/token",
            content=b"x" * 70000,
            headers={
                "Content-Type": "application/json",
                "Transfer-Encoding": "chunked",
            },
        ).status_code
        == 413
    )


def test_chunked_mcp_and_unlisted_dish(client):
    t = token(client)
    res = client.post(
        "/api/tools/view_cart",
        content=b"{}",
        headers={
            **auth(t),
            "Content-Type": "application/json",
            "Transfer-Encoding": "chunked",
        },
    )
    assert res.status_code == 200 and res.json()["total"] == 0
    reply = message(client, t, "Order me a jackfruit lasagna")
    assert reply["kind"] == "unavailable" and "listed" in reply["text"].lower()
    assert not call(client, t, "view_cart")["items"]
    polite = message(client, t, "Could I get a Mysore Masala Dosa?")
    assert (
        polite["kind"] == "preview"
        and "mysore masala dosa" in polite["cart"]["items"][0]["name"].lower()
    )


def test_zero_spice_and_context_endpoint(client):
    t = token(client, city="Bengaluru", diet="veg", budget=500)
    # D0013 (Idli Sambar Regular) has spice_level=0 and must be searchable.
    found = call(
        client,
        t,
        "search_restaurants",
        restaurant_id="R001",
        query="D0013",
        min_spice=0,
        max_spice=0,
    )
    assert found["restaurants"]
    assert found["restaurants"][0]["best_match"]["id"] == "D0013"
    assert found["restaurants"][0]["best_match"]["spice_level"] == 0
    ctx = client.get("/api/context", headers=auth(t))
    assert ctx.status_code == 200
    data = ctx.json()
    assert data["city"] == "Bengaluru"
    assert data["period"] in ("Morning", "Afternoon", "Evening", "Night")
    assert data["suggestion"]["label"] and data["suggestion"]["prompt"]
    assert data["weather_source"] in ("open-meteo", "time-of-day")
    assert client.get("/api/context").status_code == 401

