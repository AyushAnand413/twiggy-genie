"""Short owner-scoped streams. Hold no database session across a sleep or yield."""

import asyncio
import json
from pathlib import Path
from time import monotonic
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse
from sqlalchemy import text
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.catalog.cities import POINTS
from app.catalog.search import catalogue
from app.commerce.orders import recent_stages
from app.core.security import COOKIE, browser_user, throttle
from app.genie.approvals import available
from app.genie.history import order_ids
from app.genie.mcp_client import ToolError, connect
from app.transport.contracts import Choice

STATIC = Path(__file__).resolve().parents[2] / "static"
router = APIRouter()


@router.get("/", include_in_schema=False)
def page():
    return FileResponse(
        STATIC / "index.html",
        headers={
            "Content-Security-Policy": "default-src 'self'; script-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        },
    )


@router.get("/api/web/session")
def session(request: Request):
    info = {"active": False, "guest": True, "cities": POINTS}
    if COOKIE in request.cookies:
        with Session(request.app.state.engine) as db:
            try:
                actor = browser_user(request, db)
            except HTTPException as exc:
                if exc.status_code != 401:
                    raise
            else:
                info["active"] = True
                info["guest"] = db.scalar(
                    text("SELECT login IS NULL FROM users WHERE id=:uid"),
                    {"uid": actor.user_id},
                )
    return info


@router.get("/api/web/catalogue")
def storefront(request: Request) -> list[Choice]:
    with Session(request.app.state.engine) as db:
        actor = None
        if COOKIE in request.cookies:
            try:
                actor = browser_user(request, db)
            except HTTPException as exc:
                if exc.status_code != 401:
                    raise
        return catalogue(db, actor)


def authorize(request, limited=False):
    with Session(request.app.state.engine) as db:
        actor = browser_user(request, db)
        if limited:
            throttle(request, db, "snapshot", 60, owner=actor.user_id)
        return actor


@router.get("/api/web/version")
def version(request: Request, thread: UUID | None = None, revision: int = 0):
    with Session(request.app.state.engine) as db:
        actor = browser_user(request, db)
        row = (
            db.execute(
                text("""
        SELECT c.version,p.revision,
        (SELECT expires_at FROM reviews WHERE user_id=c.user_id AND state='active'
         AND expires_at>now() LIMIT 1) AS expiry,
        (SELECT max(placed_at) FROM orders WHERE user_id=c.user_id) AS latest,
        (SELECT max(cancelled_at) FROM orders WHERE user_id=c.user_id) AS cancelled
        FROM carts c JOIN profiles p USING(user_id) WHERE c.user_id=:uid
        """),
                {"uid": actor.user_id},
            )
            .mappings()
            .one()
        )
        data = {
            k: v.isoformat() if hasattr(v, "isoformat") else v for k, v in row.items()
        }

        data["stages"] = recent_stages(db, actor)
        if thread:
            data["approval_available"] = available(db, actor.user_id, thread, revision)
        return data


async def stream_versions(request, after):
    end = monotonic() + 25
    previous = None
    while monotonic() < end:
        try:
            current = await run_in_threadpool(version, request)
        except HTTPException:
            return
        if current != previous and (previous or current["version"] >= after):
            yield "event: version\ndata: " + json.dumps(current) + "\n\n"
        previous = current
        await asyncio.sleep(min(2, max(0, end - monotonic())))
    yield "event: reconnect\ndata: {}\n\n"


@router.get("/api/web/events")
async def events(request: Request, after: int = 0):
    await run_in_threadpool(authorize, request)
    return StreamingResponse(
        stream_versions(request, after),
        media_type="text/event-stream",
        headers={"X-Accel-Buffering": "no"},
    )


@router.post("/api/web/snapshot")
async def snapshot(request: Request):
    app = request.app.state
    actor = await run_in_threadpool(authorize, request, True)
    origin = str(app.settings.public_origin).rstrip("/")
    ids = await run_in_threadpool(order_ids, app.engine, actor)
    try:
        async with connect(
            app.engine, actor, None, origin, lambda *_: None, app=app.internal_mcp
        ) as call:
            cart = await call("view_cart")
            orders = [await call("track_order", order_id=str(key)) for key in ids]
    except (ToolError, TimeoutError, ExceptionGroup):
        raise HTTPException(503, "Refresh unavailable") from None
    return {"cart": cart, "orders": orders}
