from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from threading import Event
from time import monotonic, sleep
from uuid import uuid4

import pytest
from sqlalchemy import text
from test_checkout import add, application, buyer, place, preview, scalar, tool
from test_concurrency import race

from app.commerce.orders import _ORDER_QUERY


def purchase(client, h, mixed=False):
    add(client, h, quantity=2)
    if mixed:
        add(client, h, "D2101")
    return place(client, h, preview(client, h)["confirmation_id"])


def set_time(monkeypatch, receipt, seconds):
    instant = datetime.fromisoformat(receipt["placed_at"]) + timedelta(seconds=seconds)
    monkeypatch.setattr("app.commerce.orders.now", lambda db: instant)
    # Freeze the statement clock at the same instant as the post-lock clock.
    query = _ORDER_QUERY.replace(
        "statement_timestamp()", f"TIMESTAMPTZ '{instant.isoformat()}'"
    )
    monkeypatch.setattr("app.commerce.orders._ORDER_QUERY", query)


def test_stages_and_restart(client, seeded, monkeypatch):
    h = buyer(seeded)
    receipt = purchase(client, h)
    path = "/api/orders/" + receipt["order_id"]
    for second, status in [
        (0, "PLACED"),
        (19.999, "PLACED"),
        (20, "ACCEPTED"),
        (39.999, "ACCEPTED"),
        (40, "PREPARING"),
        (69.999, "PREPARING"),
        (70, "OUT_FOR_DELIVERY"),
        (99.999, "OUT_FOR_DELIVERY"),
        (100, "DELIVERED"),
    ]:
        set_time(monkeypatch, receipt, second)
        assert client.get(path, headers=h).json() == receipt | {
            "status": status,
            "can_cancel": second < 40,
        }
    with application() as fresh:
        assert fresh.get(path, headers=h).json()["status"] == "DELIVERED"


def test_owner_only(client, seeded):
    h, other = buyer(seeded), buyer(seeded)
    path = "/api/orders/" + purchase(client, h)["order_id"]
    missing = "/api/orders/" + str(uuid4())
    for method, suffix in [(client.get, ""), (client.post, "/cancel")]:
        assert method(path + suffix).status_code == 401
        denied = method(path + suffix, headers=other)
        assert denied.status_code == 404
        assert denied.json() == method(missing + suffix, headers=other).json()
    assert client.get(path, headers=h).json()["can_cancel"]


def test_repeat_cancel_mixed_stock(client, seeded, stock, monkeypatch):
    stock(D2114=5)
    h = buyer(seeded)
    receipt = purchase(client, h, True)
    path = "/api/orders/" + receipt["order_id"]
    assert scalar(seeded, "SELECT remaining FROM inventory") == 3
    scalar(seeded, "INSERT INTO inventory VALUES ('D2101',7) RETURNING remaining")
    set_time(monkeypatch, receipt, 39)
    args = {"request_id": "cancel-1"}
    first = client.post(path + "/cancel", headers=h, json=args).json()
    assert first == receipt | {"status": "CANCELLED", "can_cancel": False}
    set_time(monkeypatch, receipt, 120)
    with application() as fresh:
        assert fresh.get(path, headers=h).json() == first
        assert fresh.post(path + "/cancel", headers=h, json=args).json() == first | {
            "replayed": True
        }
        assert fresh.post(path + "/cancel", headers=h).json() == first
        assert (
            fresh.post(
                "/api/orders/" + str(uuid4()) + "/cancel", headers=h, json=args
            ).json()["code"]
            == "REQUEST_CONFLICT"
        )
    assert scalar(
        seeded, "SELECT array_agg(remaining ORDER BY dish_id) FROM inventory"
    ) == [7, 5]


def test_tracking_during_cancellation(client, seeded, monkeypatch):
    from app.commerce import orders

    h = buyer(seeded)
    receipt = purchase(client, h)
    oid = receipt["order_id"]
    path = f"/api/orders/{oid}"
    set_time(monkeypatch, receipt, 39.9)
    read, resume = Event(), Event()
    owned = orders._owned

    def pause_after_read(*args, **kwargs):
        row = owned(*args, **kwargs)
        if not kwargs.get("lock") and not read.is_set():
            read.set()
            assert resume.wait(5)
        return row

    monkeypatch.setattr(orders, "_owned", pause_after_read)
    with ThreadPoolExecutor(max_workers=1) as pool:
        tracking = pool.submit(client.get, path, headers=h)
        try:
            assert read.wait(5)
            cancelled = tool(client, h, "cancel_order", order_id=oid)[
                "structuredContent"
            ]
            assert cancelled["status"] == "CANCELLED"
            set_time(monkeypatch, receipt, 40)
        finally:
            resume.set()
        assert tracking.result(timeout=5).json()["status"] == "ACCEPTED"
    assert client.get(path, headers=h).json()["status"] == "CANCELLED"


def test_cancel_race(client, seeded, stock):
    stock(D2114=5)
    h = buyer(seeded)
    oid = purchase(client, h)["order_id"]
    a, b = race(
        lambda: client.post(f"/api/orders/{oid}/cancel", headers=h).json(),
        lambda: tool(client, h, "cancel_order", order_id=oid)["structuredContent"],
    )
    assert a == b and a["status"] == "CANCELLED"
    assert scalar(seeded, "SELECT remaining FROM inventory") == 5


@pytest.mark.parametrize("resource", ["order", "inventory"])
def test_cancel_after_wait(client, seeded, stock, monkeypatch, resource):
    stock(D2114=5)
    h = buyer(seeded)
    receipt = purchase(client, h)
    oid = receipt["order_id"]
    path = f"/api/orders/{oid}/cancel"
    set_time(monkeypatch, receipt, 39)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with seeded.begin() as lock:
            if resource == "order":
                lock.execute(
                    text("SELECT id FROM orders WHERE id=:id FOR UPDATE"), {"id": oid}
                )
            else:
                lock.execute(
                    text(
                        "SELECT dish_id FROM inventory WHERE dish_id='D2114' FOR UPDATE"
                    )
                )
            job = pool.submit(client.post, path, headers=h)
            deadline = monotonic() + 0.8
            while not lock.scalar(
                text("""SELECT EXISTS(SELECT FROM pg_stat_activity
                WHERE datname=current_database() AND pg_backend_pid()=ANY(pg_blocking_pids(pid)))""")
            ):
                assert monotonic() < deadline
                lock.execute(text("SELECT pg_stat_clear_snapshot()"))
                sleep(0.005)
            set_time(monkeypatch, receipt, 40)
        assert job.result(timeout=5).json()["code"] == "TOO_LATE_TO_CANCEL"
    assert client.post(path, headers=h).status_code == 409
    assert scalar(seeded, "SELECT remaining FROM inventory") == 3


def test_restore_failure_rolls_back(client, seeded, stock):
    stock(D2114=5, D2101=3)
    h = buyer(seeded)
    oid = purchase(client, h, True)["order_id"]
    stock(D2114=3)
    result = tool(client, h, "cancel_order", order_id=oid)
    assert result["isError"] and result["content"][0]["text"] == "INVENTORY_UNAVAILABLE"
    assert scalar(seeded, "SELECT remaining FROM inventory") == 3
    assert client.get("/api/orders/" + oid, headers=h).json()["can_cancel"]


def test_cancel_rejects_overrides(client, seeded):
    h = buyer(seeded)
    oid = purchase(client, h)["order_id"]
    path = f"/api/orders/{oid}"
    for key in ("owner_id", "order_id", "now", "price", "force"):
        assert (
            client.post(path + "/cancel", headers=h, json={key: "override"}).status_code
            == 422
        )
        assert (
            client.post(
                path + "/cancel", headers=h, params={key: "override"}
            ).status_code
            == 422
        )
    assert client.get(path, headers=h).json()["can_cancel"]
