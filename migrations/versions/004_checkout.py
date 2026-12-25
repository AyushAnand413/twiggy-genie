"""Single active challenge per owner, append-only receipts and optional stock."""

from alembic import op

revision = "004_checkout"
down_revision = "003_cart"


def upgrade():
    op.execute("""
    CREATE TABLE reviews (
      digest text PRIMARY KEY, user_id uuid NOT NULL REFERENCES carts(user_id),
      root_id uuid NOT NULL, stage smallint NOT NULL CHECK(stage IN (1,2)),
      expires_at timestamptz NOT NULL, snapshot jsonb NOT NULL,
      state text NOT NULL DEFAULT 'active' CHECK(state IN ('active','used','stale')),
      nonce text, UNIQUE(root_id,stage)
    );
    CREATE UNIQUE INDEX one_active_review ON reviews(user_id) WHERE state='active';
    CREATE TABLE inventory (
      dish_id text PRIMARY KEY REFERENCES dishes(id),
      remaining integer NOT NULL CHECK(remaining>=0)
    );
    CREATE TABLE orders (
      id uuid PRIMARY KEY, user_id uuid NOT NULL REFERENCES users(id), root_id uuid UNIQUE NOT NULL,
      total bigint NOT NULL CHECK(total>0), snapshot jsonb NOT NULL,
      placed_at timestamptz NOT NULL DEFAULT clock_timestamp(), cancelled_at timestamptz
    );
    CREATE INDEX order_history ON orders(user_id,placed_at DESC);
    CREATE TABLE order_lines (
      order_id uuid REFERENCES orders(id), dish_id text NOT NULL,
      quantity integer NOT NULL CHECK(quantity BETWEEN 1 AND 99),
      unit_price integer NOT NULL CHECK(unit_price>0), tracked boolean NOT NULL,
      snapshot jsonb NOT NULL, PRIMARY KEY(order_id,dish_id)
    );
    CREATE FUNCTION immutable_receipt() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      RAISE EXCEPTION 'Receipt snapshots cannot be changed';
    END $$;
    CREATE TRIGGER protect_order BEFORE UPDATE OF id,user_id,root_id,total,snapshot,placed_at OR DELETE
      ON orders FOR EACH ROW EXECUTE FUNCTION immutable_receipt();
    CREATE TRIGGER protect_line BEFORE UPDATE OR DELETE
      ON order_lines FOR EACH ROW EXECUTE FUNCTION immutable_receipt()
    """)


def downgrade():
    for table in ("order_lines", "orders", "inventory", "reviews"):
        op.drop_table(table)
    op.execute("DROP FUNCTION immutable_receipt()")
