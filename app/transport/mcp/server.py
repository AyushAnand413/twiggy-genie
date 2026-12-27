import json
from urllib.parse import urlsplit

from fastapi import HTTPException, Request
from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from mcp.shared.version import SUPPORTED_PROTOCOL_VERSIONS
from pydantic import ValidationError
from sqlalchemy import Engine
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect
from starlette.responses import JSONResponse, Response

from app.core.security import Principal, authenticate, bearer
from app.transport.mcp.tools import register_tools


def invalid_envelope(body: bytes) -> Response | None:
    # The pinned SDK echoes envelope validation inputs and logs malformed params.
    # Reject those before dispatch using the same wire models as ServerSession.
    try:
        raw = json.loads(body)
    except (ValueError, RecursionError):
        return JSONResponse(
            {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": types.PARSE_ERROR, "message": "Invalid JSON"},
            },
            400,
        )
    error = {"code": types.INVALID_PARAMS, "message": "Invalid request parameters"}
    try:
        message = types.JSONRPCMessage.model_validate(raw).root
    except ValidationError:
        return JSONResponse({"jsonrpc": "2.0", "id": None, "error": error}, 400)
    try:
        if isinstance(message, types.JSONRPCRequest):
            types.ClientRequest.model_validate(
                message.model_dump(by_alias=True, mode="json", exclude_none=True)
            )
        elif isinstance(message, types.JSONRPCNotification):
            types.ClientNotification.model_validate(
                message.model_dump(by_alias=True, mode="json", exclude_none=True)
            )
    except (ValueError, RecursionError):
        if isinstance(message, types.JSONRPCNotification):
            return Response(status_code=202)
        payload = json.dumps({"jsonrpc": "2.0", "id": message.id, "error": error})
        return Response(
            f"event: message\ndata: {payload}\n\n", media_type="text/event-stream"
        )
    return None


class MCP:
    """ASGI endpoint for one stateless SDK transport, with per-request identity."""

    def __init__(self, engine: Engine, origin: str):
        self.engine = engine
        self.host = urlsplit(origin).netloc
        server = Server("twiggy-genie")
        register_tools(server, engine)
        self.manager = StreamableHTTPSessionManager(
            app=server,
            stateless=True,
            json_response=False,
            security_settings=TransportSecuritySettings(
                allowed_hosts=[self.host], allowed_origins=[origin]
            ),
        )

    def resolve(self, token: str) -> Principal:
        with Session(self.engine) as db:
            return authenticate(db, token, mcp=True)

    async def __call__(self, scope, receive, send):
        request = Request(scope)
        try:
            request.state.actor = await run_in_threadpool(self.resolve, bearer(request))
        except HTTPException as exc:
            response = JSONResponse(
                {"detail": exc.detail}, exc.status_code, headers=exc.headers
            )
            return await response(scope, receive, send)
        # Reject unsafe headers without the SDK reflecting values in logs/errors.
        if request.headers.getlist("host") != [self.host]:
            return await Response("Invalid Host header", 421)(scope, receive, send)
        version = request.headers.get("mcp-protocol-version")
        if version is not None and version not in SUPPORTED_PROTOCOL_VERSIONS:
            return await JSONResponse(
                {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {
                        "code": types.INVALID_REQUEST,
                        "message": "Unsupported protocol version",
                    },
                },
                400,
            )(scope, receive, send)
        if request.method == "POST":
            if (
                request.headers.get("content-type", "").split(";")[0].strip().lower()
                != "application/json"
            ):
                return await Response("Invalid Content-Type header", 400)(
                    scope, receive, send
                )
            try:
                body = await Request(scope, receive).body()
            except ClientDisconnect:
                return
            invalid = invalid_envelope(body)
            if invalid is not None:
                return await invalid(scope, receive, send)

            # Replay the request once. Subsequent receives must still see disconnects.
            async def replay():
                nonlocal body
                if body is None:
                    return await receive()
                payload, body = body, None
                return {"type": "http.request", "body": payload, "more_body": False}

            return await self.manager.handle_request(scope, replay, send)
        await self.manager.handle_request(scope, receive, send)
