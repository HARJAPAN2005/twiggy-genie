"""One typed registry for remote MCP clients, the JSON API and Genie."""

import os
from contextvars import ContextVar
from typing import Annotated, Literal

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import Field
from starlette.concurrency import run_in_threadpool

import catalog as cat
import commerce as shop
import storage
from catalog import Allergen, Count, Diet, Money

hosts = ["127.0.0.1:*", "localhost:*", "[::1]:*", "testserver"]
origins = ["http://127.0.0.1:*", "http://localhost:*", "http://[::1]:*"]
for host in (os.getenv("RENDER_EXTERNAL_HOSTNAME"), os.getenv("PUBLIC_HOST")):
    if host:
        hosts.append(host)
        origins.append("https://" + host)
origins.extend(filter(None, os.getenv("MCP_ORIGINS", "").split(",")))


class Registry(FastMCP):
    async def call_tool(self, name, arguments):
        # Reject unknown fields and stringified numbers before SDK coercion.
        tool = self._tool_manager.get_tool(name)
        if tool is None:
            raise ToolError("Unknown tool")
        try:
            tool.fn_metadata.arg_model.model_validate(
                arguments, strict=True, extra="forbid"
            )
        except ValueError:
            raise ToolError(
                "Invalid arguments. Check field names, types and limits."
            ) from None
        return await super().call_tool(name, arguments)


mcp = Registry(
    "Twiggy",
    stateless_http=True,
    json_response=True,
    log_level="WARNING",
    transport_security=TransportSecuritySettings(
        allowed_hosts=hosts, allowed_origins=origins
    ),
)
local_uid = ContextVar("local_uid", default=None)


def uid():
    if user := local_uid.get():
        return user
    return mcp.get_context().request_context.request.state.uid


def profile(user):
    with storage.shopper(user) as (s, _):
        return s["profile"]


async def invoke(user, name, **args):
    token = local_uid.set(user)
    try:
        _, structured = await mcp.call_tool(name, args)
        return structured
    finally:
        local_uid.reset(token)


Spice = Annotated[int, Field(ge=1, le=5)]
DishId = Annotated[str, Field(pattern=r"^D[0-9]{4}$")]
RestaurantId = Annotated[str, Field(pattern=r"^R[0-9]{3}$")]


@mcp.tool()
async def search_restaurants(
    query: str = "",
    cuisine: str = "",
    veg: bool = False,
    max_price: Money | None = None,
    min_rating: Annotated[float, Field(ge=0, le=5)] = 0,
    max_eta: Annotated[int, Field(ge=1)] | None = None,
    diet: Diet | None = None,
    exclude_allergens: list[Allergen] | None = None,
    min_spice: Spice = 1,
    max_spice: Spice = 5,
    restaurant_id: RestaurantId | None = None,
    limit: Annotated[int, Field(ge=1, le=20)] = 20,
    sort: Literal["rating", "price", "eta"] = "rating",
    dish_only: bool = False,
) -> cat.Results:
    """Search open venues in the profile city. All filters apply together to the same dish. max_price is per unit in INR, max_eta in minutes, min_rating is for the venue. Profile restrictions always apply."""
    p = await run_in_threadpool(profile, uid())
    return cat.search(
        p,
        query,
        cuisine,
        veg,
        max_price,
        min_rating,
        max_eta,
        diet,
        exclude_allergens or [],
        min_spice,
        max_spice,
        restaurant_id,
        limit,
        sort,
        dish_only,
    )


@mcp.tool()
async def get_menu(restaurant_id: RestaurantId) -> cat.Menu:
    """Restaurant details and profile-compatible dishes with individual ETA and allergens. Check is_open."""
    return cat.menu(await run_in_threadpool(profile, uid()), restaurant_id)


@mcp.tool()
async def add_to_cart(
    dish_id: DishId,
    quantity: Count = 1,
    action: Literal["add", "set", "swap", "remove"] = "add",
    replace_id: DishId | None = None,
    expected_version: int | None = None,
    max_total: Money | None = None,
) -> shop.Cart:
    """Edit one restaurant cart. Set changes quantity, swap replaces replace_id atomically. Pass max_total for an explicit hard spending cap. A change voids previous confirmations."""
    return await run_in_threadpool(
        shop.edit,
        uid(),
        dish_id,
        quantity,
        action,
        replace_id,
        expected_version,
        max_total,
    )


@mcp.tool()
async def view_cart() -> shop.Cart:
    """Read this user's cart with total INR, quantity and ETA."""

    def read(user):
        with storage.shopper(user) as (s, _):
            return shop.cart(s)

    return await run_in_threadpool(read, uid())


@mcp.tool()
async def preview_order() -> shop.Preview:
    """Get a five-minute single-use confirmation_id. Display items, total and ETA and wait for explicit approval."""
    return await run_in_threadpool(shop.preview, uid())


@mcp.tool()
async def place_order(
    confirmation_id: Annotated[str, Field(min_length=1, max_length=150)],
) -> shop.Placement:
    """Only after a fresh yes. If placed=false, ask separately about the high total and pass second_confirmation_id as confirmation_id after a second yes."""
    return await run_in_threadpool(shop.place, uid(), confirmation_id)


@mcp.tool()
async def track_order(order_id: str | None = None, usual: bool = False) -> shop.Order:
    """Track your order. Defaults to latest. usual=true returns latest non-cancelled order."""
    return await run_in_threadpool(shop.track, uid(), order_id, False, usual)


@mcp.tool()
async def cancel_order(order_id: str) -> shop.Order:
    """Cancel your own PLACED or ACCEPTED order before the kitchen starts."""
    return await run_in_threadpool(shop.track, uid(), order_id, True)
