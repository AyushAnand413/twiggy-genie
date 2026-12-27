import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_checkout import buyer
from test_orders import purchase

from app.core.security import authenticate


def test_history(seeded, client):
    from app.genie.history import favourites

    headers = buyer(seeded)
    with Session(seeded) as db:
        actor = authenticate(db, headers["Authorization"].split()[1])
        other = authenticate(db, buyer(seeded)["Authorization"].split()[1])

    def delivered():
        order = purchase(client, headers)
        with seeded.begin() as db:
            db.execute(text("ALTER TABLE orders DISABLE TRIGGER protect_order"))
            db.execute(
                text(
                    "UPDATE orders SET placed_at=now()-interval '110 seconds' WHERE id=:id"
                ),
                {"id": order["order_id"]},
            )
            db.execute(text("ALTER TABLE orders ENABLE TRIGGER protect_order"))
        return order["order_id"]

    delivered()

    def meals(a=actor, city="Bengaluru"):
        return favourites(seeded, a, city)

    assert not meals()
    with seeded.begin() as db:
        db.execute(
            text("UPDATE profiles SET memory_enabled=true WHERE user_id IN (:a,:b)"),
            {"a": actor.user_id, "b": other.user_id},
        )
    assert meals()[0]["orders"] == 1
    assert not meals(other) and not meals(city="Delhi")
    second = delivered()
    assert meals()[0]["orders"] == 2
    with seeded.begin() as db:
        db.execute(
            text("UPDATE orders SET cancelled_at=now() WHERE id=:id"), {"id": second}
        )
    assert meals()[0]["orders"] == 1
    for _ in range(10):
        delivered()
    assert meals()[0]["orders"] == 10


def test_upgrade_from_phase_four(database, monkeypatch):
    from uuid import uuid4

    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine

    schema = "upgrade_" + uuid4().hex
    url = database.url.update_query_dict({"options": f"-csearch_path={schema}"})
    monkeypatch.setenv("DATABASE_URL", url.render_as_string(hide_password=False))
    upgrade = create_engine(url)
    uid = uuid4()
    with database.begin() as db:
        db.execute(text(f"CREATE SCHEMA {schema}"))
    try:
        cfg = Config("alembic.ini")
        command.upgrade(cfg, "005_switch")
        with upgrade.begin() as db:
            db.execute(
                text("INSERT INTO users(id,kind) VALUES (:id,'eval')"), {"id": uid}
            )
            db.execute(
                text("INSERT INTO carts(user_id,version) VALUES (:id,7)"), {"id": uid}
            )
        command.upgrade(cfg, "head")
        with upgrade.connect() as db:
            assert (
                db.scalar(
                    text("SELECT version FROM carts WHERE user_id=:id"), {"id": uid}
                )
                == 7
            )
            assert (
                db.scalar(text("SELECT version_num FROM alembic_version"))
                == "006_genie"
            )
    finally:
        upgrade.dispose()
        with database.begin() as db:
            db.execute(text(f"DROP SCHEMA {schema} CASCADE"))


@pytest.mark.parametrize("dish,allergen", [("D0010", "peanut"), ("D0601", "dairy")])
def test_delivery_window_and_new_allergy(client, seeded, dish, allergen):
    import asyncio
    from uuid import uuid4

    from mcp.types import CallToolResult
    from test_checkout import add, place, preview, tool

    from app.genie.dialogue import Vault
    from app.genie.history import favourites, order_ids
    from app.genie.intent import Intent
    from app.genie.mcp_client import parse
    from app.genie.provider import Attempts
    from app.genie.state import State, Turn
    from app.genie.turn import run

    headers = buyer(seeded)
    with Session(seeded) as db:
        actor = authenticate(db, headers["Authorization"].split()[1])
    with seeded.begin() as db:
        db.execute(
            text("UPDATE profiles SET memory_enabled=true WHERE user_id=:u"),
            {"u": actor.user_id},
        )
    for _ in range(2):
        add(client, headers, dish)
        receipt = place(client, headers, preview(client, headers)["confirmation_id"])
    assert not favourites(seeded, actor, "Bengaluru")
    assert str(order_ids(seeded, actor)[0]) == receipt["order_id"]

    def age(days):
        with seeded.begin() as db:
            db.execute(text("ALTER TABLE orders DISABLE TRIGGER protect_order"))
            db.execute(
                text(
                    "UPDATE orders SET placed_at=now()-interval '100 seconds'-make_interval(days=>:days) WHERE user_id=:u"
                ),
                {"days": days, "u": actor.user_id},
            )
            db.execute(text("ALTER TABLE orders ENABLE TRIGGER protect_order"))

    age(90)
    assert not favourites(seeded, actor, "Bengaluru")
    age(89)
    assert favourites(seeded, actor, "Bengaluru")[0]["orders"] == 2
    with seeded.begin() as db:
        db.execute(
            text(
                "UPDATE profiles SET allergens=ARRAY[:allergen],revision=revision+1 WHERE user_id=:u"
            ),
            {"u": actor.user_id, "allergen": allergen},
        )
    calls = []

    async def call(name, **args):
        calls.append(name)
        return parse(
            name, CallToolResult.model_validate(tool(client, headers, name, **args))
        )

    async def fake(body):
        return {
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {"content": Intent(goal="reorder").model_dump_json()},
                }
            ]
        }

    turn = Turn(
        thread=uuid4(), turn_id=uuid4(), expected_revision=0, text="reorder my usual"
    )
    reply = asyncio.run(
        run(
            seeded,
            actor,
            turn,
            State(1),
            call,
            Attempts(fake),
            Vault(),
            lambda *a: None,
        )
    )
    assert "unavailable" in reply and calls == ["get_menu"]
    assert (
        tool(client, headers, "track_order", order_id=receipt["order_id"])[
            "structuredContent"
        ]["lines"][0]["dish_id"]
        == dish
    )
    assert not tool(client, headers, "view_cart")["structuredContent"]["lines"]


def test_history_refresh_during_checkout(client, seeded):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from app.genie.history import favourites, order_ids

    h = buyer(seeded)
    with Session(seeded) as db:
        actor = authenticate(db, h["Authorization"].split()[1])
    with seeded.begin() as db:
        db.execute(
            text("UPDATE profiles SET memory_enabled=true WHERE user_id=:u"),
            {"u": actor.user_id},
        )
    start = Event()

    def checkout():
        assert start.wait(5)
        return purchase(client, h)

    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(checkout)
        assert not order_ids(seeded, actor)
        start.set()
        observed = order_ids(seeded, actor)
        receipt = pending.result(timeout=10)
        latest = order_ids(seeded, actor)
        assert observed in ([], latest) and str(latest[0]) == receipt["order_id"]
        assert not favourites(seeded, actor, "Bengaluru")
