from alembic import context

from app.core.database import make_engine
from app.core.settings import Settings

engine = make_engine(Settings())
try:
    with engine.connect() as connection:
        context.configure(connection=connection)
        with context.begin_transaction():
            context.run_migrations()
finally:
    engine.dispose()
