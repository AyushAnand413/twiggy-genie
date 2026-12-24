from urllib.parse import urlsplit

from fastapi import HTTPException, Request
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from sqlalchemy import Engine
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse

from app.core.security import Principal, authenticate, bearer
from app.transport.mcp.tools import register_tools


class MCP:
    """ASGI endpoint for one stateless SDK transport, with per-request identity."""

    def __init__(self, engine: Engine, origin: str):
        self.engine = engine
        server = Server("twiggy-genie")
        register_tools(server, engine)
        self.manager = StreamableHTTPSessionManager(
            app=server,
            stateless=True,
            json_response=False,
            security_settings=TransportSecuritySettings(
                allowed_hosts=[urlsplit(origin).netloc], allowed_origins=[origin]
            ),
        )

    def resolve(self, token: str) -> Principal:
        with Session(self.engine) as db:
            return authenticate(db, token)

    async def __call__(self, scope, receive, send):
        request = Request(scope)
        try:
            request.state.actor = await run_in_threadpool(self.resolve, bearer(request))
        except HTTPException as exc:
            response = JSONResponse(
                {"detail": exc.detail}, exc.status_code, headers=exc.headers
            )
            return await response(scope, receive, send)
        await self.manager.handle_request(scope, receive, send)
