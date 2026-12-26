"""Owner-scoped chat leases and bounded visible outcomes."""

from alembic import op

revision = "006_genie"
down_revision = "005_switch"


def upgrade():
    op.execute("""
    CREATE TABLE model_usage (
      id uuid PRIMARY KEY, created timestamptz NOT NULL DEFAULT now(),
      model text NOT NULL, estimate numeric NOT NULL, prompt integer, completion integer,
      cached integer, reasoning integer, latency_ms integer, http_status smallint
    );
    CREATE TABLE delegations (
      digest text PRIMARY KEY, parent uuid NOT NULL REFERENCES credentials(id) ON DELETE CASCADE,
      owner uuid NOT NULL REFERENCES users(id), expires timestamptz NOT NULL
    );
    CREATE TABLE threads (
      owner uuid REFERENCES users(id), thread uuid NOT NULL,
      revision bigint NOT NULL DEFAULT 0, state jsonb NOT NULL DEFAULT '{}',
      active uuid, deadline timestamptz, updated timestamptz NOT NULL DEFAULT now(),
      PRIMARY KEY(owner,thread)
    );
    CREATE TABLE exchanges (
      owner uuid, thread uuid, turn_id uuid, fingerprint text NOT NULL,
      revision bigint NOT NULL, message text NOT NULL, events jsonb,
      created timestamptz NOT NULL DEFAULT now(),
      PRIMARY KEY(owner,thread,turn_id),
      UNIQUE(owner,thread,revision),
      FOREIGN KEY(owner,thread) REFERENCES threads ON DELETE CASCADE
    )
    """)


def downgrade():
    op.drop_table("model_usage")
    op.drop_table("delegations")
    op.drop_table("exchanges")
    op.drop_table("threads")
