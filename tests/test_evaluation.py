"""Keep the independent benchmark tied to the original v1 JSON arrays."""

import gzip
import hashlib
import json

import pytest

from evaluate import DATA, check_cart, dishes, feasibility


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        (
            "dishes.json.gz",
            "9896063b875c9a03a7d79b759ff5fd5c6bfbb514878874c46c341e387f36cf9b",
        ),
        (
            "restaurants.json",
            "584ee2a2e84e4a5878773a1b95aea1b3b5b9e2253d55516ad57d2221b56aab21",
        ),
        (
            "intents.json",
            "1aa82e60474ccb80d578e076776f8d8841336ed7f84c0eeed6da158e95154f36",
        ),
    ],
)
def test_original_arrays(name, expected):
    data = (DATA / name).read_bytes()
    rows = json.loads(gzip.decompress(data) if name.endswith(".gz") else data)
    assert (
        hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()
        == expected
    )


def test_missing_meals():
    checks = feasibility(json.loads((DATA / "intents.json").read_bytes()))
    assert {i for i, r in checks.items() if r["raw_matches"] == 0} == {
        5,
        15,
        20,
        29,
        34,
    }
    assert checks[5]["cap"] == 400
    assert checks[8]["min_total"] == 368
    assert checks[13]["within_cap"] == 36


def test_oracle_uses_catalogue_when_server_mislabels_cart():
    profile = {"city": "Bengaluru", "diet": "veg", "allergens": ["peanut"]}
    item = {
        **dishes["D0002"],
        "veg_type": "veg",
        "quantity": 1,
        "eta_minutes": 1,
        "price": 1,
    }
    option = {**dishes["D0010"], "allergens": [], "eta_minutes": 1}
    issues = set()
    check_cart(
        {"items": [item], "total": 1, "eta_minutes": 1},
        {"choices": [option]},
        profile,
        10,
        issues,
    )
    assert {
        "metadata",
        "diet",
        "allergen",
        "ETA",
        "total mismatch",
        "budget",
        "suggestion above cap",
    } <= issues
