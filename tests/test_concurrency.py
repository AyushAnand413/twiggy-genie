from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from sqlalchemy import text
from test_checkout import add, buyer, place, preview, scalar, tool


def race(left, right):
    barrier = Barrier(2)

    def run(task):
        barrier.wait(timeout=5)
        return task()

    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(run, task) for task in (left, right)]
        return [job.result(timeout=10) for job in jobs]


@pytest.fixture
def stock(seeded):
    def reset(**items):
        with seeded.begin() as db:
            db.execute(text("DELETE FROM inventory"))
            if items:
                db.execute(
                    text("INSERT INTO inventory VALUES (:dish,:remaining)"),
                    [{"dish": d, "remaining": n} for d, n in items.items()],
                )

    yield reset
    reset()


def test_last_serving(client, seeded, stock):
    from sqlalchemy import event

    connections = set()
    barrier = Barrier(2)

    @event.listens_for(client.app.state.engine, "before_cursor_execute")
    def synchronize(conn, cursor, statement, params, context, many):
        if "SELECT dish_id FROM inventory" in statement:
            connections.add(conn.connection.driver_connection.get_backend_pid())
            barrier.wait(timeout=5)

    for _ in range(20):
        connections.clear()
        stock(D2114=1)
        users = [buyer(seeded) for _ in range(2)]
        for h in users:
            add(client, h)
        tokens = [preview(client, h)["confirmation_id"] for h in users]
        count = scalar(seeded, "SELECT count(*) FROM orders")
        results = race(
            *(
                lambda i=i, users=users, tokens=tokens: place(
                    client, users[i], tokens[i]
                )
                for i in range(2)
            )
        )
        assert len(connections) == 2
        assert sorted(r.get("status", r.get("code")) for r in results) == [
            "OUT_OF_STOCK",
            "PLACED",
        ]
        assert scalar(seeded, "SELECT count(*) FROM orders") == count + 1
        assert scalar(seeded, "SELECT remaining FROM inventory") == 0
        loser = next(i for i, r in enumerate(results) if "code" in r)
        assert client.get("/api/cart", headers=users[loser]).json()["total"] == 272
        assert place(client, users[loser], tokens[loser])["code"] == "STALE_REVIEW"


@pytest.mark.parametrize("reverse", [True, False])
def test_partial_failure(client, seeded, stock, reverse):
    stock(D2101=1, D2114=1)
    h = buyer(seeded)
    dishes = ["D2101", "D2114"]
    for d in reversed(dishes) if reverse else dishes:
        add(client, h, d)
    token = preview(client, h)["confirmation_id"]
    count = scalar(seeded, "SELECT count(*) FROM orders")
    stock(D2101=1, D2114=0)
    assert place(client, h, token)["code"] == "OUT_OF_STOCK"
    assert scalar(seeded, "SELECT remaining FROM inventory WHERE dish_id='D2101'") == 1
    assert scalar(seeded, "SELECT count(*) FROM orders") == count
    stock(D2101=1, D2114=1)
    assert place(client, h, token)["code"] == "STALE_REVIEW"
    assert client.get("/api/cart", headers=h).json()["total"] == 544


@pytest.mark.parametrize("same_id", [True, False])
def test_rest_mcp_race(client, seeded, stock, same_id):
    stock(D2114=2)
    h = buyer(seeded)
    add(client, h)
    token = preview(client, h)["confirmation_id"]
    count = scalar(seeded, "SELECT count(*) FROM orders")

    def mcp():
        result = tool(
            client,
            h,
            "place_order",
            confirmation_id=token,
            request_id="rest" if same_id else "other",
        )
        return result.get("structuredContent") or {"code": result["content"][0]["text"]}

    results = race(lambda: place(client, h, token, request_id="rest"), mcp)
    if same_id:
        assert results[0]["order_id"] == results[1]["order_id"]
        assert sum(r["replayed"] for r in results) == 1
    else:
        assert sorted(r.get("code", r.get("status")) for r in results) == [
            "ALREADY_USED",
            "PLACED",
        ]
    assert scalar(seeded, "SELECT count(*) FROM orders") == count + 1
    assert scalar(seeded, "SELECT remaining FROM inventory") == 1


def test_cart_race(client, seeded):
    h = buyer(seeded)
    add(client, h)
    results = race(
        *(
            lambda i=i: add(client, h, operation="set", expected_version=1, quantity=i)
            for i in (2, 3)
        )
    )
    assert sum(r.get("code") == "CART_CHANGED" for r in results) == 1
    assert client.get("/api/cart", headers=h).json()["version"] == 2


def test_stage_one_no_stock(client, seeded, stock):
    stock(D0101=15)
    h = buyer(seeded, "Pune")
    add(client, h, "D0101", quantity=15)
    token = preview(client, h)["confirmation_id"]

    def confirm():
        return place(client, h, token, request_id="stage1")

    a, b = race(confirm, confirm)
    assert a["confirmation_id"] == b["confirmation_id"]
    assert a["expires_at"] == b["expires_at"]
    assert scalar(seeded, "SELECT remaining FROM inventory") == 15
    assert place(client, h, a["confirmation_id"])["status"] == "PLACED"
    assert scalar(seeded, "SELECT remaining FROM inventory") == 0


def test_concurrent_keys_and_previews(client, seeded):
    h = buyer(seeded)

    def mutate():
        return add(client, h, request_id="same")

    a, b = race(mutate, mutate)
    assert a["total"] == b["total"] == 272 and a["replayed"] != b["replayed"]

    def review():
        return preview(client, h)

    tokens = [r["confirmation_id"] for r in race(review, review)]
    from app.core.security import digest

    assert (
        scalar(
            seeded,
            "SELECT count(*) FROM reviews WHERE digest=ANY(:ids) AND state='active'",
            ids=list(map(digest, tokens)),
        )
        == 1
    )
    results = [place(client, h, t) for t in tokens]
    assert sorted(r.get("status", r.get("code")) for r in results) == [
        "PLACED",
        "STALE_REVIEW",
    ]


def test_profile_edit_blocks_inflight_approval(client, seeded):
    from threading import Event

    from sqlalchemy import event
    from test_hardening import signup

    h = signup(client)
    add(client, h)
    token = preview(client, h)["confirmation_id"]
    updating, placing = Event(), Event()
    engine = client.app.state.engine

    def pause(conn, cursor, statement, params, context, many):
        if "UPDATE profiles SET" in statement:
            updating.set()
            assert placing.wait(3)
        elif updating.is_set() and "SELECT id FROM users" in statement:
            placing.set()

    event.listen(engine, "before_cursor_execute", pause)
    count = scalar(seeded, "SELECT count(*) FROM orders")
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            change = pool.submit(
                client.patch,
                "/api/profile",
                headers=h,
                json={"revision": 1, "budget": 200},
            )
            assert updating.wait(3)
            result = place(client, h, token)
            assert change.result(timeout=5).status_code == 200
        assert result["code"] == "STALE_REVIEW"
        assert scalar(seeded, "SELECT count(*) FROM orders") == count
    finally:
        event.remove(engine, "before_cursor_execute", pause)


@pytest.mark.parametrize("locked_table", ["inventory", "orders"])
def test_expiry_during_write_lock(client, seeded, stock, locked_table):
    from time import sleep

    from app.core.security import digest

    stock(D2114=1)
    h = buyer(seeded)
    cart = add(client, h)
    token = preview(client, h)["confirmation_id"]
    count = scalar(seeded, "SELECT count(*) FROM orders")
    with ThreadPoolExecutor(max_workers=1) as pool:
        with seeded.begin() as lock:
            if locked_table == "orders":
                lock.execute(text("LOCK TABLE orders IN SHARE MODE"))
            else:
                lock.execute(
                    text("SELECT * FROM inventory WHERE dish_id='D2114' FOR UPDATE")
                )
            deadline = scalar(
                seeded,
                """UPDATE reviews SET expires_at=clock_timestamp()+interval '500 milliseconds'
                WHERE digest=:d RETURNING expires_at""",
                d=digest(token),
            )
            job = pool.submit(place, client, h, token)
            # Prove checkout actually queued behind this connection before expiry.
            while not lock.scalar(
                text("""SELECT EXISTS(SELECT FROM pg_stat_activity
                    WHERE datname=current_database() AND pg_backend_pid()=ANY(pg_blocking_pids(pid)))""")
            ):
                assert lock.scalar(text("SELECT clock_timestamp()")) < deadline
                lock.execute(text("SELECT pg_stat_clear_snapshot()"))
                sleep(0.005)
            assert lock.scalar(text("SELECT clock_timestamp()")) < deadline
            lock.execute(
                text("SELECT pg_sleep_until(:deadline)"), {"deadline": deadline}
            )
        assert job.result(timeout=5)["code"] == "EXPIRED"
    assert scalar(seeded, "SELECT remaining FROM inventory") == 1
    assert scalar(seeded, "SELECT count(*) FROM orders") == count
    assert client.get("/api/cart", headers=h).json() == cart
    assert place(client, h, token)["code"] == "STALE_REVIEW"
