"""Check multi-turn suggestions against the real cart and authenticated tools."""

import asyncio
import json
from uuid import uuid4

import httpx
import pytest
from test_checkout import buyer


def conversation(seeded, live_server, messages, dish=None, budget=1000):
    headers = buyer(seeded, budget=budget)

    async def exercise():
        async with (
            live_server() as url,
            httpx.AsyncClient(base_url=url, headers=headers, trust_env=False) as http,
        ):
            if dish:
                (
                    await http.post("/api/cart", json={"dish_id": dish})
                ).raise_for_status()
            before = (await http.get("/api/cart")).json()
            thread = str(uuid4())
            answers = []
            for rev, message in enumerate(messages):
                payload = {
                    "thread": thread,
                    "turn_id": str(uuid4()),
                    "text": message,
                    "expected_revision": rev,
                    "reply_revision": rev,
                    "cart_version": before["version"],
                }
                response = (
                    await http.post("/api/chat", json=payload)
                ).raise_for_status()
                events = [
                    json.loads(line[5:])
                    for line in response.text.splitlines()
                    if line.startswith("data:")
                ]
                assert events[-1]["event"] == "text"
                assert not any(
                    e["event"] == "tool_started"
                    and e["data"] in ("add_to_cart", "place_order")
                    for e in events
                )
                assert (await http.get("/api/cart")).json() == before
                reply = events[-1]["data"]
                answers.append(reply if isinstance(reply, dict) else {"message": reply})
            return answers

    return asyncio.run(exercise())


def test_decline_then_misspelled_side_and_other_dishes(seeded, live_server):
    _, side, others, _ = conversation(
        seeded,
        live_server,
        [
            "review",
            "no add kadhai panner as well show me some",
            "see other dishes",
            "yes",
        ],
        "D2114",
    )
    assert "kadai paneer" in side["message"].lower()
    assert "Sweet Corner 85" in side["message"] and "728" in side["message"]
    assert others["choices"] and all(
        c["restaurant_id"] == "R085" and c["dish_id"] != "D2114" and c["total"] <= 728
        for c in others["choices"]
    )


def test_displayed_anchor_does_not_replace_cart(seeded, live_server):
    search, pair, other = conversation(
        seeded,
        live_server,
        [
            "Chole Bhature",
            "suggest dosa along with this chole bhature",
            "see other dishes",
        ],
        "D0618",
        499,
    )
    assert search["choices"]
    assert (
        "chole bhature" in pair["message"].lower() and "dosa" in pair["message"].lower()
    )
    assert "Kadai Paneer" in pair["message"] and not pair.get("choices")
    assert "227" in other["message"] and not other.get("choices")


@pytest.mark.parametrize("side", ["dosa", "dessert"])
def test_incompatible_pair(seeded, live_server, side):
    (answer,) = conversation(
        seeded, live_server, [f"I want to order paneer along with {side}"]
    )
    assert not answer.get("choices")
    assert all(
        word in answer["message"].lower() for word in ["paneer", side, "restaurant"]
    )


def test_compatible_pair_and_strict_total(seeded, live_server):
    good, bad = conversation(
        seeded,
        live_server,
        [
            "Kadai paneer and jeera rice under 700",
            "Kadai paneer with jeera rice under 368",
        ],
    )
    a, b = good["choices"]
    assert a["restaurant_id"] == b["restaurant_id"]
    assert "Kadai Paneer" in a["dish_name"] and "Jeera Rice" in b["dish_name"]
    assert a["total"] + b["total"] < 700
    assert not bad.get("choices") and "367" in bad["message"]


def test_pair_adds_one_item_per_click_then_reviews(seeded, live_server):
    async def exercise():
        async with (
            live_server() as url,
            httpx.AsyncClient(
                base_url=url, headers=buyer(seeded), trust_env=False
            ) as http,
        ):
            thread = str(uuid4())

            async def send(n, msg, **kwargs):
                response = (
                    await http.post(
                        "/api/chat",
                        json={
                            "thread": thread,
                            "turn_id": str(uuid4()),
                            "expected_revision": n,
                            "reply_revision": n,
                            "text": msg,
                            **kwargs,
                        },
                    )
                ).raise_for_status()
                return [
                    json.loads(line[5:])
                    for line in response.text.splitlines()
                    if line.startswith("data:")
                ]

            first = await send(0, "Kadai paneer and jeera rice up to 368")
            a, b = first[-1]["data"]["choices"]
            click = await send(1, "Add", selection=1, cart_version=0)
            assert not any(e["event"] == "review_ready" for e in click)
            assert click[-1]["data"]["choices"][0]["dish_id"] == b["dish_id"]
            cart = (await http.get("/api/cart")).json()
            assert [x["dish_id"] for x in cart["lines"]] == [a["dish_id"]]
            final = await send(2, "Add", selection=1, cart_version=cart["version"])
            review = next(e["data"] for e in final if e["event"] == "review_ready")
            assert review["total"] == 368 and len(review["lines"]) == 2
            assert not any(e["event"] == "order_status" for e in final)

    asyncio.run(exercise())


def test_pair_keeps_exclusions_and_budget(seeded, live_server):
    first, next_search = conversation(
        seeded,
        live_server,
        [
            "Kadai paneer with jeera rice under 500 without dairy",
            "Kadai paneer and jeera rice",
        ],
    )
    for answer in (first, next_search):
        assert not answer.get("choices")
        assert "499" in answer["message"] and "paneer" in answer["message"].lower()


def test_named_side_only_searches_cart_outlet(seeded, live_server):
    missing, found = conversation(
        seeded,
        live_server,
        ["I want to add a dosa along with this", "suggest jeera rice with it"],
        "D0618",
    )
    assert "Dosa Co 25" in missing["message"] and "dosa" in missing["message"]
    assert found["choices"] and all(
        c["restaurant_id"] == "R025" and "Jeera Rice" in c["dish_name"]
        for c in found["choices"]
    )


def test_fresh_spicy_search_with_paneer_in_cart(seeded, live_server):
    first, pair, others = conversation(
        seeded,
        live_server,
        [
            "Spicy food under \u20b9500",
            "suggest dosa along with this chole bhature",
            "see other dishes",
        ],
        "D0618",
    )
    assert any(c["dish_name"] == "Chole Bhature" for c in first["choices"])
    assert "Kadai Paneer" in pair["message"] and "Chole Bhature" in pair["message"]
    assert "90 left" in pair["message"] and not pair.get("choices")
    assert "227 left" in others["message"] and not others.get("choices")
