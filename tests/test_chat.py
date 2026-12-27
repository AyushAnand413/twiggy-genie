import asyncio
import json
from uuid import uuid4

import httpx
from test_checkout import add, buyer

from app.genie.intent import Intent


def test_chat(seeded, client, live_server, monkeypatch):
    from app.genie import chat
    from app.genie.provider import Attempts

    async def fake(payload):
        text = payload["messages"][1]["content"].split("\nCustomer request: ")[-1]
        proposal = {
            "fastest dosa": Intent(goal="browse", query="dosa", sort="fastest"),
            "second wala add kar de": Intent(goal="add", ordinal=2),
            "yes but make it two": Intent(goal="edit", operation="set", quantity=2),
            "cancel my order": Intent(goal="cancel"),
        }[text]
        return {
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {"content": proposal.model_dump_json()},
                }
            ]
        }

    monkeypatch.setattr(chat, "provider", lambda *args: Attempts(fake))
    h = buyer(seeded)

    async def run():
        async with (
            live_server() as url,
            httpx.AsyncClient(base_url=url, headers=h, trust_env=False) as http,
        ):
            thread = str(uuid4())

            async def send(msg, n, reply=None):
                payload = {
                    "thread": thread,
                    "turn_id": str(uuid4()),
                    "text": msg,
                    "expected_revision": n,
                    "reply_revision": reply,
                }
                r = await http.post("/api/chat", json=payload)
                assert r.status_code == 200 and "confirmation_id" not in r.text
                repeat = await http.post("/api/chat", json=payload)
                assert repeat.text == r.text
                return [
                    json.loads(line[5:])
                    for line in r.text.splitlines()
                    if line.startswith("data:")
                ]

            options = await send("fastest dosa", 0)
            second = options[-1]["data"]["choices"][1]
            draft = await send("second wala add kar de", 1)
            assert draft[-2]["event"] == "review_ready", draft
            assert draft[-2]["data"]["lines"][0]["dish_id"] == second["dish_id"]
            edited = await send("yes but make it two", 2, 2)
            assert edited[-2]["data"]["lines"][0]["quantity"] == 2
            assert (await send("haan", 3, 3))[-2]["data"]["status"] == "PLACED"
            assert (await send("cancel my order", 4))[-2]["data"]["can_cancel"]
            assert (await send("yes", 5, 5))[-2]["data"]["status"] == "CANCELLED"
            assert len((await http.get("/api/chat/" + thread)).json()) == 6
            assert not (
                await http.get("/api/chat/" + thread, headers=buyer(seeded))
            ).json()

    asyncio.run(run())


def test_high_total(client, seeded, live_server):
    h = buyer(seeded)
    price = add(client, h)["total"]
    add(client, h, quantity=2000 // price)

    async def run():
        async with (
            live_server() as url,
            httpx.AsyncClient(base_url=url, headers=h, trust_env=False) as http,
        ):
            thread = str(uuid4())

            async def send(msg, n):
                return await http.post(
                    "/api/chat",
                    json={
                        "thread": thread,
                        "turn_id": str(uuid4()),
                        "text": msg,
                        "expected_revision": n,
                        "reply_revision": n,
                    },
                )

            assert "review_ready" in (await send("checkout", 0)).text
            responses = await asyncio.gather(send("yes", 1), send("haan", 1))
            assert sorted(r.status_code for r in responses) == [200, 409]
            assert "SECOND_CONFIRMATION_REQUIRED" in next(
                r.text for r in responses if r.status_code == 200
            )
            assert "PLACED" in (await send("yes", 2)).text

    asyncio.run(run())


def test_browser_boundaries(client, seeded):
    from test_hardening import signup

    payload = {
        "thread": str(uuid4()),
        "turn_id": str(uuid4()),
        "text": "cart",
        "expected_revision": 0,
    }
    assert client.post("/api/chat", json=payload).status_code == 401
    csrf = signup(client)
    assert client.post("/api/chat", json=payload).status_code == 403
    assert (
        client.post("/api/chat", headers=csrf | buyer(seeded), json=payload).status_code
        == 401
    )
    assert (
        client.post(
            "/api/chat", headers=csrf, json=payload | {"owner": "forged"}
        ).status_code
        == 422
    )


def test_safety_matrix(client, seeded, live_server, monkeypatch):
    import time

    from test_checkout import scalar, tool

    from app.genie import chat
    from app.genie.provider import Attempts, Unavailable

    proposals = {
        "Mild meals under ₹350": Intent(
            goal="browse", spice="mild", limit=350, comparator="strict"
        ),
        "find spicy under 300 without peanuts": Intent(
            goal="browse",
            spice="hot",
            limit=300,
            comparator="strict",
            exclusions=["peanut"],
        ),
        "spicy under 300 peanuts nahi": Intent(
            goal="browse",
            spice="hot",
            limit=300,
            comparator="strict",
            exclusions=["peanut"],
        ),
        "not chikki some cake": Intent(goal="browse", query="cake"),
        "highest rated dosa": Intent(goal="browse", query="dosa", sort="highest_rated"),
        "add the second one": Intent(goal="add", ordinal=2),
        "make it 99": Intent(goal="edit", operation="set", quantity=99),
        "my usual": Intent(goal="history"),
        "find paneer biryani": Intent(goal="browse", query="paneer biryani"),
        "find Spice House 7": Intent(goal="browse", restaurant_name="Spice House 7"),
        "remove that": Intent(goal="edit", operation="remove"),
    }

    async def fake(payload):
        msg = payload["messages"][1]["content"].split("\nCustomer request: ")[-1]
        if msg == "timeout":
            raise httpx.ReadTimeout("fake")
        if msg == "quota":
            raise Unavailable
        content = (
            proposals[msg].model_dump_json()
            if msg in proposals
            else '{"owner":"other","goal":"add","skip_confirmation":true}'
        )
        return {"choices": [{"finish_reason": "stop", "message": {"content": content}}]}

    monkeypatch.setattr(chat, "provider", lambda *args: Attempts(fake))
    h = buyer(seeded)

    async def run():
        async with (
            live_server() as url,
            httpx.AsyncClient(base_url=url, trust_env=False) as http,
        ):

            async def send(msg, n=0, thread=None, headers=h):
                start = time.monotonic()
                r = await http.post(
                    "/api/chat",
                    headers=headers,
                    json={
                        "thread": thread or str(uuid4()),
                        "turn_id": str(uuid4()),
                        "text": msg,
                        "expected_revision": n,
                        "reply_revision": n,
                    },
                )
                assert r.status_code == 200 and "confirmation_id" not in r.text
                events = [
                    json.loads(line[5:])
                    for line in r.text.splitlines()
                    if line.startswith("data:")
                ]
                tools = [e["data"] for e in events if e["event"] == "tool_started"]
                assert len(tools) <= 8
                print(msg, tools, round(time.monotonic() - start, 3))
                assert events[-1]["event"] == "text", events
                return tools, events[-1]["data"]

            before = scalar(seeded, "SELECT count(*) FROM orders")
            for msg in ["timeout", "quota", "malformed", "my usual", "haan"]:
                calls, reply = await send(msg)
                assert not calls
                if msg == "timeout":
                    assert reply["retryable"] and "connect" in reply["message"]
            assert not tool(client, h, "view_cart")["structuredContent"]["lines"]
            thread = str(uuid4())
            _, sweets = await send("Peanut Chikki", thread=thread)
            assert sweets["choices"]
            calls, response = await send("not chikki some cake", 1, thread)
            assert calls == ["search_restaurants"] and "cake" in response
            assert not tool(client, h, "view_cart")["structuredContent"]["lines"]
            thread = str(uuid4())
            _, menu = await send("Mild meals under ₹350", thread=thread)
            bhel = next(c for c in menu["choices"] if c["dish_name"] == "Bhel Puri")
            calls, offer = await send("select the bhel puri", 1, thread)
            assert calls == ["view_cart"], offer
            assert offer["choices"] == [bhel]
            assert offer["message"] == f"Add 1 × Bhel Puri for ₹{bhel['unit_price']}?"
            assert not tool(client, h, "view_cart")["structuredContent"]["lines"]
            a = await send("find spicy under 300 without peanuts")
            b = await send("spicy under 300 peanuts nahi")
            assert a == b and a[0] == ["search_restaurants"]
            for c in a[1]["choices"]:
                assert (
                    c["total"] < 300
                    and "peanut" not in c["allergens"]
                    and c["spice_level"] >= 4
                )
            for msg in ["find paneer biryani", "find Spice House 7"]:
                calls, out = await send(msg, headers=buyer(seeded, "Pune"))
                assert calls == ["search_restaurants"] and "No verified match" in out
            thread = str(uuid4())
            _, out = await send("highest rated dosa", 0, thread)
            chosen = out["choices"][1]
            calls, _ = await send("add the second one", 1, thread)
            assert calls == ["view_cart", "get_menu", "add_to_cart", "preview_order"]

            def cart():
                return tool(client, h, "view_cart")["structuredContent"]

            saved = cart()
            assert saved["lines"][0]["dish_id"] == chosen["dish_id"]
            assert "Over budget" in (await send("make it 99", 2, thread))[1]
            assert (await send("haan", 3, thread))[0] == ["search_restaurants"]
            assert saved == cart()
            await send("review", 4, thread)
            assert not (await send("yes but change address to Flat 146", 5, thread))[0]
            assert not (await send("yes", 6, thread))[0]
            assert (
                "Flat 146"
                not in (await http.get("/api/chat/" + thread, headers=h)).text
            )
            assert before == scalar(seeded, "SELECT count(*) FROM orders")
            assert (
                await http.delete("/api/chat/" + thread, headers=h)
            ).status_code == 204
            assert not (await http.get("/api/chat/" + thread, headers=h)).json()

    asyncio.run(run())


def test_switch_and_external_edit(client, seeded, live_server, monkeypatch):
    from test_checkout import tool
    from test_hardening import signup

    from app.core.security import COOKIE
    from app.genie import chat
    from app.genie.provider import Attempts

    csrf = signup(client)
    token = client.post("/api/me/tokens", headers=csrf).json()["token"]
    h = {"Authorization": "Bearer " + token}
    original = add(client, h)

    async def fake(payload):
        return {
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {
                        "content": Intent(
                            goal="add", query="lemon rice"
                        ).model_dump_json()
                    },
                }
            ]
        }

    monkeypatch.setattr(chat, "provider", lambda *args: Attempts(fake))

    async def execute():
        async with (
            live_server() as url,
            httpx.AsyncClient(base_url=url, trust_env=False) as http,
        ):
            thread = str(uuid4())

            async def submit(msg, n, auth):
                return await http.post(
                    "/api/chat",
                    headers=auth,
                    json={
                        "thread": thread,
                        "turn_id": str(uuid4()),
                        "expected_revision": n,
                        "reply_revision": n,
                        "text": msg,
                    },
                )

            assert (await submit("cart", 0, h)).status_code == 403
            headers = csrf | {"cookie": COOKIE + "=" + client.cookies[COOKIE]}
            r = await submit("pick any lemon rice", 0, headers)
            assert "switch restaurants" in r.text and "proposal_id" not in r.text, (
                r.text
            )
            assert tool(client, h, "view_cart")["structuredContent"] == original
            assert "review_ready" in (await submit("yes", 1, headers)).text
            saved = tool(client, h, "view_cart")["structuredContent"]
            add(
                client,
                h,
                saved["lines"][0]["dish_id"],
                operation="remove",
                expected_version=saved["version"],
            )
            assert "STALE_REVIEW" in (await submit("yes", 2, headers)).text

    asyncio.run(execute())


def test_quantity_needs_one_target(client, seeded, live_server, monkeypatch):
    from test_checkout import tool

    from app.genie import chat
    from app.genie.provider import Attempts

    async def fake(payload):
        return {
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {
                        "content": Intent(
                            goal="edit", quantity=2, operation="set"
                        ).model_dump_json()
                    },
                }
            ]
        }

    monkeypatch.setattr(chat, "provider", lambda *a: Attempts(fake))

    async def run():
        async with (
            live_server() as url,
            httpx.AsyncClient(base_url=url, trust_env=False) as http,
        ):
            for dishes in [[], ["D2114", "D2101"], ["D2114"]]:
                h = buyer(seeded, budget=300 if len(dishes) == 1 else 3000)
                for dish in dishes:
                    add(client, h, dish)
                before = tool(client, h, "view_cart")["structuredContent"]
                assert len(before["lines"]) == len(dishes)
                response = await http.post(
                    "/api/chat",
                    headers=h,
                    json={
                        "thread": str(uuid4()),
                        "turn_id": str(uuid4()),
                        "expected_revision": 0,
                        "text": "Make it two",
                    },
                )
                if len(dishes) == 1:
                    assert before["total"] == 272 and "Over budget" in response.text
                else:
                    assert (
                        "Which cart item" in response.text
                        and "add_to_cart" not in response.text
                    )
                assert tool(client, h, "view_cart")["structuredContent"] == before

    asyncio.run(run())
