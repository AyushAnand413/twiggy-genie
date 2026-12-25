"""Regression cases from the Phase 1 and 2 audit."""

import json
import logging
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session
from wire import rpc

PROFILE = {"city": "Bengaluru", "diet": "veg", "allergens": ["peanut"], "budget": 500}
SAMPLE = {"min_spice": 4, "max_price": 299, "max_eta_minutes": 30}


def token(client):
    return {
        "Authorization": "Bearer "
        + client.post("/api/eval/token", json=PROFILE).json()["token"]
    }


def signup(client):
    body = {
        "login": uuid4().hex,
        "password": "sample-passphrase",
        "profile": PROFILE
        | {"address": "Test", "lat": 12.97, "lng": 77.59, "allergens": []},
    }
    return {"X-CSRF-Token": client.post("/api/signup", json=body).json()["csrf_token"]}


def tool(client, auth, args):
    return rpc(
        client, auth, "tools/call", {"name": "search_restaurants", "arguments": args}
    )["result"]


def both(client, auth, args):
    response = client.get("/api/restaurants", headers=auth, params=args)
    assert response.status_code == 200
    data = response.json()
    result = tool(client, auth, args)
    assert (
        data == result["structuredContent"] == json.loads(result["content"][1]["text"])
    )
    return data


def test_profile_revision_prevents_stale_removal(client):
    headers = signup(client)

    def save(**changes):
        return client.patch("/api/profile", headers=headers, json=changes)

    def eligible():
        return next(
            d
            for d in client.get("/api/restaurants/R085/menu").json()["dishes"]
            if d["id"] == "D2103"
        )["eligible"]

    first = client.get("/api/profile").json()
    assert eligible()
    assert save(allergens=["peanut"]).status_code == 422
    assert save(revision=True, budget=100).status_code == 422
    updated = save(revision=first["revision"], allergens=["peanut"]).json()
    for edit in [
        {"allergens": ["dairy"]},
        {"budget": 1},
        {"address": "New", "lat": 13, "lng": 77},
    ]:
        assert save(revision=first["revision"], **edit).status_code == 409
    assert not eligible()
    assert client.get("/api/profile").json() == first | {
        "revision": updated["revision"],
        "allergens": ["peanut"],
    }
    assert save(revision=updated["revision"], allergens=[]).status_code == 200
    assert eligible()


def test_explicit_variant_never_switches_family(client):
    auth = token(client)
    for args in [{}, SAMPLE]:
        data = both(client, auth, args | {"query": "Masala Dosa (Regular)"})
        if args:
            assert data["status"] == "NO_MATCH" and not data["matches"]
        else:
            assert {"D2113", "D2122"} <= {c["dish_id"] for c in data["matches"]}
        assert all(c["dish_name"] == "Masala Dosa (Regular)" for c in data["choices"])
        assert all(
            a["dish"]["dish_name"] == "Masala Dosa (Regular)"
            for a in data["alternatives"]
        )
    assert not both(
        client,
        auth,
        {"restaurant_name": "Chaat Hub 1", "query": "Masala Dosa (Regular)", **SAMPLE},
    )["matches"]


def test_alternative_name_tier(client):
    data = both(client, token(client), {"query": "Masala Dosa", "min_rating": 5})
    assert data["alternatives"][0]["dish"]["dish_id"] == "D0018"


def test_quantity_limit(client):
    auth = token(client)
    assert both(client, auth, {"quantity": 99})["status"] == "NO_MATCH"
    assert (
        client.get(
            "/api/restaurants", headers=auth, params={"quantity": 100}
        ).status_code
        == 422
    )
    assert tool(client, auth, {"quantity": 100})["isError"]


def test_mcp_redaction(client, caplog, monkeypatch):
    from app.transport.mcp import tools

    auth = token(client)
    marker = "private-test-marker"
    caplog.set_level(logging.WARNING)
    response = client.post(
        "/mcp",
        headers=auth | {"Accept": "application/json, text/event-stream"},
        json={"jsonrpc": "2.0", "id": 1, "method": [marker]},
    )
    assert response.status_code == 400 and marker not in response.text
    bad = rpc(
        client, auth, "tools/call", {"name": "search_restaurants", "arguments": marker}
    )
    assert bad["error"]["code"] == -32602
    assert marker not in str(bad) + caplog.text

    def explode(*args):
        raise RuntimeError(marker)

    monkeypatch.setattr(tools, "search", explode)
    result = tool(client, auth, {})
    assert result["isError"] and marker not in str(result) + caplog.text
    assert result["content"][0]["text"] == "INTERNAL_ERROR"


def test_safe_request_metrics(client, caplog):
    caplog.set_level(logging.INFO, logger="app.main")
    auth = token(client)
    for args in [{"query": "private-sample"}, {"quantity": "private-sample"}]:
        client.get("/api/restaurants", headers=auth, params=args)
    logs = [r.getMessage() for r in caplog.records if r.name == "app.main"]
    assert any("/api/restaurants" in line and "200" in line for line in logs)
    assert any("/api/restaurants" in line and "422" in line for line in logs)
    assert "private-sample" not in str(logs)


def test_search_prefilter_and_trips(client, monkeypatch):
    from sqlalchemy import event

    from app.catalog import eta

    seen = []
    rows = []
    original = eta.distance_km

    def count(origin, destination):
        seen.append(origin)
        return original(origin, destination)

    monkeypatch.setattr(eta, "distance_km", count)

    @event.listens_for(client.app.state.engine, "after_cursor_execute")
    def record(conn, cursor, statement, *args):
        if "JOIN dishes" in statement:
            rows.append(cursor.rowcount)

    auth = token(client)

    def read(args):
        rows.clear()
        seen.clear()
        return client.get("/api/restaurants", headers=auth, params=args).json()

    result = read(SAMPLE)
    assert [m["dish_id"] for m in result["matches"]] == [
        "D2114",
        "D2421",
        "D0618",
        "D1815",
    ]
    assert 0 < sum(rows) < 100
    assert 0 < len(seen) == len(set(seen)) <= 18
    assert result["choices"][0]["eta_minutes"] == 20
    assert "544" in read(SAMPLE | {"quantity": 2})["explanation"]
    assert len(seen) == len(set(seen))
    assert read({"query": "No such dish"})["reasons"] == ["NAME_NOT_FOUND"]
    assert rows and sum(rows) == 0
    assert read({})["status"] == "MATCHED"
    assert len(seen) == len(set(seen)) == 18
    assert (
        read({"restaurant_name": "Sweet Corner 85", "query": "dosa"})["total_matches"]
        == 8
    )
    assert len(seen) == 1


def test_paged_search_parity_and_binding(client, seeded):
    auth = token(client)
    first = both(client, auth, {})
    assert first["total_matches"] == 291 and len(first["matches"]) == 20
    assert first["next_cursor"]
    ids = []
    page = first
    while True:
        ids.extend(m["dish_id"] for m in page["matches"])
        if not page["next_cursor"]:
            break
        page = both(client, auth, {"cursor": page["next_cursor"]})
    assert len(ids) == len(set(ids)) == 291
    args = {"page_size": 3, **SAMPLE}
    top = both(client, auth, args)
    assert top["total_matches"] == 4
    more = both(client, auth, args | {"cursor": top["next_cursor"]})
    assert more["matches"] == [{"dish_id": "D1815", "restaurant_id": "R073"}]
    assert not more["next_cursor"]
    for user, params in [
        (token(client), {}),
        (auth, {"max_price": 50}),
        (auth, {"page_size": 2}),
    ]:
        bad = {"cursor": first["next_cursor"]} | params
        assert (
            client.get("/api/restaurants", headers=user, params=bad).status_code == 409
        )
        assert tool(client, user, bad)["content"][0]["text"] == "STALE_CURSOR"
    for size in [0, 51]:
        assert tool(client, auth, {"page_size": size})["isError"]
    headers = signup(client)
    before = client.get("/api/restaurants").json()
    assert (
        client.patch(
            "/api/profile", json={"revision": 1, "budget": 450}, headers=headers
        ).status_code
        == 200
    )
    assert (
        client.get(
            "/api/restaurants", params={"cursor": before["next_cursor"]}
        ).status_code
        == 409
    )


def test_branch_pages_and_stale_catalogue(seeded):
    from app.accounts.schemas import EvalProfile
    from app.accounts.service import create_owner
    from app.catalog.paging import StaleCursor
    from app.catalog.search import search
    from app.core.security import Principal
    from app.transport.contracts import SearchQuery

    with Session(seeded) as db:
        actor = Principal(create_owner(db, EvalProfile(**PROFILE)), uuid4(), "eval")
        changes = db.begin_nested()
        q = SearchQuery(restaurant_name="Same Cafe", page_size=2)
        db.execute(
            text(
                "UPDATE restaurants SET name='Same Cafe',lat=13,lng=77,rating=4 WHERE city='Bengaluru'"
            )
        )
        page = search(db, actor, q)
        assert page.total_restaurants == 20 and len(page.restaurants) == 2
        assert page.reason == "MULTIPLE_RESTAURANTS" and "R013" not in page.explanation
        second = q.model_copy(update={"cursor": page.next_cursor})
        assert [r.restaurant_id for r in search(db, actor, second).restaurants] == [
            "R013",
            "R019",
        ]
        db.execute(text("UPDATE restaurants SET is_open=false WHERE id='R001'"))
        with pytest.raises(StaleCursor):
            search(db, actor, second)
        single = search(
            db, actor, SearchQuery(restaurant_name="Same Cafe", page_size=1)
        )
        assert single.reason == "MULTIPLE_RESTAURANTS"
        changes.rollback()
        sample = search(db, actor, SearchQuery(**SAMPLE, page_size=1))
        assert sample.next_cursor and sample.matches[0].dish_id == "D2114"
        db.execute(text("UPDATE dishes SET price=price+1 WHERE id='D2114'"))
        with pytest.raises(StaleCursor):
            search(
                db, actor, SearchQuery(**SAMPLE, page_size=1, cursor=sample.next_cursor)
            )


def test_output_schema_failure_is_safe(client, monkeypatch):
    from app.transport.contracts import SearchResult
    from app.transport.mcp import tools

    broken = SearchResult.model_construct(
        status="private-output", matches=[], choices=[]
    )
    monkeypatch.setattr(tools, "search", lambda *args: broken)
    result = tool(client, token(client), {})
    assert result["isError"] and "private-output" not in str(result)
    assert result["content"][0]["text"] == "INTERNAL_ERROR"


def test_validation_does_not_block_another_read(client, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from app.transport.mcp import tools

    auth = token(client)
    entered, release = Event(), Event()
    original = tools.search_content

    def pause(result):
        if result.total_matches > 100:
            entered.set()
            assert release.wait(6)
        return original(result)

    monkeypatch.setattr(tools, "search_content", pause)
    with ThreadPoolExecutor(max_workers=2) as pool:
        broad = pool.submit(tool, client, auth, {})
        try:
            assert entered.wait(3)
            other = pool.submit(tool, client, auth, SAMPLE)
            assert other.result(timeout=3)["structuredContent"]["total_matches"] == 4
        finally:
            release.set()
        assert not broad.result(timeout=3)["isError"]


def test_ready_requires_current_seeded_schema(client, seeded):
    from app.core.database import session

    with Session(seeded) as db:
        client.app.dependency_overrides[session] = lambda: db
        try:
            for sql in [
                "DELETE FROM cart_lines; DELETE FROM inventory; DELETE FROM dishes",
                "UPDATE alembic_version SET version_num='old'",
                "DROP TABLE dishes CASCADE",
            ]:
                db.execute(text(sql))
                assert client.get("/ready").status_code == 503
                assert client.get("/health").status_code == 200
                db.rollback()
            assert client.get("/ready").status_code == 200
        finally:
            client.app.dependency_overrides.clear()


def test_database_timeouts_and_recovery(client, seeded):
    from time import monotonic

    headers = signup(client)
    with client.app.state.engine.connect() as conn:
        timeouts = dict(
            conn.execute(
                text(
                    "SELECT name,setting::int FROM pg_settings WHERE name IN ('lock_timeout','statement_timeout')"
                )
            ).all()
        )
        assert 0 < timeouts["lock_timeout"] < timeouts["statement_timeout"] <= 10000
    with seeded.begin() as conn:
        conn.execute(text("LOCK TABLE users IN EXCLUSIVE MODE"))
        start = monotonic()
        response = client.patch(
            "/api/profile", headers=headers, json={"revision": 1, "budget": 250}
        )
        assert response.status_code == 503 and monotonic() - start < 5
        assert "UPDATE" not in response.text
    assert client.get("/api/profile").json()["budget"] == 500
    assert (
        client.patch(
            "/api/profile", headers=headers, json={"revision": 1, "budget": 250}
        ).status_code
        == 200
    )
    assert client.app.state.engine.pool.checkedout() == 0


def test_database_pool_exhaustion(client, monkeypatch):
    from sqlalchemy.exc import TimeoutError

    auth = token(client)

    def fail(*args, **kwargs):
        raise TimeoutError("private-pool-marker")

    with monkeypatch.context() as patch:
        patch.setattr(client.app.state.engine.pool, "connect", fail)
        for method, path in [("GET", "/api/restaurants"), ("POST", "/mcp")]:
            response = client.request(method, path, headers=auth)
            assert response.status_code == 503
            assert "private-pool-marker" not in response.text
    assert both(client, auth, SAMPLE)["status"] == "MATCHED"


def test_database_offline_before_stream(monkeypatch):
    from fastapi.testclient import TestClient

    from app.main import create_app

    monkeypatch.setenv("DATABASE_URL", "postgresql://test:hidden@127.0.0.1:1/missing")
    with TestClient(create_app()) as offline:
        for method, path in [("GET", "/api/restaurants"), ("POST", "/mcp")]:
            response = offline.request(
                method, path, headers={"Authorization": "Bearer example"}
            )
            assert response.status_code == 503 and "hidden" not in response.text


def test_password_admission_and_connection_release(client, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier, Event

    from app.accounts import service

    entered, release = Barrier(3), Event()

    def pause(*args):
        entered.wait(timeout=5)
        assert release.wait(5)
        raise service.VerifyMismatchError()

    monkeypatch.setattr(type(service.passwords), "verify", pause)
    data = {"login": "unknown-customer", "password": "example-password"}
    with ThreadPoolExecutor(max_workers=2) as pool:
        tasks = [pool.submit(client.post, "/api/login", json=data) for _ in range(2)]
        try:
            entered.wait(timeout=5)
            assert client.app.state.engine.pool.checkedout() == 0
            assert client.get("/ready").status_code == 200
            assert client.post("/api/login", json=data).status_code == 503
            assert (
                client.post(
                    "/api/signup",
                    json=data
                    | {"profile": PROFILE | {"address": "Test", "lat": 13, "lng": 77}},
                ).status_code
                == 503
            )
        finally:
            release.set()
        assert [t.result().status_code for t in tasks] == [401, 401]
    signup(client)


@pytest.mark.parametrize(
    "key,status", [("host", 421), ("content-type", 400), ("mcp-protocol-version", 400)]
)
def test_invalid_transport_headers_are_private(client, caplog, key, status):
    marker = "private-header-marker"
    response = client.post(
        "/mcp",
        headers=token(client)
        | {"Accept": "application/json, text/event-stream", key: marker},
        json={"jsonrpc": "2.0", "method": "tools/list", "id": 7},
    )
    assert response.status_code == status
    assert marker not in response.text + caplog.text


def test_search_sql_preserves_policy_across_catalogue(seeded, monkeypatch):
    from app.accounts.schemas import EvalProfile
    from app.accounts.service import create_owner
    from app.catalog import search as discovery
    from app.core.security import Principal
    from app.transport.contracts import SearchQuery

    # Independent reference retrieval. All eligibility and ranking still run
    # through the same commerce policy with and without the SQL optimization.
    def unfiltered(db, city, branch, *args, diagnostic):
        if diagnostic:
            return []
        return db.execute(
            text("""
            SELECT d.*,r.name AS restaurant_name,r.rating AS restaurant_rating,
                r.cuisine,r.lat,r.lng,r.is_open
            FROM restaurants r JOIN dishes d ON d.restaurant_id=r.id
            WHERE r.city=:city AND (CAST(:branch AS text) IS NULL OR r.id=:branch)
        """),
            {"city": city, "branch": branch},
        ).mappings()

    with Session(seeded) as db:
        cities = db.scalars(
            text("SELECT DISTINCT city FROM restaurants ORDER BY city")
        ).all()
        assert len(cities) == 6
        for city in cities:
            for diet in ("veg", "nonveg", "eggetarian", "jain"):
                profile = EvalProfile(
                    city=city, diet=diet, allergens=["peanut"], budget=500
                )
                actor = Principal(create_owner(db, profile), uuid4(), "eval")
                for args in (
                    {},
                    SAMPLE,
                    SAMPLE | {"quantity": 2},
                    {"query": "kadhai paneer", "min_rating": 5},
                ):
                    query = SearchQuery(**args)
                    actual = discovery.search(db, actor, query)
                    with monkeypatch.context() as patch:
                        patch.setattr(discovery, "_candidates", unfiltered)
                        assert actual == discovery.search(db, actor, query), (
                            city,
                            diet,
                            args,
                        )
        db.execute(
            text(
                "UPDATE dishes SET name='Chili',allergens='{}',veg_type='veg',jain_friendly=true,price=100 WHERE id='D0001'"
            )
        )
        actor = Principal(create_owner(db, EvalProfile(**PROFILE)), uuid4(), "eval")
        assert "D0001" in [
            m.dish_id
            for m in discovery.search(db, actor, SearchQuery(query="Chili")).matches
        ]
