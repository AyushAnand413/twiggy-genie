import asyncio
import json
from uuid import uuid4

import httpx
from test_events import signup


def test_shell(client):
    page = client.get("/")
    assert page.status_code == 200
    for path in ("/static/styles.css", "/static/app.js"):
        assert path in page.text and client.get(path).status_code == 200
    assert "script-src 'self'" in page.headers["content-security-policy"]


def test_browser_checkout(client, live_server):
    headers = signup(client)

    async def exercise():
        async with (
            live_server() as url,
            httpx.AsyncClient(base_url=url, headers=headers, trust_env=False) as http,
        ):
            for cookie in client.cookies.jar:
                http.cookies.set(cookie.name, cookie.value)
            thread = str(uuid4())

            async def turn(rev, msg, **kwargs):
                r = await http.post(
                    "/api/chat",
                    json=dict(
                        thread=thread,
                        turn_id=str(uuid4()),
                        expected_revision=rev,
                        reply_revision=rev,
                        text=msg,
                        **kwargs,
                    ),
                )
                assert r.status_code == 200 and "confirmation_id" not in r.text
                return [
                    json.loads(s[5:])
                    for s in r.text.splitlines()
                    if s.startswith("data:")
                ]

            search = await turn(0, "Dosa", browse="Dosa")
            chunks = [e["data"] for e in search if e["event"] == "text_delta"]
            assert len(chunks) > 1
            assert "".join(chunks) == search[-1]["data"]["message"]
            options = search[-1]["data"]["choices"]
            draft = await turn(1, "Add", selection=1, cart_version=0)
            review = draft[-2]["data"]
            assert review["lines"][0]["dish_id"] == options[0]["dish_id"]
            assert review["prep_minutes"] <= review["eta_minutes"]

            async def snapshot():
                return (await http.post("/api/web/snapshot")).json()

            assert (await snapshot())["cart"]["version"] == 1
            check = f"/api/web/version?thread={thread}&revision=2"
            assert (await http.get(check)).json()["approval_available"]
            async with live_server() as restarted:
                assert (await http.get(restarted + check)).json()["approval_available"]
                http.base_url = restarted
                assert (await turn(2, "yes"))[-2]["data"]["status"] == "PLACED"
                http.base_url = url
            assert (
                await http.post(
                    "/api/chat",
                    json={
                        "thread": thread,
                        "turn_id": str(uuid4()),
                        "expected_revision": 2,
                        "reply_revision": 2,
                        "text": "yes",
                    },
                )
            ).status_code == 409
            state = await snapshot()
            assert len(state["orders"]) == 1 and not state["cart"]["lines"]
            stages = (await http.get(check)).json()["stages"]
            assert stages[state["orders"][0]["order_id"]] == "PLACED"
            outlet = options[0]["restaurant_name"]
            response = await turn(
                3, "Show menu", outlet=outlet, cart_version=state["cart"]["version"]
            )
            cards = response[-1]["data"]["choices"]
            assert cards and all(c["restaurant_name"] == outlet for c in cards)
            async with httpx.AsyncClient(base_url=url, trust_env=False) as other:
                token = (
                    await other.post(
                        "/api/eval/token",
                        json={"city": "Bengaluru", "allergens": [], "diet": "veg"},
                    )
                ).json()["token"]
                other.headers["Authorization"] = "Bearer " + token
                assert (await other.get("/api/chat/" + thread)).json() == []
                order = "/api/orders/" + state["orders"][0]["order_id"]
                assert (await other.get(order)).status_code == 404
                assert (await other.post(order + "/cancel", json={})).status_code == 404
            assert (await http.post("/api/logout")).status_code == 204
            assert (await http.get("/api/web/version")).status_code == 401

    asyncio.run(exercise())


def test_guest_uses_cookie_and_separate_cart(client):
    assert client.get("/api/web/session").json()["guest"]
    r = client.post("/api/guest")
    assert r.status_code == 201 and set(r.json()) == {"csrf_token"}
    h = {"x-csrf-token": r.json()["csrf_token"]}
    assert client.get("/api/web/session").json()["guest"]
    assert client.post("/api/cart", json={"dish_id": "D2114"}).status_code == 403
    assert client.post("/api/cart", json={"dish_id": "D2114"}, headers=h).is_success
    assert client.post("/api/guest").status_code == 409
    assert client.get("/api/cart").json()["total"] == 272
    signup(client)
    assert not client.get("/api/web/session").json()["guest"]
    assert client.post("/api/guest").status_code == 409
    assert not client.get("/api/cart").json()["lines"]
    assert client.post("/api/web/snapshot", headers=h).status_code == 403


def test_floating_chat_shell(client):
    html = client.get("/").text
    assert 'aria-controls="mini"' in html and 'id="miniComposer"' in html
    assert 'id="dictate"' in html and 'id="speak"' in html
    assert html.count('id="feed"') == 1


def test_storefront(client):
    page = client.get("/api/web/catalogue")
    assert page.status_code == 200
    assert page.json() and all(d["veg_type"] == "veg" for d in page.json())
    assert not client.get("/api/web/session").json()["active"]
    headers = signup(client)
    rows = client.get("/api/web/catalogue").json()
    assert len({d["restaurant_id"] for d in rows}) > 3
    item = rows[0]
    menu = client.get(f"/api/restaurants/{item['restaurant_id']}/menu").json()
    assert any(d["id"] == item["dish_id"] and d["eligible"] for d in menu["dishes"])
    edit = {"dish_id": item["dish_id"], "expected_version": 0}
    assert client.post("/api/cart", json=edit).status_code == 403
    cart = client.post("/api/cart", headers=headers, json=edit).json()
    assert cart["total"] == item["unit_price"]
    review = client.post(
        "/api/orders/preview",
        headers=headers,
        json={"expected_version": cart["version"]},
    ).json()
    placed = client.post(
        "/api/orders",
        headers=headers,
        json={"confirmation_id": review["confirmation_id"]},
    )
    assert placed.json()["status"] == "PLACED"


def test_dessert_with_reviewed_cart(client, seeded, live_server):
    from test_checkout import add, buyer

    headers = buyer(seeded, budget=500)
    cart = add(client, headers, "D0618")
    assert cart["total"] == 272

    async def exercise():
        async with (
            live_server() as url,
            httpx.AsyncClient(base_url=url, headers=headers, trust_env=False) as http,
        ):
            thread = str(uuid4())

            async def turn(n, message):
                response = await http.post(
                    "/api/chat",
                    json={
                        "thread": thread,
                        "turn_id": str(uuid4()),
                        "expected_revision": n,
                        "reply_revision": n,
                        "text": message,
                    },
                )
                return [
                    json.loads(line[5:])
                    for line in response.text.splitlines()
                    if line.startswith("data:")
                ]

            assert (await turn(0, "review"))[-2]["event"] == "review_ready"
            for n, message in enumerate(
                (
                    "no recommed a dessert along with this",
                    "i want to add dessert along with that",
                ),
                1,
            ):
                events = await turn(n, message)
                answer = events[-1]["data"]
                if isinstance(answer, dict):
                    answer = answer["message"]
                assert "Dosa Co 25" in answer and "₹228" in answer
                assert [e["data"] for e in events if e["event"] == "tool_started"] == [
                    "view_cart",
                    "get_menu",
                    "search_restaurants",
                ]
            assert "place_order" not in str(await turn(3, "yes"))
            assert (await http.get("/api/cart")).json() == cart

    asyncio.run(exercise())


def test_side_choices_keep_restaurant_and_remaining_budget(client, seeded, live_server):
    from test_checkout import add, buyer

    headers = buyer(seeded, budget=300)
    cart = add(client, headers, "D0151")

    async def exercise():
        async with (
            live_server() as url,
            httpx.AsyncClient(base_url=url, trust_env=False) as http,
        ):
            return await http.post(
                "/api/chat",
                headers=headers,
                json={
                    "thread": str(uuid4()),
                    "turn_id": str(uuid4()),
                    "expected_revision": 0,
                    "text": "suggest a dessert with this",
                },
            )

    response = asyncio.run(exercise())
    events = [
        json.loads(line[5:])
        for line in response.text.splitlines()
        if line.startswith("data:")
    ]
    options = events[-1]["data"]["choices"]
    assert options and all(
        item["restaurant_id"] == cart["restaurant_id"] and item["total"] <= 152
        for item in options
    )
    assert client.get("/api/cart", headers=headers).json() == cart


def test_public_shell_and_lazy_voice(client):
    from pathlib import Path

    root = Path("public")
    assert (root / "index.html").read_bytes() == client.get("/").content
    js = client.get("/static/app.js").text
    assert "SpeechRecognition" not in js
    assert 'import("./voice.js")' in js
    assert "whisper" not in (root / "index.html").read_text(encoding="utf8").lower()
    for name in ("voice.js", "transcribe.js"):
        assert client.get("/static/" + name).status_code == 200
    # Static module imports inherit the document's self-only script policy.
    worker = client.get("/static/transcribe.js").text
    assert 'await import("https://cdn.jsdelivr.net/' in worker
    assert not any(line.startswith("import ") for line in worker.splitlines())


def test_api_without_public_bundle(seeded, monkeypatch, tmp_path):
    from fastapi.testclient import TestClient

    from app.core.settings import Settings
    from app.main import create_app
    from app.web import events

    monkeypatch.setattr(events, "STATIC", tmp_path / "absent")
    with TestClient(
        create_app(Settings(public_origin="https://localhost:8000"))
    ) as api:
        assert api.get("/ready").status_code == 200
