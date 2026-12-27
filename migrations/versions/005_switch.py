"""Keep one pending switch quote on the locked cart."""

from alembic import op

revision = "005_switch"
down_revision = "004_checkout"


def upgrade():
    op.execute("ALTER TABLE carts ADD COLUMN switch_quote jsonb")


def downgrade():
    op.drop_column("carts", "switch_quote")
