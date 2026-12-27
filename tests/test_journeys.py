import asyncio
from uuid import uuid4

import httpx
import pytest

from app.genie.intent import Intent
from app.genie.semantic import grounded_search
from evals.run import send


def test_compound_request_and_real_named_food():
    phrase = "something spicy under 300 that arrives in 30 minutes, no peanuts, I am vegetarian"

    def check(q):
        return grounded_search(
            "order " + q, Intent(goal="browse", query=q), frozenset()
        ).query

    assert check(phrase) is None
    assert check("sushi under 300 without dairy") == "sushi"
    assert check("paneer tikka below 400") == "paneer tikka"


def test_one_is_not_an_ordinal():
    proposal = Intent(goal="add", query="dosa", ordinal=1)
    result = grounded_search("ek dosa add kar do", proposal, frozenset({"dosa"}))
    assert result.quantity == 1 and result.ordinal is None


@pytest.mark.parametrize(
    "message",
    [
        "Is the bill going to change if we make it three?",
        "How much if I make it three?",
    ],
)
def test_price_question(message):
    from app.genie.intent import interpret
    from app.genie.provider import Attempts

    async def unexpected(body):
        pytest.fail("unnecessary inference")

    i = asyncio.run(
        interpret(
            message,
            {"cart": [{"quantity": 2}]},
            Attempts(unexpected),
        )
    )
    assert (i.goal, i.operation, i.quantity) == ("quote", "set", 3)


@pytest.mark.parametrize(
    "city,food,excluded",
    [
        ("Chennai", "egg fried rice please", "egg"),
        ("Mumbai", "I want prawn curry", "shellfish"),
    ],
)
def test_allergy_and_safe_followup(seeded, live_server, city, food, excluded):
    async def run():
        async with (
            live_server() as url,
            httpx.AsyncClient(base_url=url, trust_env=False) as http,
        ):
            profile = {"city": city, "diet": "nonveg", "allergens": [excluded]}
            token = (await http.post("/api/eval/token", json=profile)).json()["token"]
            http.headers["authorization"] = "Bearer " + token
            thread = str(uuid4())

            async def turn(msg, n):
                events, _, _ = await send(
                    http,
                    {
                        "text": msg,
                        "thread": thread,
                        "turn_id": str(uuid4()),
                        "expected_revision": n,
                        "reply_revision": n,
                    },
                )
                assert [e["data"] for e in events if e["event"] == "tool_started"] == [
                    "search_restaurants"
                ]
                return events[-1]["data"]

            reply = await turn(food, 0)
            assert excluded in reply and "allergy" in reply and "?" in reply
            choices = (await turn("yes", 1))["choices"]
            assert choices and all(excluded not in c["allergens"] for c in choices)
            assert not (await http.get("/api/cart")).json()["lines"]

    asyncio.run(run())


def test_independent_oracle():
    from evals.journeys import eligible

    p = {"city": "Bengaluru", "diet": "veg", "allergens": ["peanut"]}
    ids = eligible(p, "something spicy under 300 in 30 minutes", {"max_total": 300})
    assert set(ids) == {"D0618", "D1815", "D2114", "D2421"}
    assert not eligible(
        p | {"city": "Mumbai"}, "a dessert under 150", {"max_total": 150}
    )
    assert eligible(p, "a dessert under 150", {"max_total": 150})


def test_empty_result_must_match_original_search():
    from evals.journeys import matches_target

    assert matches_target("a dessert under 150", {"cuisine": "Desserts"})
    assert not matches_target("a dessert under 150", {"query": "chocolate"})
    assert not matches_target("chicken biryani for two", {"query": "chicken biryani"})
    assert matches_target(
        "chicken biryani for two", {"query": "chicken biryani", "quantity": 2}
    )
    assert not matches_target(
        "order from Test House 9, anything", {"restaurant_name": "Test House 1"}
    )


def test_preserve_diet_suffix_in_named_food():
    from app.genie.semantic import dish_fragment

    assert dish_fragment("superveg") == "superveg"


def test_false_no_match_rejected():
    from evals.journeys import assess_empty

    assert (
        assess_empty(
            {"D0001": (1, 200, 20)},
            "No verified match in Delhi",
            ["search_restaurants"],
            {"city": "Delhi"},
            {},
        )
        == "failed discovery"
    )


@pytest.mark.parametrize(
    "message",
    [
        "Anything good?",
        "Something delicious please",
        "I want something tasty",
        "Make it three",
    ],
)
def test_underspecified_opening(message):
    from app.genie.semantic import opening_question

    assert "?" in opening_question(message.casefold())
    assert not opening_question("something tasty under 350")
    assert not opening_question("show something spicy")
