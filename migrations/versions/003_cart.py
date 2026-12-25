"""Persistent draft and operation outcomes."""

from alembic import op

revision = "003_cart"
down_revision = "002_accounts"


def upgrade():
    op.execute("""
    ALTER TABLE carts ADD COLUMN constraints jsonb NOT NULL DEFAULT '{}';
    CREATE TABLE cart_lines (
      user_id uuid REFERENCES carts(user_id), dish_id text REFERENCES dishes(id),
      quantity integer NOT NULL CHECK(quantity BETWEEN 1 AND 99),
      preferences jsonb NOT NULL, PRIMARY KEY(user_id,dish_id)
    );
    CREATE TABLE requests (
      user_id uuid REFERENCES users(id), operation text, request_id text,
      fingerprint text NOT NULL, outcome jsonb NOT NULL,
      PRIMARY KEY(user_id,operation,request_id)
    )
    """)


def downgrade():
    op.drop_table("requests")
    op.drop_table("cart_lines")
    op.drop_column("carts", "constraints")
