from alembic import context

from app.db import make_engine
from app.settings import Settings

engine = make_engine(Settings())
try:
    with engine.connect() as connection:
        context.configure(connection=connection)
        with context.begin_transaction():
            context.run_migrations()
finally:
    engine.dispose()
