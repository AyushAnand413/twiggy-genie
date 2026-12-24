from collections.abc import Iterator
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session

from app.core.settings import Settings


def make_engine(settings: Settings) -> Engine:
    url = settings.database_url.get_secret_value()
    if not url.startswith(("postgresql://", "postgresql+psycopg2://")):
        raise ValueError("DATABASE_URL must point to PostgreSQL")
    return create_engine(
        url,
        pool_pre_ping=True,
        pool_timeout=3,
        hide_parameters=True,
        connect_args={"connect_timeout": 3},
    )


def session(request: Request) -> Iterator[Session]:
    with Session(request.app.state.engine) as db:
        yield db


DB = Annotated[Session, Depends(session)]
