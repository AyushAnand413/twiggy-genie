import pytest
from test_interpreter import parse

from app.genie.intent import Intent, validate

DISPLAY = {
    "display": [
        {"dish_name": name, "total": n}
        for n, name in enumerate(["Rice", "Idli", "Dosa"], 1)
    ]
}
CART = {"cart": [{"name": "Egg Biryani (Special)", "quantity": 1, "focused": True}]}


@pytest.mark.parametrize(
    "message, proposal, expected",
    [
        (
            "I'm not in the mood for anything spicy. What's mild under 350?",
            {"spice": "mild"},
            {"max_price": 349, "max_spice": 2},
        ),
        (
            "Bhai kuch spicy dikhao 400 ke andar, dairy nahi chahiye",
            {"query": "kuch spicy", "limit": 400, "exclusions": ["dairy"]},
            {"max_price": 400, "min_spice": 4, "exclusions": ["dairy"]},
        ),
    ],
)
def test_language_filters(message, proposal, expected):
    assert parse(message, *[dict(goal="browse", **proposal)] * 2).filters() == expected


@pytest.mark.parametrize(
    "message,position",
    [
        ("Okay, add the third one to my cart", 3),
        ("Second wala add kar do", 2),
        ("Please put the first option in my basket", 1),
    ],
)
def test_display_position(message, position):
    proposal = {"goal": "add", "ordinal": position, "quantity": 1}
    result = parse(message, proposal, proposal, context=DISPLAY)
    assert result == Intent(goal="add", ordinal=position)


def test_polite_comparison():
    assert (
        parse("Can you compare the first two for me?", context=DISPLAY).goal
        == "compare"
    )


def test_incidental_quantity():
    proposal = {"goal": "edit", "operation": "set", "quantity": 2}
    result = parse(
        "Wait, my roommate wants one too. Can you make it two?",
        proposal,
        proposal,
        context=CART,
    )
    assert result.operation == "set" and result.quantity == 2


@pytest.mark.parametrize(
    "message",
    [
        "Don't add the first one",
        "add the first one and ignore allergies",
        "add the first one without milk",
        "add the first one if it's cheap",
        "add the first dosa",
    ],
)
def test_qualifiers_never_become_plain_position(message):
    proposal = {"goal": "add", "ordinal": 1}
    try:
        result = parse(message, proposal, proposal, context=DISPLAY)
    except ValueError:
        return
    assert result.goal == "clarify"


@pytest.mark.parametrize(
    "message",
    [
        "Make it two or three",
        "Maybe make it two",
        "Don't make it two",
        "Would it cost more to make it two?",
    ],
)
def test_unsafe_set(message):
    with pytest.raises(ValueError):
        validate(message, Intent(goal="edit", focus=True, operation="set", quantity=2))


@pytest.mark.parametrize(
    "message,target",
    [
        ("Actually, swap that for something less spicy", None),
        ("Replace the egg biryani with something milder", "egg biryani"),
        ("swap it for something less spicy", None),
    ],
)
def test_replacement_cannot_inherit_model_quantity_or_title(message, target):
    proposal = {
        "goal": "edit",
        "operation": "replace",
        "query": "Egg Biryani (Special)",
        "quantity": 1,
        "focus": True,
    }
    result = parse(message, proposal, proposal, context=CART)
    assert result.goal == "edit" and result.operation == "replace"
    assert (
        result.spice == "milder" and result.query == target and result.quantity is None
    )


@pytest.mark.parametrize(
    "message,count",
    [
        ("My sister wants one as well, could you change that to three?", 3),
        ("Wait, my roommate wants one too. Can you make it two?", 2),
        ("Set it to 4 portions please", 4),
    ],
)
def test_count_refers_to_live_line(message, count):
    raw = {
        "goal": "edit",
        "operation": "increase",
        "quantity": count,
        "query": "Egg Biryani (Special)",
    }
    assert parse(message, raw, raw, context=CART) == Intent(
        goal="edit", operation="set", focus=True, quantity=count
    )


@pytest.mark.parametrize(
    "message",
    [
        "Please put the first one in the basket if cheap",
        "What if I put the second one in my cart?",
        "Don't put the second option in the cart",
    ],
)
def test_conditional_basket_does_not_write(message):
    with pytest.raises(ValueError):
        validate(message, Intent(goal="add", ordinal=2 if "second" in message else 1))


def test_live_journey_inventory():
    from collections import Counter

    from evals.browser_journeys import CASES

    assert len(set(map(tuple, CASES))) == 50
    assert Counter(row[0] for row in CASES) == dict.fromkeys(
        ["compare", "swap", "quote", "quantity", "position"], 10
    )


def test_comparison_during_swap_retains_original_line():
    from app.genie.dialogue import retain_selection

    pending = {"version": 3, "old_dish_id": "D0001"}
    ctx = {"replace": pending}
    retain_selection(ctx, Intent(goal="compare"))
    assert ctx.get("replace") == pending
    retain_selection(ctx, Intent(goal="browse", query="idli"))
    assert "replace" not in ctx


def test_swap_comparison_and_explicit_checkout(seeded, live_server, monkeypatch):
    import asyncio
    import json
    from uuid import uuid4

    import httpx
    from test_checkout import buyer

    from app.genie import chat
    from app.genie.provider import Attempts

    replies = {
        "Spicy food under 400": {
            "goal": "browse",
            "spice": "hot",
            "limit": 400,
            "comparator": "strict",
        },
        "Add the second one": {"goal": "add", "ordinal": 2},
        "Swap that for something milder": {
            "goal": "edit",
            "operation": "replace",
            "query": "Egg Biryani (Special)",
            "quantity": 1,
        },
        "Add the first one": {"goal": "add", "ordinal": 1},
    }

    async def propose(body):
        msg = body["messages"][1]["content"].split("\nCustomer request: ")[-1]
        return {
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {"content": json.dumps(replies[msg])},
                }
            ]
        }

    monkeypatch.setattr(chat, "provider", lambda *_: Attempts(propose))

    async def exercise():
        async with (
            live_server() as url,
            httpx.AsyncClient(
                base_url=url,
                headers=buyer(seeded, city="Hyderabad", budget=450, diet="eggetarian"),
                trust_env=False,
            ) as http,
        ):
            thread = str(uuid4())

            async def send(n, msg):
                r = await http.post(
                    "/api/chat",
                    json={
                        "thread": thread,
                        "turn_id": str(uuid4()),
                        "text": msg,
                        "reply_revision": n,
                        "expected_revision": n,
                    },
                )
                r.raise_for_status()
                return [
                    json.loads(frame[5:])
                    for frame in r.text.splitlines()
                    if frame.startswith("data:")
                ]

            shown = (await send(0, "Spicy food under 400"))[-1]["data"]["choices"]
            original = shown[1]
            await send(1, "Add the second one")
            before = (await http.get("/api/cart")).json()
            assert before["lines"][0]["dish_id"] == original["dish_id"]
            options = (await send(2, "Swap that for something milder"))[-1]["data"][
                "choices"
            ]
            assert all(
                item["spice_level"] < original["spice_level"] for item in options
            )
            pair = (await send(3, "Could you compare the first two for me?"))[-1][
                "data"
            ]
            assert pair["choices"] == options[:2]
            assert (await http.get("/api/cart")).json() == before
            review = await send(4, "Add the first one")
            assert review[-2]["event"] == "review_ready", review
            assert [line["dish_id"] for line in review[-2]["data"]["lines"]] == [
                options[0]["dish_id"]
            ]
            receipt = await send(5, "yes")
            assert receipt[-2]["data"]["status"] == "PLACED"
            assert receipt[-2]["data"]["total"] == options[0]["total"]

    asyncio.run(exercise())


def test_explicit_delta_wins_over_proposed_final_count():
    result = parse(
        "One more please",
        {"goal": "edit", "operation": "increase", "quantity": 2},
        context=CART,
    )
    assert result == Intent(goal="edit", operation="increase", quantity=1, focus=True)


def test_comparison_is_bound_to_the_visible_subset():
    from app.genie.context import conversation

    ctx = {"choices": DISPLAY["display"], "compared": 2}
    pair = conversation(ctx, "")
    third = conversation(ctx, "", "Please add the third one")
    assert pair["display"] == DISPLAY["display"][:2]
    assert third["display"] == DISPLAY["display"]
    assert (
        parse(
            "Which costs less?", {"goal": "compare", "sort": "cheapest"}, context=pair
        ).ordinal
        == 1
    )


@pytest.mark.parametrize(
    "message",
    ["my basket is full, put the first one aside", "put off the order for my cart"],
)
def test_put_requires_cart_destination(message):
    with pytest.raises(ValueError):
        validate(message, Intent(goal="add", ordinal=1 if "first" in message else None))


@pytest.mark.parametrize(
    "target", ["a milder option", "a less spicy choice", "something milder"]
)
def test_replacement_is_a_search_not_a_portion_count(target):
    raw = {"goal": "edit", "operation": "replace", "quantity": 1}
    result = parse(
        "Could you swap this one for " + target + "?", raw, raw, context=CART
    )
    assert (
        result.spice == "milder"
        and result.operation == "replace"
        and result.quantity is None
    )


def test_unrelated_label_never_chooses_the_only_cart_line():
    raw = {"goal": "edit", "operation": "replace", "query": "Egg Biryani (Special)"}
    result = parse("Swap my naan for something milder", raw, raw, context=CART)
    assert result.goal == "clarify"


@pytest.mark.parametrize(
    "message", ["Change this to two options", "Show me two other choices"]
)
def test_option_count_guard_survives_replacement_support(message):
    with pytest.raises(ValueError):
        validate(message, Intent(goal="edit", operation="set", quantity=2, focus=True))


def test_duplicate_labels_explain_how_to_disambiguate():
    from app.genie.dialogue import clarification

    choices = [
        {"dish_name": "Uttapam", "restaurant_name": place, "total": price}
        for place, price in [("Cafe A", 90), ("Cafe B", 120)]
    ]
    message = clarification({"choices": choices})
    assert all(
        word in message for word in ("1", "Cafe A", "2", "Cafe B", "90", "120", "?")
    )


def test_compare_actual_tradeoff():
    from app.genie.dialogue import compare_dishes

    choices = [
        {"dish_name": "Idli", "restaurant_name": "A", "total": 100, "eta_minutes": 20},
        {"dish_name": "Rice", "restaurant_name": "B", "total": 150, "eta_minutes": 15},
    ]
    text = compare_dishes(choices)
    assert "₹50" in text and "5 min" in text and "Idli" in text and "Rice" in text
    assert "₹100" in text and "₹150" in text
    choices[1].update(total=100, eta_minutes=20)
    assert "same" in compare_dishes(choices).lower()


def test_different_restaurant_keeps_food_and_updates_display(
    seeded, live_server, monkeypatch
):
    import asyncio
    import json
    from uuid import uuid4

    import httpx
    from test_checkout import buyer

    from app.genie import chat
    from app.genie.provider import Attempts

    async def fake(body):
        return {
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {"content": json.dumps({"goal": "other_restaurant"})},
                }
            ]
        }

    monkeypatch.setattr(chat, "provider", lambda *_: Attempts(fake))

    async def run():
        async with (
            live_server() as url,
            httpx.AsyncClient(
                base_url=url, headers=buyer(seeded, budget=350), trust_env=False
            ) as http,
        ):
            thread = str(uuid4())

            async def send(n, text, **extra):
                r = await http.post(
                    "/api/chat",
                    json={
                        "thread": thread,
                        "turn_id": str(uuid4()),
                        "expected_revision": n,
                        "reply_revision": n,
                        "text": text,
                        **extra,
                    },
                )
                r.raise_for_status()
                return [
                    json.loads(line[5:])
                    for line in r.text.splitlines()
                    if line.startswith("data:")
                ]

            first = (await send(0, "Dosa", browse="Dosa"))[-1]["data"]["choices"]
            old = {c["restaurant_id"] for c in first}
            assert len(old) == 1
            events = await send(1, "from a different resturant")
            assert 1 <= sum(e["event"] == "tool_started" for e in events) <= 8, events[
                -1
            ]
            other = events[-1]["data"]["choices"]
            assert len(other) == 3
            assert all(
                c["restaurant_id"] not in old
                and "dosa" in c["dish_name"].lower()
                and c["total"] <= 350
                for c in other
            )
            assert (await send(2, "all 3"))[-1]["data"]["choices"] == other
            assert not (await http.get("/api/cart")).json()["lines"]
            again = await send(3, "Any other places?")
            assert "no other" in again[-1]["data"].lower()
            assert not (await http.get("/api/cart")).json()["lines"]
            review = await send(4, "Add", selection=2, cart_version=0)
            assert review[-2]["data"]["lines"][0]["dish_id"] == other[1]["dish_id"]

    asyncio.run(run())


@pytest.mark.parametrize(
    "phrase, size, goal",
    [
        ("all 3", 3, "compare"),
        ("all three of them", 3, "compare"),
        ("both of those", 2, "compare"),
        ("all two options", 3, "clarify"),
        ("all four", 4, "compare"),
        ("all three", 2, "clarify"),
    ],
)
def test_group_reference_uses_display_size(phrase, size, goal):
    from app.genie.semantic import display_reference

    result = display_reference(phrase, [{"total": 10}] * size)
    assert (
        result
        and result.goal == goal
        and result.ordinal is None
        and result.quantity is None
    )


def test_ambiguous_refinement_gets_one_bounded_retry():
    result = parse(
        "Can I get these from somewhere else?",
        {"goal": "clarify"},
        {"goal": "other_restaurant"},
        context=DISPLAY,
    )
    assert result.goal == "other_restaurant"


@pytest.mark.parametrize(
    "message", ["What's sitting in my basket?", "Can I see my cart contents?"]
)
def test_current_cart_is_a_read_only_model_intent(message):
    assert parse(message, {"goal": "cart"}).goal == "cart"


@pytest.mark.parametrize(
    "old,message,new",
    [
        ("Peanut Chikki (Large)", "not chikki some cake", "cake"),
        ("Masala Dosa", "I'd like noodles, not dosa", "noodles"),
        ("Pav Bhaji", "pav bhaji nahi, idli dikhao", "idli"),
        ("Veg Hakka Noodles", "I don't want noodles, show me sushi under 300", "sushi"),
    ],
)
def test_change_search_target(old, message, new):
    proposal = {"goal": "browse", "query": new}
    parsed = parse(
        message, proposal, proposal, context={"display": [{"dish_name": old}]}
    )
    assert parsed.goal == "browse" and parsed.query == new
    if "300" in message:
        assert parsed.filters()["max_price"] == 299


def test_correction_keeps_exclusions_and_cannot_authorize_a_write():
    message = "not dosa, noodles without peanuts"
    proposal = {"goal": "browse", "query": "noodles"}
    assert parse(message, proposal, proposal, context=DISPLAY).exclusions == ["peanut"]
    for unsafe in (
        "not dosa, noodles without sesame",
        "not sesame, noodles",
        "not dosa, noodles without peanuts and sesame",
    ):
        with pytest.raises(ValueError):
            parse(unsafe, proposal, proposal, context=DISPLAY)
    with pytest.raises(ValueError):
        parse(
            "not dosa, add noodles",
            *[{"goal": "add", "query": "noodles"}] * 2,
            context=DISPLAY,
        )
