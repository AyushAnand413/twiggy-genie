from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.accounts import router
from app.db import make_engine, session
from app.settings import Settings
from app.transport import rest
from app.transport.mcp_server import MCP


def create_app(settings: Settings | None = None) -> FastAPI:
    config = settings or Settings()
    engine = make_engine(config)
    mcp = MCP(engine, str(config.public_origin).rstrip("/"))

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        try:
            async with mcp.manager.run():
                yield
        finally:
            engine.dispose()

    app = FastAPI(title="Twiggy Genie", lifespan=lifespan, redirect_slashes=False)
    app.state.engine = engine

    app.include_router(router)
    app.include_router(rest.router)
    app.add_route("/mcp", mcp)

    @app.exception_handler(RequestValidationError)
    async def invalid_input(request: Request, exc: RequestValidationError):
        return JSONResponse({"detail": "Invalid request"}, status_code=422)

    @app.middleware("http")
    async def check_origin(request: Request, call_next):
        origins = request.headers.getlist("origin")
        if origins and origins != [str(config.public_origin).rstrip("/")]:
            return JSONResponse({"detail": "Invalid origin"}, status_code=403)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.get("/ready")
    def ready(db: Session = Depends(session)):
        try:
            db.execute(text("SELECT 1"))
        except SQLAlchemyError:
            return JSONResponse({"status": "unavailable"}, status_code=503)
        return {"status": "ready"}

    return app
