import logging
from contextlib import asynccontextmanager
from time import perf_counter
from uuid import uuid4

import httpx
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.exc import TimeoutError as PoolTimeout

from app.accounts.routes import router
from app.accounts.service import PasswordBusy
from app.commerce.operations import Rejected
from app.core.database import DB, make_engine
from app.core.settings import Settings
from app.genie import chat
from app.transport import rest
from app.transport.mcp.server import MCP
from app.web import events, voice


def create_app(settings: Settings | None = None) -> FastAPI:
    config = settings or Settings()
    engine = make_engine(config, serving=True)
    mcp = MCP(engine, str(config.public_origin).rstrip("/"))

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        try:
            async with (
                mcp.manager.run(),
                httpx.AsyncClient(trust_env=False, timeout=20) as voice_client,
            ):
                app.state.voice_client = voice_client
                yield
        finally:
            engine.dispose()

    app = FastAPI(title="Twiggy Genie", lifespan=lifespan, redirect_slashes=False)
    app.state.internal_mcp = app if config.internal_mcp else None
    app.state.engine = engine
    app.state.settings = config
    app.include_router(chat.router)
    app.include_router(events.router)
    app.include_router(voice.router)
    # Vercel serves public/ at the edge and omits it from the Python bundle.
    if events.STATIC.is_dir():
        app.add_api_route("/", events.page, methods=["GET"], include_in_schema=False)
        app.mount("/static", StaticFiles(directory=events.STATIC), name="static")

    app.include_router(router)
    app.include_router(rest.router)
    app.add_route("/mcp", mcp)

    @app.exception_handler(OperationalError)
    @app.exception_handler(PoolTimeout)
    @app.exception_handler(PasswordBusy)
    async def unavailable(request: Request, exc: Exception):
        if isinstance(exc, OperationalError):
            code = getattr(exc.orig, "pgcode", None)
            # Connection failures, lock and statement deadlines, shutdown and capacity.
            if (
                code
                and not code.startswith("08")
                and code not in {"55P03", "57014", "57P01", "57P02", "57P03", "53300"}
            ):
                raise exc
        return JSONResponse(
            {"detail": "Temporarily unavailable"},
            status_code=503,
            headers={"Retry-After": "1"},
        )

    @app.exception_handler(Rejected)
    async def rejected(request: Request, exc: Rejected):
        return JSONResponse(
            exc.data(), status_code=404 if exc.code == "NOT_FOUND" else 409
        )

    @app.exception_handler(RequestValidationError)
    async def invalid_input(request: Request, exc: RequestValidationError):
        return JSONResponse({"detail": "Invalid request"}, status_code=422)

    @app.middleware("http")
    async def check_origin(request: Request, call_next):
        origins = request.headers.getlist("origin")
        if origins and origins != [str(config.public_origin).rstrip("/")]:
            return JSONResponse({"detail": "Invalid origin"}, status_code=403)
        start = perf_counter()
        response = await call_next(request)
        request_id = uuid4().hex
        response.headers["X-Request-ID"] = request_id
        logging.getLogger(__name__).info(
            "route=%s status=%d ms=%.1f request=%s",
            getattr(request.scope.get("route"), "path", "unmatched"),
            response.status_code,
            (perf_counter() - start) * 1000,
            request_id,
        )
        response.headers["Cache-Control"] = (
            "public, max-age=3600"
            if request.url.path.startswith("/static/") and response.status_code == 200
            else "no-store"
        )
        return response

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.get("/ready")
    def ready(db: DB):
        try:
            if not db.scalar(
                text("""
                SELECT EXISTS(SELECT 1 FROM alembic_version WHERE version_num='006_genie')
                   AND EXISTS(SELECT 1 FROM dishes d JOIN restaurants r ON r.id=d.restaurant_id)
            """)
            ):
                return JSONResponse({"status": "unavailable"}, status_code=503)
        except SQLAlchemyError:
            return JSONResponse({"status": "unavailable"}, status_code=503)
        return {"status": "ready"}

    return app
