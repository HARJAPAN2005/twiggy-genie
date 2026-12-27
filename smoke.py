"""Remote SDK conformance and checkout smoke test using only disposable accounts."""

import asyncio
import sys

import httpx
from jsonschema import validate
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

NAMES = set(
    "search_restaurants get_menu add_to_cart view_cart preview_order place_order track_order cancel_order".split()
)


async def smoke(base):
    async with httpx.AsyncClient(base_url=base, timeout=100) as client:
        response = await client.post(
            "/api/eval/token",
            json=dict(city="Bengaluru", diet="veg", budget=500, allergens=["peanut"]),
        )
        response.raise_for_status()
        assert (await client.post("/mcp", json={})).status_code == 401
        client.headers["Authorization"] = "Bearer " + response.json()["token"]
        async with streamable_http_client(base + "/mcp", http_client=client) as (
            read,
            write,
            _,
        ):
            async with ClientSession(read, write) as session:
                hello = await session.initialize()
                print("MCP", hello.protocolVersion)
                tools = (await session.list_tools()).tools
                assert {t.name for t in tools} == NAMES
                assert all(t.inputSchema and t.outputSchema for t in tools)

                async def call(name, fail=False, **args):
                    result = await session.call_tool(name, args)
                    assert result.isError == fail, name
                    assert any(c.type == "text" and c.text for c in result.content)
                    if not fail:
                        tool = next(t for t in tools if t.name == name)
                        validate(args, tool.inputSchema)
                        validate(result.structuredContent, tool.outputSchema)
                    return result.structuredContent

                found = await call(
                    "search_restaurants",
                    veg=True,
                    max_price=300,
                    max_eta=30,
                    min_spice=4,
                )
                assert found["restaurants"]
                menu = await call("get_menu", restaurant_id="R001")
                assert "D0001" in {d["id"] for d in menu["dishes"]}
                await call("place_order", True)
                await call("place_order", True, confirmation_id="not-issued")
                await call("add_to_cart", True, dish_id="D0002")
                await call("add_to_cart", dish_id="D0001")
                assert (await call("view_cart"))["total"] == 343
                key = (await call("preview_order"))["confirmation_id"]
                order = (await call("place_order", confirmation_id=key))["order"]
                await call("place_order", True, confirmation_id=key)
                assert (await call("track_order", order_id=order["order_id"]))[
                    "status"
                ] in ["PLACED", "ACCEPTED"]
                assert (await call("cancel_order", order_id=order["order_id"]))[
                    "status"
                ] == "CANCELLED"
                # A second token gives this check a higher saved budget.
                high = await client.post("/api/eval/token", json={"budget": 5000})
                client.headers["Authorization"] = (
                    "Bearer " + high.raise_for_status().json()["token"]
                )
                await call("track_order", True, order_id=order["order_id"])
                assert (await call("add_to_cart", dish_id="D0001", quantity=7))[
                    "total"
                ] == 2401
                key = (await call("preview_order"))["confirmation_id"]
                challenge = await call("place_order", confirmation_id=key)
                assert (
                    not challenge["placed"]
                    and not (await client.get("/api/orders")).json()
                )
                await call("place_order", True, confirmation_id=key)
                placed = await call(
                    "place_order", confirmation_id=challenge["second_confirmation_id"]
                )
                assert placed["placed"]
                await call("cancel_order", order_id=placed["order_id"])
                print(
                    "PASS · bearer authentication, 8 typed tools, menu, diet rejection, preview, replay, track and cancel"
                )


if __name__ == "__main__":
    asyncio.run(
        smoke(
            (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000").rstrip("/")
        )
    )
