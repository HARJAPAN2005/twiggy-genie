import gzip
import json
import math
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

DATA = Path(__file__).parent / "data"


def load(name):
    return {
        r["id"]: r
        for r in json.loads(
            gzip.decompress((DATA / "dishes.json.gz").read_bytes())
            if name == "dishes"
            else (DATA / f"{name}.json").read_bytes()
        )
    }


restaurants = load("restaurants")
for r in restaurants.values():
    del r["description"]
dishes = load("dishes")
menus = {rid: [] for rid in restaurants}
for d in dishes.values():
    menus[d["restaurant_id"]].append(d)
assert (
    len(restaurants) == 120
    and len(dishes) == 3000
    and all(len(m) == 25 for m in menus.values())
)

centres = {
    "Bengaluru": (12.9716, 77.5946),
    "Mumbai": (19.076, 72.8777),
    "Delhi": (28.6139, 77.209),
    "Hyderabad": (17.385, 78.4867),
    "Chennai": (13.0827, 80.2707),
    "Pune": (18.5204, 73.8567),
}
Diet = Literal["veg", "jain", "eggetarian", "nonveg"]
Allergen = Literal["peanut", "tree_nut", "soy", "gluten", "dairy", "shellfish", "egg"]
Money = Annotated[int, Field(strict=True, ge=1, le=100000)]
Count = Annotated[int, Field(strict=True, ge=1, le=50)]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Profile(Strict):
    city: str = "Bengaluru"
    address: str = Field(default="City centre", min_length=1, max_length=180)
    lat: float | None = Field(None, ge=-90, le=90, allow_inf_nan=False)
    lng: float | None = Field(None, ge=-180, le=180, allow_inf_nan=False)
    diet: Diet = "veg"
    allergens: list[Allergen] = Field(default_factory=list, max_length=14)
    budget: Money = 500

    @field_validator("city")
    @classmethod
    def city_name(cls, v):
        if v.lower() == "bangalore":
            return "Bengaluru"
        if v.title() not in centres:
            raise ValueError("Unsupported delivery city")
        return v.title()

    @field_validator("allergens", mode="before")
    @classmethod
    def aliases(cls, v):
        names = {
            "peanuts": "peanut",
            "tree_nuts": "tree_nut",
            "eggs": "egg",
            "milk": "dairy",
            "soya": "soy",
        }
        if not isinstance(v, list):
            raise ValueError("Provide an array")
        normalized = [
            str(a).strip().lower().replace(" ", "_").replace("-", "_") for a in v
        ]
        return sorted(set(names.get(a, a) for a in normalized))

    @model_validator(mode="after")
    def coordinates(self):
        if (self.lat is None) != (self.lng is None):
            raise ValueError("Supply both coordinates")
        if (
            self.lat is not None
            and distance({"lat": self.lat, "lng": self.lng}, {"city": self.city}) > 50
        ):
            raise ValueError("Choose a pin within 50 km of the selected city centre")
        return self


class Restaurant(BaseModel):
    id: str
    name: str
    city: str
    cuisine: str
    rating: float
    price_band: int
    is_open: bool
    open_hours: str
    lat: float
    lng: float


class Dish(BaseModel):
    id: str
    name: str
    restaurant_id: str
    veg_type: Literal["veg", "egg", "nonveg"]
    jain_friendly: bool
    spice_level: int
    allergens: list[Allergen]
    price: Money
    prep_minutes: int
    rating: float
    eta_minutes: int


class Match(Restaurant):
    distance_km: float
    eta_minutes: int
    min_price: int
    best_match: Dish


class Results(BaseModel):
    restaurants: list[Match]


class Menu(BaseModel):
    restaurant: Restaurant
    dishes: list[Dish]


def fits(d, diet):
    return (
        diet == "nonveg"
        or (diet == "eggetarian" and d["veg_type"] != "nonveg")
        or (
            d["veg_type"] == "veg"
            and (diet == "veg" or (diet == "jain" and d["jain_friendly"]))
        )
    )


def safe(d, p):
    return fits(d, p["diet"]) and not set(d["allergens"]).intersection(p["allergens"])


def distance(r, p):
    a, b = centres[p["city"]] if p.get("lat") is None else (p["lat"], p["lng"])
    x, y, u, v = map(math.radians, (a, b, r["lat"], r["lng"]))
    h = (
        math.sin((x - u) / 2) ** 2
        + math.cos(x) * math.cos(u) * math.sin((y - v) / 2) ** 2
    )
    return 12742 * math.asin(math.sqrt(min(1, h)))


def enrich(d, p):
    km = distance(restaurants[d["restaurant_id"]], p)
    return Dish(**d, eta_minutes=d["prep_minutes"] + math.ceil(km * 60 / 24))


def menu(p, rid):
    r = restaurants.get(rid)
    if not r or r["city"] != p["city"]:
        raise ValueError("Restaurant unavailable in your city")
    return Menu(restaurant=r, dishes=[enrich(d, p) for d in menus[rid] if safe(d, p)])


def search(
    p,
    query,
    cuisine,
    veg,
    max_price,
    min_rating,
    max_eta,
    diet,
    exclude_allergens,
    min_spice,
    max_spice,
    restaurant_id,
    limit,
    sort,
    dish_only=False,
):
    result = []
    for rid, r in restaurants.items():
        if not r["is_open"] or r["city"] != p["city"] or r["rating"] < min_rating:
            continue
        if restaurant_id and rid != restaurant_id:
            continue
        if cuisine and cuisine.lower() not in r["cuisine"].lower():
            continue
        options = []
        for d in menus[rid]:
            if (
                not safe(d, p)
                or (veg and d["veg_type"] != "veg")
                or (diet and not fits(d, diet))
            ):
                continue
            if set(exclude_allergens).intersection(d["allergens"]):
                continue
            if max_price is not None and d["price"] > max_price:
                continue
            if not min_spice <= d["spice_level"] <= max_spice:
                continue
            if query and not any(
                query.lower() in key.lower()
                for key in (
                    (d["name"], d["id"])
                    if dish_only
                    else (d["name"], r["name"], r["cuisine"], rid, d["id"])
                )
            ):
                continue
            item = enrich(d, p)
            if max_eta is None or item.eta_minutes <= max_eta:
                options.append(item)
        if options:

            def rank(item):
                return {
                    "price": (item.price, -item.rating),
                    "eta": (item.eta_minutes, -item.rating),
                    "rating": (-item.rating, item.eta_minutes, item.price),
                }[sort]

            best = min(options, key=rank)
            result.append(
                Match(
                    **r,
                    distance_km=round(distance(r, p), 2),
                    eta_minutes=best.eta_minutes,
                    min_price=min(i.price for i in options),
                    best_match=best,
                )
            )
    return Results(restaurants=sorted(result, key=lambda r: rank(r.best_match))[:limit])
