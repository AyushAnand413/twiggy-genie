import asyncio
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.orm import Session
from test_checkout import buyer

from app.core.security import authenticate


def test_session_and_budget(live_server, seeded):
    import pytest

    from app.genie.mcp_client import ToolError, connect
    from app.genie.state import Turn, claim

    with Session(seeded) as db:
        actor = authenticate(db, buyer(seeded)["Authorization"].split()[1])
    t = Turn(thread=uuid4(), turn_id=uuid4(), expected_revision=0, text="show dishes")
    claim(seeded, actor, t)

    async def run():
        async with (
            live_server() as url,
            connect(seeded, actor, t, url, lambda *args: None) as call,
        ):
            with pytest.raises(ToolError):
                await call("secret")
            c = (await call("search_restaurants", query="dosa")).choices[0]
            await call("get_menu", restaurant_id=c.restaurant_id)
            v = await call("view_cart")
            await call("add_to_cart", dish_id=c.dish_id, expected_version=v.version)
            q = await call("preview_order")
            order = await call("place_order", confirmation_id=q.confirmation_id)
            await call("track_order", order_id=order.order_id)
            assert (
                await call("cancel_order", order_id=order.order_id)
            ).status == "CANCELLED"
            with pytest.raises(ToolError):
                await call("view_cart")

    asyncio.run(run())
    with seeded.connect() as db:
        assert not db.scalar(text("select count(*) from delegations"))


def test_revocation(seeded):
    import pytest
    from fastapi import HTTPException

    from app.core.security import digest
    from app.genie.mcp_client import delegation

    with Session(seeded) as db:
        actor = authenticate(db, buyer(seeded)["Authorization"].split()[1])
        token = "genie." + uuid4().hex
        delegation(seeded, actor, digest(token))
        try:
            assert authenticate(db, token, mcp=True).user_id == actor.user_id
            with pytest.raises(HTTPException):
                authenticate(db, token)
            db.execute(
                text("UPDATE credentials SET revoked_at=now() WHERE id=:id"),
                {"id": actor.credential_id},
            )
            db.commit()
            with pytest.raises(HTTPException):
                authenticate(db, token, mcp=True)
        finally:
            delegation(seeded, actor, digest(token), True)


def test_no_session_for_language_only(monkeypatch):
    from app.genie import mcp_client

    def unexpected(*args):
        raise AssertionError("unnecessary child credential")

    monkeypatch.setattr(mcp_client, "delegation", unexpected)

    async def run():
        async with mcp_client.lazy_connect(None, None, None, None, None):
            pass

    asyncio.run(run())


def test_reject_malformed_tool_results():
    import pytest
    from mcp.types import CallToolResult

    from app.genie.mcp_client import ToolError, parse

    for response in [
        CallToolResult(isError=True, content=[]),
        CallToolResult(
            isError=True, content=[{"type": "text", "text": "SWITCH_REQUIRED"}]
        ),
        CallToolResult(
            content=[],
            structuredContent={
                "version": "0",
                "restaurant_id": None,
                "lines": [],
                "constraints": {},
                "total": 0,
                "eta_minutes": None,
                "conflicts": [],
            },
        ),
    ]:
        with pytest.raises(ToolError, match="INVALID_RESULT"):
            parse("view_cart", response)


def test_uncertain_write_reuses_key(monkeypatch, seeded, live_server):
    from app.core.security import authenticate
    from app.genie.mcp_client import ClientSession, connect
    from app.genie.state import Turn, claim

    with Session(seeded) as db:
        actor = authenticate(db, buyer(seeded)["Authorization"].split()[1])
    turn = Turn(thread=uuid4(), turn_id=uuid4(), expected_revision=0, text="add")
    claim(seeded, actor, turn)
    original = ClientSession.call_tool
    keys = []

    async def lost(self, name, params):
        result = await original(self, name, params)
        if name == "add_to_cart":
            keys.append(params["request_id"])
            if len(keys) == 1:
                raise TimeoutError
        return result

    monkeypatch.setattr(ClientSession, "call_tool", lost)

    async def run():
        async with (
            live_server() as url,
            connect(seeded, actor, turn, url, lambda *a: None) as call,
        ):
            chosen = (await call("search_restaurants")).choices[0]
            result = await call(
                "add_to_cart", expected_version=0, dish_id=chosen.dish_id
            )
            assert result.replayed and result.lines[0].quantity == 1
            assert (await call("view_cart")).version == 1

    asyncio.run(run())
    assert len(keys) == 2 and keys[0] == keys[1]


def test_internal_sdk_uses_authenticated_endpoint(seeded):
    from app.genie.mcp_client import connect
    from app.main import create_app

    with Session(seeded) as db:
        actor = authenticate(db, buyer(seeded)["Authorization"].split()[1])

    async def run():
        app = create_app()
        origin = str(app.state.settings.public_origin).rstrip("/")
        async with (
            app.router.lifespan_context(app),
            connect(seeded, actor, None, origin, lambda *_: None, app=app) as call,
        ):
            assert not (await call("view_cart")).lines

    asyncio.run(run())
