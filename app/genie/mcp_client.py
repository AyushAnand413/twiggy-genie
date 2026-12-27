import asyncio
import json
from contextlib import AsyncExitStack, asynccontextmanager
from secrets import token_urlsafe
from time import monotonic

import httpx
from jsonschema import Draft202012Validator
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from pydantic import TypeAdapter
from sqlalchemy import text
from starlette.concurrency import run_in_threadpool

from app.commerce.contracts import Cart, Order, OrderStatus, Review
from app.core.security import digest
from app.genie import timing
from app.genie.state import check
from app.transport.contracts import MenuResult, SearchResult

RESULTS = {
    "search_restaurants": SearchResult,
    "get_menu": MenuResult,
    "view_cart": Cart,
    "add_to_cart": Cart,
    "preview_order": Review,
    "place_order": Order | Review,
    "track_order": OrderStatus,
    "cancel_order": OrderStatus,
}
WRITES = {"add_to_cart", "preview_order", "place_order", "cancel_order"}
ERRORS = {
    "INVALID_ARGUMENT",
    "NOT_FOUND",
    "SWITCH_CHANGED",
    "SWITCH_REQUIRED",
    "CART_CHANGED",
    "CLOSED",
    "OUT_OF_CITY",
    "DIET_CONFLICT",
    "ALLERGEN_CONFLICT",
    "OVER_BUDGET",
    "SPICE_MISMATCH",
    "ETA_EXCEEDED",
    "OUT_OF_STOCK",
    "EXPIRED",
    "STALE_REVIEW",
    "INVALID_CONFIRMATION",
    "ALREADY_USED",
    "EMPTY_CART",
    "REQUEST_CONFLICT",
    "INVALID_SWITCH",
    "LINE_NOT_FOUND",
    "QUANTITY_LIMIT",
    "DUPLICATE_LINE",
    "PREFERENCE_CONFLICT",
    "TOO_LATE_TO_CANCEL",
    "INVENTORY_UNAVAILABLE",
    "COMMERCE_UNAVAILABLE",
    "MENU_UNAVAILABLE",
    "STALE_CURSOR",
    "INTERNAL_ERROR",
}


class ToolError(Exception):
    def __init__(self, code, proposal=None):
        super().__init__(code)
        self.code = code
        self.proposal = proposal


def delegation(engine, actor, key, remove=False):
    with engine.begin() as db:
        db.execute(
            text("DELETE FROM delegations WHERE expires<=now() OR digest=:key"),
            {"key": key},
        )
        if not remove:
            db.execute(
                text(
                    """INSERT INTO delegations VALUES (:key,:parent,:owner,now()+make_interval(secs => :lease))"""
                ),
                {
                    "key": key,
                    "parent": actor.credential_id,
                    "owner": actor.user_id,
                    "lease": timing.lease_seconds(),
                },
            )


SCHEMAS = {
    k: Draft202012Validator(TypeAdapter(v).json_schema()) for k, v in RESULTS.items()
}


def parse(name, response):
    try:
        if name not in RESULTS or (
            not response.isError
            and not SCHEMAS[name].is_valid(response.structuredContent)
        ):
            raise ToolError("INVALID_RESULT")
        return _decode(name, response)
    except (ValueError, IndexError, AttributeError, KeyError, TypeError):
        raise ToolError("INVALID_RESULT") from None


def _decode(name, response):
    if response.isError:
        code = response.content[0].text
        if code not in ERRORS:
            raise ToolError("INVALID_RESULT")
        if code in {"SWITCH_REQUIRED", "SWITCH_CHANGED"}:
            data = json.loads(response.content[1].text)
            proposal = data["proposal"]
            if name != "add_to_cart" or data["code"] != code:
                raise ToolError("INVALID_RESULT")
            switch = (
                Cart.model_validate(data["cart"]),
                Cart.model_validate(proposal["replacement"]),
                proposal["proposal_id"],
            )
            raise ToolError(code, switch)
        raise ToolError(code)
    return TypeAdapter(RESULTS[name]).validate_python(response.structuredContent)


@asynccontextmanager
async def lazy_connect(engine, actor, t, origin, emit, *, app=None):
    async with AsyncExitStack() as stack:
        session = None

        async def call(name, **kwargs):
            nonlocal session
            if session is None:
                session = await stack.enter_async_context(
                    connect(engine, actor, t, origin, emit, app=app)
                )
            return await session(name, **kwargs)

        yield call


@asynccontextmanager
async def connect(engine, actor, t, origin, emit, *, app=None):
    token = "genie." + token_urlsafe(32)
    # Windows may try IPv6 first while the development server binds only IPv4.
    url = httpx.URL(origin)
    headers = {"Authorization": "Bearer " + token}
    if url.scheme == "http" and url.host == "localhost":
        headers["Host"] = url.netloc.decode("ascii")
        url = url.copy_with(host="127.0.0.1")
    key = digest(token)
    await run_in_threadpool(delegation, engine, actor, key)
    try:
        async with (
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app) if app is not None else None,
                headers=headers,
                trust_env=False,
                follow_redirects=False,
                timeout=3,
            ) as http,
            streamable_http_client(str(url.join("/mcp")), http_client=http) as (
                read,
                write,
                _,
            ),
            ClientSession(read, write) as sdk,
        ):
            async with asyncio.timeout(3):
                await sdk.initialize()
            count = 0

            async def call(name, **params):
                nonlocal count
                if name not in RESULTS or count >= 8:
                    raise ToolError("TOOL_LIMIT")
                if t is None and name not in {"view_cart", "track_order"}:
                    raise ToolError("INVALID_ARGUMENT")
                if name in WRITES:
                    params["request_id"] = digest(
                        f"{t.thread}:{t.turn_id}:{count + 1}:{name}"
                    )
                # A lost reply can follow a commit. Replay only the identical command.
                for attempt in range(2):
                    if t is not None:
                        await run_in_threadpool(check, engine, actor, t)
                    count += 1
                    emit("tool_started", name)
                    start = monotonic()
                    ok = False
                    try:
                        async with asyncio.timeout(3):
                            result = await sdk.call_tool(name, params)
                        parsed = parse(name, result)
                        ok = True
                        return parsed
                    except (TimeoutError, httpx.TransportError):
                        if attempt or count >= 8:
                            raise ToolError("OUTCOME_UNKNOWN") from None
                    finally:
                        emit(
                            "tool_finished",
                            {
                                "name": name,
                                "ok": ok,
                                "ms": round((monotonic() - start) * 1000),
                            },
                        )

            yield call
    finally:
        await run_in_threadpool(delegation, engine, actor, key, True)
