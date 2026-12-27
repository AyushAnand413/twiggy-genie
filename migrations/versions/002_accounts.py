"""Account identities, credentials and the initial empty cart."""

from alembic import op

revision = "002_accounts"
down_revision = "001_catalogue"


def upgrade():
    op.execute("""
        CREATE TABLE users (
            id uuid PRIMARY KEY, login text UNIQUE, password_hash text,
            kind text NOT NULL CHECK (kind IN ('customer','eval')),
            CHECK ((kind='eval' AND login IS NULL AND password_hash IS NULL) OR
                   (kind='customer' AND login IS NOT NULL AND password_hash IS NOT NULL))
        )
    """)
    op.execute("""
        CREATE TABLE profiles (
            user_id uuid PRIMARY KEY REFERENCES users(id),
            city text NOT NULL, address text, lat double precision NOT NULL,
            lng double precision NOT NULL, diet text NOT NULL,
            allergens text[] NOT NULL, budget integer NOT NULL CHECK (budget > 0),
            revision bigint NOT NULL DEFAULT 1, memory_enabled boolean NOT NULL DEFAULT false
        )
    """)
    op.execute("""
        CREATE TABLE credentials (
            id uuid PRIMARY KEY, user_id uuid NOT NULL REFERENCES users(id),
            digest text UNIQUE NOT NULL, kind text NOT NULL CHECK (kind IN ('session','eval','assistant')),
            expires_at timestamptz NOT NULL, revoked_at timestamptz
        )
    """)
    op.create_index("credential_owner", "credentials", ["user_id"])
    op.execute("""
        CREATE TABLE carts (
            user_id uuid PRIMARY KEY REFERENCES users(id),
            version bigint NOT NULL DEFAULT 0, restaurant_id text REFERENCES restaurants(id)
        )
    """)
    op.execute("""
        CREATE TABLE request_limits (
            bucket text PRIMARY KEY, starts_at timestamptz NOT NULL, hits integer NOT NULL
        )
    """)


def downgrade():
    for table in ("request_limits", "carts", "credentials", "profiles", "users"):
        op.drop_table(table)
