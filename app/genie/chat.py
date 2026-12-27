import asyncio
import json
import re
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.core.security import COOKIE, authenticate, bearer, browser_user, throttle
from app.genie import timing
from app.genie.approvals import TurnVault
from app.genie.display import enrich
from app.genie.mcp_client import ToolError, lazy_connect
from app.genie.provider import Unavailable
from app.genie.state import Conflict, Turn, claim, finish, forget, read
from app.genie.turn import run
from app.genie.usage import provider

router = APIRouter(prefix="/api/chat")


def authorize(request):
    with Session(request.app.state.engine) as db:
        if COOKIE in request.cookies:
            if "authorization" in request.headers:
                raise HTTPException(401)
            actor = browser_user(request, db)
        else:
            actor = authenticate(db, bearer(request))
            if actor.kind != "eval":
                raise HTTPException(403)
        throttle(request, db, "chat", 120)
        throttle(request, db, "chat-owner", 60, owner=actor.user_id)
        return actor


@router.get("/{thread}")
def history(request: Request, thread: UUID):
    return read(request.app.state.engine, authorize(request), thread)


@router.delete("/{thread}", status_code=204)
def delete(request: Request, thread: UUID):
    forget(request.app.state.engine, authorize(request), thread)


@router.post("")
def chat(request: Request, t: Turn):
    app = request.app.state
    actor = authorize(request)
    try:
        state = claim(app.engine, actor, t)
    except Conflict:
        raise HTTPException(409, "Reload this conversation.") from None
    return StreamingResponse(
        stream(app, actor, t, state),
        media_type="text/event-stream",
        headers={"X-Accel-Buffering": "no"},
    )


async def stream(app, actor, t, state):
    events = []
    queue = asyncio.Queue()

    def emit(event, data):
        item = {
            "event": event,
            "data": data,
            "revision": state.revision,
            "sequence": len(events) + 1,
            "turn_id": str(t.turn_id),
        }
        events.append(item)
        if event.startswith("tool_") or event == "cart_updated":
            queue.put_nowait(item)

    def stream_text(reply):
        # Sarvam returns structured intents. Stream only the verified reply, never raw model JSON.
        message = reply.get("message", "") if isinstance(reply, dict) else reply
        for part in re.findall(r"(?:\S+\s*){1,3}", message):
            queue.put_nowait(
                {
                    "event": "text_delta",
                    "data": part,
                    "revision": state.revision,
                    "turn_id": str(t.turn_id),
                }
            )

    async def produce():
        try:
            if state.replay is not None:
                for item in state.replay:
                    if (
                        item["event"].startswith("tool_")
                        or item["event"] == "cart_updated"
                    ):
                        queue.put_nowait(item)
                for item in state.replay:
                    if item["event"] == "text":
                        stream_text(item["data"])
                for item in state.replay:
                    if (
                        not item["event"].startswith("tool_")
                        and item["event"] != "cart_updated"
                    ):
                        queue.put_nowait(item)
                return
            origin = str(app.settings.public_origin).rstrip("/")
            attempts = provider(app.engine, app.settings)
            try:
                async with (
                    asyncio.timeout(timing.TURN_SECONDS),
                    lazy_connect(
                        app.engine, actor, t, origin, emit, app=app.internal_mcp
                    ) as call,
                ):
                    try:
                        reply = await run(
                            app.engine,
                            actor,
                            t,
                            state,
                            call,
                            attempts,
                            TurnVault(app.engine, state),
                            emit,
                        )
                    except ToolError as exc:
                        state.pending = ""
                        if exc.code == "OVER_BUDGET":
                            state.pending = "alternatives"
                            reply = "Over budget. Your draft was kept. Show cheaper options?"
                        else:
                            reply = (
                                exc.code
                                + ". Check your cart or order status before retrying."
                            )
                    except ValueError:
                        reply = "Please clarify the dish, quantity and restrictions."
                    except Unavailable:
                        reply = (
                            "Language service unavailable. Try cart, review or track."
                        )
                stream_text(reply)
                emit("text", reply)
                await run_in_threadpool(enrich, app.engine, events)
            except (TimeoutError, ExceptionGroup, Conflict):
                state.pending = "interrupted"
                emit(
                    "error",
                    "Unable to verify the result. Check cart and order status before retrying.",
                )
            await run_in_threadpool(finish, app.engine, actor, t, state, events)
            for item in events:
                if (
                    not item["event"].startswith("tool_")
                    and item["event"] != "cart_updated"
                ):
                    queue.put_nowait(item)
        finally:
            queue.put_nowait(None)

    task = asyncio.create_task(produce())
    try:
        while (item := await queue.get()) is not None:
            if item["event"] == "text_delta":
                yield f"event: text_delta\ndata: {json.dumps(item, sort_keys=True)}\n\n"
                await asyncio.sleep(0)
                continue
            yield f"id: {t.turn_id}:{item['sequence']}\nevent: {item['event']}\ndata: {json.dumps(item, sort_keys=True)}\n\n"
    finally:
        await asyncio.shield(task)
