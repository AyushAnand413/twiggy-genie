from collections.abc import Iterator
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy import Engine, create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.core.settings import Settings


def make_engine(settings: Settings, *, serving: bool = False) -> Engine:
    url = settings.database_url.get_secret_value()
    if not url.startswith(("postgresql://", "postgresql+psycopg2://")):
        raise ValueError("DATABASE_URL must point to PostgreSQL")
    args = {"connect_timeout": 3}
    if serving:
        # Preserve existing connection options such as the isolated test search path.
        options = make_url(url).query.get("options", "")
        args["options"] = f"{options} -c lock_timeout=1000 -c statement_timeout=5000"
    return create_engine(
        url,
        pool_pre_ping=True,
        pool_timeout=3,
        hide_parameters=True,
        connect_args=args,
    )


def session(request: Request) -> Iterator[Session]:
    with Session(request.app.state.engine) as db:
        yield db


DB = Annotated[Session, Depends(session)]
