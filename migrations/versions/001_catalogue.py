"""Catalogue with original organiser identifiers."""

from alembic import op

revision = "001_catalogue"
down_revision = None


def upgrade():
    op.execute("""
        CREATE TABLE restaurants (
            id text PRIMARY KEY, name text NOT NULL, city text NOT NULL,
            cuisine text NOT NULL, description text NOT NULL, lat double precision NOT NULL,
            lng double precision NOT NULL, rating double precision NOT NULL,
            open_hours text NOT NULL, is_open boolean NOT NULL,
            price_band integer NOT NULL CHECK (price_band BETWEEN 1 AND 4)
        )
    """)
    op.create_index("restaurant_lookup", "restaurants", ["city", "is_open", "cuisine"])
    op.execute("""
        CREATE TABLE dishes (
            id text PRIMARY KEY, restaurant_id text NOT NULL REFERENCES restaurants(id),
            name text NOT NULL, rating double precision NOT NULL,
            veg_type text NOT NULL CHECK (veg_type IN ('veg', 'egg', 'nonveg')),
            jain_friendly boolean NOT NULL, spice_level integer NOT NULL CHECK (spice_level BETWEEN 0 AND 5),
            allergens text[] NOT NULL, price integer NOT NULL CHECK (price > 0),
            prep_minutes integer NOT NULL CHECK (prep_minutes >= 0)
        )
    """)
    op.create_index("menu_lookup", "dishes", ["restaurant_id", "id"])


def downgrade():
    op.drop_table("dishes")
    op.drop_table("restaurants")
