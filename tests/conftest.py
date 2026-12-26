import os
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url


@pytest.fixture(scope="session")
def database():
    """Only ever create/drop our own temporary schema in a dedicated test DB."""
    url = os.environ.get("TEST_DATABASE_URL")
    if not url or not (make_url(url).database or "").endswith("_test"):
        pytest.fail(
            "Set TEST_DATABASE_URL to a dedicated PostgreSQL database ending in _test"
        )
    from alembic import command
    from alembic.config import Config

    schema = "case_" + uuid4().hex
    admin = create_engine(url)
    with admin.begin() as conn:
        conn.execute(text(f"CREATE SCHEMA {schema}"))
    test_url = make_url(url).update_query_dict({"options": f"-csearch_path={schema}"})
    engine = create_engine(test_url)
    try:
        with pytest.MonkeyPatch.context() as patch:
            patch.setenv("DATABASE_URL", test_url.render_as_string(hide_password=False))
            command.upgrade(Config("alembic.ini"), "head")
            yield engine
    finally:
        engine.dispose()
        with admin.begin() as conn:
            conn.execute(text(f"DROP SCHEMA {schema} CASCADE"))
        admin.dispose()


@pytest.fixture(scope="session")
def seeded(database):
    from pathlib import Path

    from app.catalog.seed import seed_catalog

    seed_catalog(Path("data"))
    return database


@pytest.fixture
def client(seeded):
    from fastapi.testclient import TestClient

    from app.core.settings import Settings
    from app.main import create_app

    origin = "https://localhost:8000"
    with TestClient(
        create_app(Settings(public_origin=origin)),
        base_url=origin,
        # Independent clients must not consume each other’s rate limits.
        client=(uuid4().hex, 50000),
        headers={"origin": origin},
    ) as api:
        yield api


@pytest.fixture
def stock(seeded):
    def reset(**items):
        with seeded.begin() as db:
            db.execute(text("DELETE FROM inventory"))
            if items:
                db.execute(
                    text("INSERT INTO inventory VALUES (:dish,:remaining)"),
                    [{"dish": d, "remaining": n} for d, n in items.items()],
                )

    yield reset
    reset()


@pytest.fixture
def live_server(seeded):
    import asyncio
    import socket
    from contextlib import asynccontextmanager

    import uvicorn

    from app.core.settings import Settings
    from app.main import create_app

    @asynccontextmanager
    async def serve():
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            url = f"http://127.0.0.1:{sock.getsockname()[1]}"
            app = create_app(Settings(public_origin=url))
            server = uvicorn.Server(
                uvicorn.Config(app, log_level="error", ws="none", access_log=False)
            )
            task = asyncio.create_task(server.serve(sockets=[sock]))
            try:
                async with asyncio.timeout(30):
                    while not server.started:
                        if task.done():
                            await task
                            pytest.fail("Server did not start")
                        await asyncio.sleep(0.02)
                # Bound startup only. Each chat turn has its own deadline.
                yield url
            finally:
                server.should_exit = True
                await task

    return serve
