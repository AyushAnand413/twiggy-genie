from collections.abc import Iterator
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy import Engine, create_engine, event
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.core.settings import Settings


def make_engine(settings: Settings, *, serving: bool = False) -> Engine:
    url = settings.database_url.get_secret_value()
    if not url.startswith(("postgresql://", "postgresql+psycopg2://")):
        raise ValueError("DATABASE_URL must point to PostgreSQL")
    host = make_url(url).host or ""
    pooled = "-pooler." in host and host.endswith(".neon.tech")
    args = {"connect_timeout": 10 if host.endswith(".neon.tech") else 3}
    if serving and not pooled:
        options = make_url(url).query.get("options", "")
        args["options"] = f"{options} -c lock_timeout=1000 -c statement_timeout=5000"
    engine = create_engine(
        url,
        pool_pre_ping=True,
        pool_timeout=3,
        hide_parameters=True,
        connect_args=args,
    )
    if serving and pooled:
        # Transaction pooling rejects startup options and can change backend between transactions.
        @event.listens_for(engine, "begin")
        def local_limits(connection):
            connection.exec_driver_sql(
                "SET LOCAL lock_timeout=1000; SET LOCAL statement_timeout=5000"
            )

    return engine


def session(request: Request) -> Iterator[Session]:
    with Session(request.app.state.engine) as db:
        yield db


DB = Annotated[Session, Depends(session)]
