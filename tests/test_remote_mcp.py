"""Real Streamable HTTP on loopback, with two independent evaluator identities."""

import asyncio
import json
from contextlib import asynccontextmanager

import httpx
from jsonschema import Draft202012Validator
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from sqlalchemy import text

from app.core.security import digest

NAMES = {
    "search_restaurants",
    "get_menu",
    "view_cart",
    "add_to_cart",
    "preview_order",
    "place_order",
    "track_order",
    "cancel_order",
}


@asynccontextmanager
async def customer(url, **profile_changes):
    profile = {
        "city": "Bengaluru",
        "diet": "veg",
        "allergens": ["peanut"],
        "budget": 500,
    } | profile_changes
    async with httpx.AsyncClient(base_url=url, trust_env=False) as http:
        response = await http.post("/api/eval/token", json=profile)
        response.raise_for_status()
        http.headers["Authorization"] = "Bearer " + response.json()["token"]
        async with (
            streamable_http_client(url + "/mcp", http_client=http) as (read, write, _),
            ClientSession(read, write) as sdk,
        ):
            await sdk.initialize()
            tools = (await sdk.list_tools()).tools
            by_name = {t.name: t for t in tools}
            assert len(tools) == 8 and set(by_name) == NAMES
            for t in tools:
                for schema in (t.inputSchema, t.outputSchema):
                    assert schema["type"] == "object"
                    Draft202012Validator.check_schema(schema)
            assert by_name["track_order"].annotations.readOnlyHint
            assert by_name["cancel_order"].annotations.destructiveHint

            async def call(name, *, error=None, **args):
                spec = by_name[name]
                if error != "INVALID_ARGUMENT":
                    Draft202012Validator(spec.inputSchema).validate(args)
                result = await sdk.call_tool(name, args)
                assert result.isError == bool(error)
                if error:
                    assert result.content[0].text == error
                    return result.content[1].text
                data = result.structuredContent
                Draft202012Validator(spec.outputSchema).validate(data)
                assert (
                    result.content[0].text
                    and json.loads(result.content[1].text) == data
                )
                return data

            yield http, call


async def order(call, http):
    draft = await call("add_to_cart", dish_id="D0005")
    assert draft["total"] == 286
    await call("add_to_cart", dish_id="D0005", error="OVER_BUDGET")
    denied = await http.post("/api/cart", json={"dish_id": "D0005"})
    assert denied.status_code == 409 and denied.json()["code"] == "OVER_BUDGET"
    assert await call("view_cart") == draft
    old = await call("preview_order")
    quote = await call("preview_order")
    await call(
        "place_order", confirmation_id=old["confirmation_id"], error="STALE_REVIEW"
    )
    assert await call("view_cart") == draft
    assert quote["total"] == 286 and quote["expires_at"]
    approval = quote["confirmation_id"]
    placed = await call("place_order", confirmation_id=approval)
    assert placed["status"] == "PLACED"
    await call("place_order", confirmation_id=approval, error="ALREADY_USED")
    return placed["order_id"]


def test_eight_tools(live_server):
    async def exercise():
        async with (
            live_server() as url,
            customer(url) as (http, call),
            customer(url) as (second, other),
        ):
            assert (await call("search_restaurants", query="Idli"))["total_matches"] > 0
            menu = await call("get_menu", restaurant_id="R001")
            assert any(d["id"] == "D0005" and d["eligible"] for d in menu["dishes"])
            assert (
                await http.post("/api/orders", json={"confirmation_id": "invented"})
            ).status_code == 409
            first = await order(call, http)
            tracked = await call("track_order", order_id=first)
            assert tracked == (await http.get("/api/orders/" + first)).json()
            assert tracked["can_cancel"]
            for name in ("track_order", "cancel_order"):
                await other(name, order_id=first, error="NOT_FOUND")
                await call(
                    name, order_id=first, owner_id="forged", error="INVALID_ARGUMENT"
                )
                await call(name, order_id="bad", error="INVALID_ARGUMENT")
            assert not (await other("view_cart"))["lines"]
            oid = await order(other, second)
            cancelled = await other("cancel_order", order_id=oid)
            assert cancelled["status"] == "CANCELLED" and not cancelled["can_cancel"]
            assert await other("cancel_order", order_id=oid) == cancelled
            assert (await second.get("/api/orders/" + oid)).json() == cancelled
            assert (await call("track_order", order_id=first))["can_cancel"]

    asyncio.run(exercise())


def test_sdk_checkout_recovery(live_server, seeded):
    """A client can correct stale inputs, review again and safely retry both approvals."""

    async def exercise():
        async with (
            live_server() as url,
            customer(url, city="Pune", budget=3000, allergens=[]) as (_, call),
        ):
            await call("place_order", error="INVALID_ARGUMENT")
            cart = await call("add_to_cart", dish_id="D0101", quantity=10)
            old = await call("preview_order")
            updated = await call("add_to_cart", dish_id="D0106", quantity=6)
            assert updated["total"] == 2114
            await call(
                "place_order",
                confirmation_id=old["confirmation_id"],
                error="STALE_REVIEW",
            )
            stale = await call(
                "add_to_cart",
                operation="remove",
                dish_id="D0101",
                expected_version=cart["version"],
                error="CART_CHANGED",
            )
            assert json.loads(stale) == updated
            review = await call("preview_order", expected_version=updated["version"])
            with seeded.begin() as db:
                db.execute(
                    text(
                        "UPDATE reviews SET expires_at=clock_timestamp() WHERE digest=:digest"
                    ),
                    {"digest": digest(review["confirmation_id"])},
                )
            hint = await call(
                "place_order",
                confirmation_id=review["confirmation_id"],
                error="EXPIRED",
            )
            assert "preview_order" in hint and "approval" in hint
            assert await call("view_cart") == updated
            review = await call("preview_order")
            args = {
                "confirmation_id": review["confirmation_id"],
                "request_id": "approve-1",
            }
            challenge = await call("place_order", **args)
            assert challenge["status"] == "SECOND_CONFIRMATION_REQUIRED"
            assert await call("place_order", **args) == challenge | {"replayed": True}
            assert challenge["expires_at"] == review["expires_at"]
            assert await call("view_cart") == updated
            args = {
                "confirmation_id": challenge["confirmation_id"],
                "request_id": "approve-2",
            }
            receipt = await call("place_order", **args)
            assert receipt["status"] == "PLACED" and receipt["total"] == 2114
            assert await call("place_order", **args) == receipt | {"replayed": True}
            assert not (await call("view_cart"))["lines"]

    asyncio.run(exercise())


def test_sdk_safe_replacement(live_server):
    async def exercise():
        async with live_server() as url, customer(url) as (_, call):
            original = await call("add_to_cart", dish_id="D2114", request_id="first")
            review = await call("preview_order")
            edit = {
                "operation": "replace",
                "old_dish_id": "D2114",
                "expected_version": original["version"],
            }
            await call(
                "add_to_cart", dish_id="D2103", error="ALLERGEN_CONFLICT", **edit
            )
            assert await call("view_cart") == original
            changed = await call("add_to_cart", dish_id="D2101", **edit)
            assert (
                changed["total"] == original["total"]
                and changed["lines"][0]["dish_id"] == "D2101"
            )
            await call(
                "place_order",
                confirmation_id=review["confirmation_id"],
                error="STALE_REVIEW",
            )
            assert await call("view_cart") == changed

    asyncio.run(exercise())
