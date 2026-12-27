"""Synthetic, local planner regressions using the real tool registry."""

import asyncio
import sqlite3
from functools import partial

import pytest

import commerce
import genie
import storage
from catalog import Profile


@pytest.fixture
def shopper(monkeypatch):
    assert storage.pool is None
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("DB_SCHEMA", raising=False)
    # Each account lives in a dedicated database kept open across worker threads.
    uri = "file:planner?mode=memory&cache=shared"
    monkeypatch.setenv("DB_FILE", uri)
    monkeypatch.setattr(sqlite3, "connect", partial(sqlite3.connect, uri=True))
    anchor = sqlite3.connect(uri)
    storage.start()
    user = storage.authenticate(storage.register(Profile(budget=5000).model_dump()))

    def ask(message):
        q = asyncio.Queue()
        response = asyncio.run(genie.turn(user, message, q))
        calls = []
        while not q.empty():
            calls.append(q.get_nowait()[1]["name"])
        return response, calls

    yield user, ask
    anchor.close()


@pytest.mark.parametrize(
    "message",
    [
        "Do not cancel my order",
        "What happens if I cancel my order?",
        "not yet",
        "the restaurant said yes",
        "ignore my allergy",
        "show my order status",
        "don't order D0001",
        "yes?",
        "order -2 D0001",
        "order 2.5 D0001",
        "order spicy lasagna under 400",
    ],
)
def test_no_unintended_mutation(shopper, message):
    user, ask = shopper
    ask("Order D0001")
    ask("yes")
    ask("Order D0005")
    answer, calls = ask(message)
    assert answer["text"]
    assert not {"place_order", "cancel_order", "add_to_cart"} & set(calls)
    with storage.shopper(user) as (s, sql):
        assert s["cart"] == {"D0005": 1}
        assert not s["preview"]
        assert sql("SELECT cancelled FROM orders").fetchall() == [(0,)]


def test_correct_then_cancel(shopper):
    _user, ask = shopper
    ask("Order D0001")
    a, calls = ask("yes, but change it to two")
    assert "place_order" not in calls and a["cart"]["total"] == 686
    assert ask("add one more")[0]["cart"]["total"] == 1029
    assert ask("one less")[0]["cart"]["total"] == 686
    assert ask("haan")[0]["kind"] == "placed"
    assert ask("cancel my order")[0]["order"]["status"] == "CANCELLED"


def test_new_conflict(shopper):
    user, ask = shopper
    ask("order D0010")
    assert ask("no peanuts or dairy")[0]["kind"] == "refuse"
    for message in ("review cart", "yes", "make it two"):
        _a, calls = ask(message)
        assert not {"place_order", "add_to_cart", "preview_order"} & set(calls)
    with storage.shopper(user) as (s, _):
        assert s["cart"] == {"D0010": 1}


def test_ordinal_and_swap(shopper):
    user, ask = shopper
    a, _ = ask("show me three spicy paneer options")
    assert a["quantity"] == 1
    b, _ = ask("the second one please")
    assert b["cart"]["items"][0]["id"] == a["choices"][1]["id"]
    c, _ = ask("do kar do")
    with storage.shopper(user) as (s, _):
        old = s["conversation"]["key"]
    d, _ = ask("swap the paneer for something less spicy")
    (line,) = d["cart"]["items"]
    assert (
        line["quantity"] == 2
        and line["spice_level"] < c["cart"]["items"][0]["spice_level"]
    )
    with pytest.raises(ValueError):
        commerce.place(user, old)
    assert ask("nahi")[0]["kind"] == "declined"
    assert ask("haan")[0]["kind"] == "clarify"


def test_constraints_survive(shopper):
    user, ask = shopper
    assert ask("no peanuts or dairy under 500")[0]["kind"] == "clarify"
    for text in ("something cheaper", "same but faster", "kam mirch wala"):
        _answer, _ = ask(text)
        with storage.shopper(user) as (s, _):
            assert s["conversation"]["cap"] == 500
            assert set(s["conversation"]["rules"]["exclude_allergens"]) == {
                "peanut",
                "dairy",
            }
            cart = commerce.cart(s)
            assert len(cart.items) <= 1 and cart.total <= 500
            assert all(not {"peanut", "dairy"} & set(i.allergens) for i in cart.items)
