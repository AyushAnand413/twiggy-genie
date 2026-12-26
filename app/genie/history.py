"""Narrow account projections. Live eligibility and status always come from MCP."""

from sqlalchemy import text

from app.commerce.orders import DELIVERED_AT


def metadata(engine, actor):
    with engine.connect() as db:
        return dict(
            db.execute(
                text(
                    """SELECT city,diet,allergens,revision,memory_enabled,budget FROM profiles WHERE user_id=:uid"""
                ),
                {"uid": actor.user_id},
            )
            .mappings()
            .one()
        )


def favourites(engine, actor, city):
    with engine.connect() as db:
        return [
            dict(row)
            for row in db.execute(
                text("""
          WITH recent AS (
            SELECT o.id,o.placed_at,o.snapshot->'cart'->>'restaurant_id' AS restaurant_id
            FROM orders o JOIN profiles p ON p.user_id=o.user_id
            WHERE p.user_id=:uid AND p.memory_enabled AND p.city=:city
            AND o.snapshot->'destination'->>'city'=:city AND o.cancelled_at IS NULL
            AND o.placed_at BETWEEN statement_timestamp()-make_interval(secs=>:delay)-interval '90 days'
                              AND statement_timestamp()-make_interval(secs=>:delay)
            ORDER BY placed_at DESC,id LIMIT 10
          )
          SELECT l.dish_id,r.restaurant_id,count(DISTINCT r.id) AS orders,
              max(r.placed_at) AS latest
          FROM recent r JOIN order_lines l ON l.order_id=r.id
          GROUP BY l.dish_id,r.restaurant_id
          ORDER BY orders DESC,latest DESC,l.dish_id LIMIT 30
        """),
                {"uid": actor.user_id, "city": city, "delay": DELIVERED_AT},
            ).mappings()
        ]


def order_ids(engine, actor, active=False):
    with engine.connect() as db:
        return list(
            db.scalars(
                text("""SELECT id FROM orders WHERE user_id=:uid
          AND (NOT :active OR (cancelled_at IS NULL AND placed_at>statement_timestamp()-make_interval(secs=>:delay)))
          ORDER BY placed_at DESC,id LIMIT 4"""),
                {"uid": actor.user_id, "active": active, "delay": DELIVERED_AT},
            )
        )
