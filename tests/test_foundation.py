import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text


def test_health_survives_database_outage(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://test:hidden@127.0.0.1:1/missing")
    from app.main import create_app

    with TestClient(create_app()) as client:
        assert client.get("/health").json() == {"status": "ok"}
        response = client.get("/ready")
        assert response.status_code == 503
        assert response.json() == {"status": "unavailable"}


def test_catalogue_requires_complete_records(tmp_path):
    from app.catalog.seed import read_catalog

    restaurants = json.loads(Path("data/restaurants.json").read_text(encoding="utf8"))
    dishes = json.loads(Path("data/dishes.json").read_text(encoding="utf8"))
    (tmp_path / "restaurants.json").write_text(json.dumps(restaurants))
    for change in (
        {"restaurant_id": "R999"},
        {"id": dishes[1]["id"]},
        {"spice_level": 6},
        {"allergens": None},
        {"price": True},
    ):
        records = [dishes[0] | change, *dishes[1:]]
        (tmp_path / "dishes.json").write_text(json.dumps(records))
        with pytest.raises(ValueError):
            read_catalog(tmp_path)


def test_repeated_seed_preserves_source_ids(seeded):
    from app.catalog.seed import seed_catalog

    report = seed_catalog(Path("data"))
    assert (report.restaurants, report.dishes) == (120, 3000)
    with seeded.connect() as conn:
        assert (
            conn.scalar(text("SELECT count(*) FROM restaurants WHERE is_open")) == 111
        )
        assert (
            conn.scalar(text("SELECT count(*) FROM dishes WHERE spice_level=0")) == 430
        )
        assert (
            conn.execute(text("SELECT count(*) FROM dishes GROUP BY restaurant_id"))
            .scalars()
            .all()
            == [25] * 120
        )
        assert conn.execute(
            text("SELECT id FROM dishes WHERE restaurant_id='R001' ORDER BY id")
        ).scalars().all() == [f"D{i:04}" for i in range(1, 26)]


def test_ready_with_database(database):
    from app.main import create_app

    with TestClient(create_app()) as client:
        assert client.get("/ready").json() == {"status": "ready"}


ORIGIN = "https://localhost:8000"
PROFILE = {"diet": "veg", "city": "Bengaluru", "allergens": ["peanut"]}


@pytest.fixture
def client(seeded):
    from app.core.settings import Settings
    from app.main import create_app

    with TestClient(
        create_app(Settings(public_origin=ORIGIN)),
        base_url=ORIGIN,
        headers={"origin": ORIGIN},
    ) as api:
        yield api


def test_signup_profile_revocation_and_logout(client, seeded):
    credentials = {"login": "DosaLover", "password": "a-test-passphrase"}
    profile = PROFILE | {"address": "Test location", "lat": 12.9, "lng": 77.5}
    response = client.post("/api/signup", json=credentials | {"profile": profile})
    assert response.status_code == 201
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie and "secure" in cookie and "samesite=" in cookie
    assert (
        client.post("/api/signup", json=credentials | {"profile": profile}).status_code
        == 409
    )
    with seeded.connect() as conn:
        stored = conn.scalar(
            text("SELECT password_hash FROM users WHERE login='dosalover'")
        )
        assert stored.startswith("$argon2id$")
    initial = client.get("/api/profile").json()
    assert initial["address"] == profile["address"]
    assert client.patch("/api/profile", json={"diet": "jain"}).status_code == 403
    csrf = {"X-CSRF-Token": response.json()["csrf_token"]}
    update = client.patch("/api/profile", json={"diet": "jain"}, headers=csrf)
    assert update.json()["revision"] == initial["revision"] + 1
    assert update.json()["diet"] == "jain"
    assert (
        client.patch("/api/profile", json={"city": "Pune"}, headers=csrf).status_code
        == 422
    )
    issued = client.post("/api/me/tokens", headers=csrf).json()
    assert (
        client.delete("/api/me/tokens/" + issued["id"], headers=csrf).status_code == 204
    )
    assert client.post("/api/logout", headers=csrf).status_code == 204
    assert client.get("/api/profile").status_code == 401
    assert (
        client.post(
            "/api/login", json=credentials | {"password": "wrong-password"}
        ).status_code
        == 401
    )
    assert client.post("/api/login", json=credentials).status_code == 200
    assert client.get("/api/profile").json()["diet"] == "jain"
    with seeded.begin() as conn:
        conn.execute(
            text("UPDATE credentials SET expires_at=now() WHERE kind='session'")
        )
    assert client.get("/api/profile").status_code == 401


def test_eval_identity_isolation_and_budgets(client, seeded):
    from hashlib import sha256

    tokens = []
    for profile in [PROFILE, PROFILE, PROFILE | {"budget": 400}]:
        response = client.post("/api/eval/token", json=profile)
        assert response.status_code == 200
        assert set(response.json()) == {"token"}
        tokens.append(response.json()["token"])
    assert len(set(tokens)) == 3
    owners = set()
    with seeded.connect() as conn:
        for token, budget in zip(tokens, [1000, 1000, 400]):
            row = conn.execute(
                text("""
                SELECT p.user_id, p.budget, c.version, c.restaurant_id
                FROM credentials k JOIN profiles p USING(user_id) JOIN carts c USING(user_id)
                WHERE k.digest=:digest AND k.kind='eval'
            """),
                {"digest": sha256(token.encode()).hexdigest()},
            ).one()
            owners.add(row.user_id)
            assert (row.budget, row.version, row.restaurant_id) == (budget, 0, None)
    assert len(owners) == 3


@pytest.mark.parametrize("diet", ["veg", "jain", "eggetarian", "nonveg"])
def test_eval_diets(client, diet):
    assert (
        client.post("/api/eval/token", json=PROFILE | {"diet": diet}).status_code == 200
    )


@pytest.mark.parametrize(
    "bad",
    [
        {"city": "Atlantis"},
        {"diet": "fish"},
        {"budget": 0},
        {"budget": 1.2},
        {"budget": True},
        {"budget": "500"},
        {"allergens": ["unknown"]},
        {"owner": "me"},
        {"budget": None},
        {"skip_confirmation": True},
    ],
)
def test_invalid_profile(client, bad):
    assert client.post("/api/eval/token", json=PROFILE | bad).status_code == 422


def test_invalid_origin_and_redaction(client):
    assert (
        client.post(
            "/api/eval/token", json=PROFILE, headers={"origin": "https://bad.invalid"}
        ).status_code
        == 403
    )
    bad = client.post("/api/signup", json={"password": "private-value"})
    assert bad.status_code == 422
    assert "private-value" not in bad.text


@pytest.mark.parametrize("method", ["GET", "POST", "DELETE"])
def test_mcp_requires_bearer_on_every_request(client, method):
    response = client.request(method, "/mcp", follow_redirects=False)
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


def test_mcp_credential_boundaries(client, seeded):
    signup = client.post(
        "/api/signup",
        json={
            "login": "menu_owner",
            "password": "long-enough-here",
            "profile": PROFILE | {"address": "Test", "lat": 12.9, "lng": 77.6},
        },
    )
    csrf = {"X-CSRF-Token": signup.json()["csrf_token"]}
    cookie = client.cookies.get("__Host-twiggy")
    assert (
        client.post("/mcp", headers={"Authorization": f"Bearer {cookie}"}).status_code
        == 401
    )
    issued = client.post("/api/me/tokens", headers=csrf).json()
    bearer = {"Authorization": "Bearer " + issued["token"]}
    path = "/api/restaurants/R001/menu"
    assert client.get(path, headers=bearer).status_code == 200
    client.delete("/api/me/tokens/" + issued["id"], headers=csrf)
    assert client.post("/mcp", headers=bearer).status_code == 401
    assert client.get(path, headers=bearer).status_code == 401
    token = client.post("/api/eval/token", json=PROFILE).json()["token"]
    with seeded.begin() as conn:
        conn.execute(text("UPDATE credentials SET expires_at=now() WHERE kind='eval'"))
    assert (
        client.post("/mcp", headers={"Authorization": "Bearer " + token}).status_code
        == 401
    )


def test_live_streamable_http_mcp(seeded):
    import asyncio
    import socket

    import uvicorn

    from app.core.settings import Settings
    from app.main import create_app
    from scripts.probe import probe

    async def exercise():
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            url = f"http://127.0.0.1:{sock.getsockname()[1]}"
            app = create_app(Settings(public_origin=url))
            server = uvicorn.Server(uvicorn.Config(app, log_level="error", ws="none"))
            task = asyncio.create_task(server.serve(sockets=[sock]))
            try:
                async with asyncio.timeout(30):
                    while not server.started:
                        if task.done():
                            await task
                            pytest.fail("Server did not start")
                        await asyncio.sleep(0.02)
                    assert await probe(url) == 25
            finally:
                server.should_exit = True
                await task

    asyncio.run(exercise())


def test_profile_rules_do_not_leak_between_menu_readers(client):
    def menu(profile):
        token = client.post("/api/eval/token", json=profile).json()["token"]
        response = client.get(
            "/api/restaurants/R085/menu", headers={"Authorization": "Bearer " + token}
        )
        return {d["id"]: d["reasons"] for d in response.json()["dishes"]}

    veg = menu(PROFILE)
    assert "ALLERGEN_CONFLICT" in veg["D2103"]
    assert "DIET_CONFLICT" in veg["D2121"]
    assert not veg["D2114"]
    unrestricted = menu(PROFILE | {"allergens": [], "diet": "nonveg"})
    assert not unrestricted["D2103"] and not unrestricted["D2121"]


def test_reimport_rejects_substituted_source_id(tmp_path, seeded):
    from app.catalog.seed import seed_catalog

    (tmp_path / "restaurants.json").write_bytes(
        Path("data/restaurants.json").read_bytes()
    )
    data = Path("data/dishes.json").read_text(encoding="utf8")
    (tmp_path / "dishes.json").write_text(
        data.replace('"D0001"', '"D9999"'), encoding="utf8"
    )
    with pytest.raises(ValueError):
        seed_catalog(tmp_path)
    with seeded.connect() as conn:
        assert conn.scalar(text("SELECT count(*) FROM dishes")) == 3000


def test_address_edit_requires_a_complete_delivery_point(client):
    response = client.post(
        "/api/signup",
        json={
            "login": "locationtest",
            "password": "test-credentials",
            "profile": PROFILE | {"address": "Test", "lat": 12.9, "lng": 77.6},
        },
    )
    headers = {"X-CSRF-Token": response.json()["csrf_token"]}
    before = client.get("/api/profile").json()
    assert (
        client.patch(
            "/api/profile", headers=headers, json={"address": "New"}
        ).status_code
        == 422
    )
    assert client.get("/api/profile").json() == before


def test_cross_city_menu_visible_but_ineligible(client):
    token = client.post("/api/eval/token", json=PROFILE | {"city": "Pune"}).json()[
        "token"
    ]
    reply = client.get(
        "/api/restaurants/R001/menu", headers={"Authorization": "Bearer " + token}
    )
    dishes = reply.json()["dishes"]
    assert len(dishes) == 25
    assert all(not d["eligible"] and "OUT_OF_CITY" in d["reasons"] for d in dishes)


def test_address_rejects_nul_on_signup_and_edit(client):
    payload = {
        "login": "nulcheck",
        "password": "test-credentials",
        "profile": PROFILE | {"address": "N\0", "lat": 12.9, "lng": 77.6},
    }
    assert client.post("/api/signup", json=payload).status_code == 422
    payload["profile"]["address"] = "Test"
    signup = client.post("/api/signup", json=payload)
    csrf = {"X-CSRF-Token": signup.json()["csrf_token"]}
    assert (
        client.patch(
            "/api/profile",
            headers=csrf,
            json={
                "address": "N\0",
                "lat": 12.9,
                "lng": 77.6,
            },
        ).status_code
        == 422
    )


def test_probe_distinguishes_buffered_progress():
    from scripts.probe import ProgressArrivals

    first = b'event: message\r\ndata: {"method":"notifications/progress"}\r\n\r\n'
    arrivals = ProgressArrivals()
    arrivals.observe(first + first, 1.0)
    assert not arrivals.separate
    arrivals = ProgressArrivals()
    arrivals.observe(first[:35], 1.0)
    arrivals.observe(first[35:], 1.01)
    arrivals.observe(first, 1.25)
    assert arrivals.separate


@pytest.fixture
def menu_access(client):
    token = client.post("/api/eval/token", json=PROFILE | {"budget": 500}).json()[
        "token"
    ]
    return {"Authorization": f"Bearer {token}"}


def rpc(client, headers, method, params):
    """Inspect the wire response, including protocol errors and text-only content."""
    response = client.post(
        "/mcp",
        headers=headers
        | {
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": "2025-11-25",
        },
        json={"jsonrpc": "2.0", "id": 7, "method": method, "params": params},
        follow_redirects=False,
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    messages = [
        json.loads(line[5:])
        for line in response.text.splitlines()
        if line.startswith("data:") and line[5:].strip()
    ]
    return next(message for message in messages if message.get("id") == 7)


def menu_call(client, headers, **arguments):
    return rpc(
        client, headers, "tools/call", {"name": "get_menu", "arguments": arguments}
    )["result"]


def test_menu_discovery_explains_filters_and_effects(client, menu_access):
    tools = rpc(client, menu_access, "tools/list", {})["result"]["tools"]
    menu = next(t for t in tools if t["name"] == "get_menu")
    assert menu["annotations"]["readOnlyHint"] is True
    assert menu["annotations"]["openWorldHint"] is False
    assert menu["inputSchema"]["additionalProperties"] is False
    fields = menu["inputSchema"]["properties"]
    assert all(f.get("description") for f in fields.values())
    assert "inclusive" in fields["max_price"]["description"].lower()
    assert "single" in menu["description"].lower()


def test_menu_text_fallback_and_saved_exclusions(client, menu_access):
    result = menu_call(client, menu_access, restaurant_id="R085", exclusions=["dairy"])
    assert not result["isError"]
    rows = {dish["id"]: dish for dish in result["structuredContent"]["dishes"]}
    assert "ALLERGEN_CONFLICT" in rows["D2103"]["reasons"]
    assert all(not r["eligible"] for r in rows.values() if "dairy" in r["allergens"])
    summary, fallback = result["content"]
    assert "eligible" in summary["text"] and "R085" in summary["text"]
    assert json.loads(fallback["text"]) == result["structuredContent"]
    assert "description" not in fallback["text"]


def test_menu_unknown_tool_is_protocol_error(client, menu_access):
    message = rpc(
        client, menu_access, "tools/call", {"name": "unknown_tool", "arguments": {}}
    )
    assert message["error"]["code"] == -32602
    assert "result" not in message


@pytest.mark.parametrize(
    ("params", "code"),
    [
        ({"restaurant_id": "R999"}, "NOT_FOUND"),
        ({"restaurant_id": "R085", "owner": "private-test-value"}, "INVALID_ARGUMENT"),
        (
            {"restaurant_id": "R085", "exclusions": ["private-test-value"]},
            "INVALID_ARGUMENT",
        ),
    ],
)
def test_menu_recoverable_errors(client, menu_access, params, code):
    result = menu_call(client, menu_access, **params)
    assert result["isError"] and result["content"][0]["text"] == code
    assert "private-test-value" not in json.dumps(result)
    assert len(result["content"][1]["text"]) > 10


def test_menu_filters_match_rest(client, menu_access):
    filters = {
        "max_price": 272,
        "min_spice": 4,
        "veg_only": True,
        "exclusions": ["peanut", "dairy"],
    }
    result = menu_call(client, menu_access, restaurant_id="R085", **filters)
    path = "/api/restaurants/R085/menu"
    rest = client.get(path, headers=menu_access, params=filters)
    assert rest.json() == result["structuredContent"]
    dishes = rest.json()["dishes"]
    assert "D2114" in {row["id"] for row in dishes}
    assert all(
        d["veg_type"] == "veg" and d["price"] <= 272 and d["spice_level"] >= 4
        for d in dishes
    )
    for params in (
        {"owner": "x"},
        {"min_spice": "3.1"},
        {"exclusions": "unknown"},
        {"max_price": ["1", "500"]},
    ):
        assert client.get(path, headers=menu_access, params=params).status_code == 422


def test_menu_closed_and_empty_are_distinct(client, menu_access):
    closed = menu_call(client, menu_access, restaurant_id="R013")
    assert "closed" in closed["content"][0]["text"].lower()
    assert all(
        "CLOSED" in dish["reasons"] for dish in closed["structuredContent"]["dishes"]
    )
    empty = menu_call(client, menu_access, restaurant_id="R085", max_price=1)
    assert not empty["isError"] and empty["structuredContent"]["dishes"] == []
    assert "filter" in empty["content"][0]["text"].lower()
