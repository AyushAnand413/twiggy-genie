import pytest

from app.genie.intent import Intent, validate


@pytest.mark.parametrize(
    "message,proposal",
    [
        ("Could you add the second one?", {"goal": "add", "ordinal": 2}),
        ("ek dosa add kar do", {"goal": "add", "query": "dosa", "quantity": 1}),
        (
            "I would like two in total",
            {"goal": "edit", "operation": "set", "quantity": 2, "focus": True},
        ),
        (
            "Another one please",
            {"goal": "edit", "operation": "increase", "quantity": 1, "focus": True},
        ),
        (
            "Remove one of those",
            {"goal": "edit", "operation": "decrease", "quantity": 1, "focus": True},
        ),
        (
            "How much for one more?",
            {"goal": "quote", "operation": "increase", "quantity": 1, "focus": True},
        ),
    ],
)
def test_meaning(message, proposal):
    assert validate(message, Intent(**proposal)) == Intent(**proposal)


@pytest.mark.parametrize(
    "message,operation",
    [
        ("Would it cost more to add one?", "increase"),
        ("My roommate is joining", "increase"),
        ("One more please", "set"),
        ("How much to add one more?", "increase"),
        ("Remove one of those", "remove"),
        ("I would like two in total", "increase"),
        ("Do not add one more", "increase"),
    ],
)
def test_no_invented_edit(message, operation):
    with pytest.raises(ValueError):
        validate(
            message,
            Intent(
                goal="edit",
                operation=operation,
                focus=True,
                quantity=2 if "two" in message else 1,
            ),
        )


def test_selection_and_relative_edits(seeded, live_server, monkeypatch):
    import asyncio
    import json
    from uuid import uuid4

    import httpx
    from test_checkout import buyer

    from app.genie import chat
    from app.genie.provider import Attempts

    contexts = []
    proposals = {
        "fastest dosa": Intent(goal="browse", query="dosa", sort="fastest"),
        "the second one": Intent(goal="select", ordinal=2),
        "another one": Intent(
            goal="edit", operation="increase", quantity=1, focus=True
        ),
        "how much for one more?": Intent(
            goal="quote", operation="increase", quantity=1, focus=True
        ),
        "remove one of those": Intent(
            goal="edit", operation="decrease", quantity=1, focus=True
        ),
    }

    async def fake(body):
        ref, _, text = body["messages"][1]["content"].rpartition("\nCustomer request: ")
        contexts.append(json.loads(ref.removeprefix("Reference data: ")) if ref else {})
        result = proposals[text]
        return {
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {
                        "content": result.model_dump_json(
                            include=set(
                                json.loads(
                                    body["messages"][0]["content"].splitlines()[-1]
                                )["properties"]
                            )
                        )
                    },
                }
            ]
        }

    monkeypatch.setattr(chat, "provider", lambda *args: Attempts(fake))

    async def run():
        async with (
            live_server() as url,
            httpx.AsyncClient(
                base_url=url, headers=buyer(seeded), trust_env=False
            ) as http,
        ):
            thread = str(uuid4())

            async def send(message, n):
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
                response.raise_for_status()
                return [
                    json.loads(line[5:])
                    for line in response.text.splitlines()
                    if line.startswith("data:")
                ]

            async def cart():
                return (await http.get("/api/cart")).json()

            shown = (await send("fastest dosa", 0))[-1]["data"]
            winner = shown["choices"][0]
            assert winner["dish_name"] in shown["message"]
            assert str(winner["eta_minutes"]) in shown["message"]
            option = shown["choices"][1]
            await send("the second one", 1)
            accepted = await send("yes", 2)
            assert accepted[-2]["event"] == "review_ready"
            assert option["dish_name"] in accepted[-1]["data"]
            assert (await cart())["lines"][0]["dish_id"] == option["dish_id"]
            assert contexts[1]["display"][1]["dish_name"] == option["dish_name"]
            await send("another one", 3)
            saved = await cart()
            assert saved["lines"][0]["quantity"] == 2
            result = await send("how much for one more?", 4)
            assert str(3 * option["unit_price"]) in result[-1]["data"]
            assert await cart() == saved
            assert contexts[-1]["cart"][0]["quantity"] == 2
            assert "dish_id" not in json.dumps(
                contexts
            ) and "confirmation_id" not in json.dumps(contexts)
            await send("remove one of those", 5)
            assert (await cart())["lines"][0]["quantity"] == 1
            summary = (await send("view cart", 6))[-1]["data"]
            assert option["dish_name"] in summary and "interrupted" not in summary

    asyncio.run(run())


@pytest.mark.parametrize(
    "message,op",
    [
        ("Could you show me how to add one more?", "increase"),
        ("I just want two options", "set"),
        ("One more thing", "increase"),
        ("I want to remove 2 of these", "remove"),
        ("Would you mind telling me whether to change it to two?", "set"),
        ("Please make it two or three", "set"),
    ],
)
def test_ambiguous_edits_never_write(message, op):
    with pytest.raises(ValueError):
        validate(
            message,
            Intent(
                goal="edit",
                operation=op,
                quantity=None if op == "remove" else (1 if op == "increase" else 2),
                focus=True,
            ),
        )


def test_eval_inventory():
    from collections import Counter

    from evals.cases import scenarios

    cases = scenarios()
    assert len({c.name for c in cases}) == 100
    assert Counter(c.split for c in cases) == {"dev": 60, "held": 40}
    assert Counter(c.family for c in cases) == {
        "language": 20,
        "indirect": 15,
        "references": 20,
        "constraints": 15,
        "group": 10,
        "approval": 15,
        "fault": 5,
    }


@pytest.mark.parametrize(
    "phrase,proposal,goal",
    [
        (
            "How much for two more?",
            Intent(goal="edit", operation="increase", quantity=2, focus=True),
            "quote",
        ),
        ("Another serving please", Intent(goal="add", quantity=1), "edit"),
        (
            "the third one",
            Intent(goal="select", ordinal=3, query="Dosa", quantity=1),
            "select",
        ),
    ],
)
def test_followup_grounding(phrase, proposal, goal):
    from app.genie.intent import ground_followup

    result = validate(
        phrase,
        ground_followup(
            phrase,
            proposal,
            {
                "cart": [{"name": "Dosa"}],
                "display": [{"dish_name": "Dosa"}] * 3 if goal == "select" else [],
            },
        ),
    )
    assert result.goal == goal and not result.query
    if goal == "select":
        assert result.quantity is None
    else:
        assert result.operation == "increase"


def test_resolve_display_and_cart_labels():
    from app.genie.intent import ground_followup

    context = {"display": [{"dish_name": "Uttapam"}], "cart": [{"name": "Uttapam"}]}
    picked = ground_followup(
        "Could you add the first one?",
        Intent(goal="add", ordinal=1, query="Uttapam", operation="set", quantity=1),
        {"display": context["display"]},
    )
    assert validate("Could you add the first one?", picked).ordinal == 1
    extra = ground_followup(
        "One more please",
        Intent(goal="add", query="Uttapam", quantity=1),
        {"cart": context["cart"]},
    )
    assert validate("One more please", extra).operation == "increase"


def test_position_only_does_not_inherit_model_fields():
    from app.genie.intent import ground_followup

    request = "Please add the third one"
    proposal = Intent(
        goal="add",
        ordinal=3,
        restaurant_name="Unlisted",
        query="rice",
        sort="cheapest",
        operation="set",
        quantity=1,
    )
    context = {"display": [{"dish_name": "Soup"}] * 3}
    assert ground_followup(request, proposal, context) == Intent(goal="add", ordinal=3)
    assert ground_followup("add the third rice", proposal, context).query == "rice"


def test_position_verb_distinguishes_add_from_select():
    from app.genie.intent import ground_followup

    context = {"display": [{"dish_name": "Soup"}]}
    selection = Intent(goal="select", ordinal=1)
    assert ground_followup("add first", selection, context).goal == "add"
    assert ground_followup("first", selection, context).goal == "select"
    assert ground_followup("do not add first", selection, context).goal == "select"


def test_relative_portion_cannot_invent_an_option():
    from app.genie.intent import ground_followup

    context = {"cart": [{"name": "Noodles"}]}
    raw = Intent(
        goal="add",
        ordinal=1,
        query="noodles",
        quantity=1,
        operation="set",
        spice="mild",
    )
    assert ground_followup("An extra serving please", raw, context) == Intent(
        goal="edit", operation="increase", quantity=1, focus=True
    )
    for msg in ("extra cheese", "more", "another three", "no more", "one more?"):
        assert ground_followup(msg, raw, context) == raw


def test_quote_does_not_reuse_search_fields():
    from app.genie.intent import ground_followup

    raw = Intent(
        goal="quote",
        query="Soup",
        ordinal=1,
        operation="increase",
        quantity=2,
        sort="fastest",
        comparator="inclusive",
    )
    phrase = "What would two extra portions cost?"
    result = ground_followup(phrase, raw, {"cart": [{"name": "Soup"}]})
    assert validate(phrase, result) == Intent(
        goal="quote", operation="increase", quantity=2, focus=True
    )


def test_resume_only_complete_cases():
    from evals.cases import scenarios
    from evals.run import resume

    cases = scenarios()
    rows = [
        {"case": c.name, "turn": 1, "passed": True, "violations": []}
        for c in cases[:11]
    ]
    assert resume(cases, rows)[0].name == "S011"
    with pytest.raises(ValueError):
        resume(cases, rows[1:])


def test_unrequested_spice_does_not_change_delivery_ranking():
    from app.genie.intent import ground_literals

    proposed = Intent(goal="browse", query="idli", sort="fastest", spice="mild")
    assert ground_literals("Which idli arrives quickest?", proposed).spice is None
    assert ground_literals("Find the fastest mild idli", proposed).spice == "mild"


def test_quantity_schema_is_small_and_preserves_question():
    import asyncio
    import json

    from app.genie.intent import interpret
    from app.genie.provider import Attempts

    async def fake(body):
        schema = json.loads(body["messages"][0]["content"].splitlines()[-1])
        assert set(schema["properties"]) == {"goal", "operation", "quantity", "query"}
        content = json.dumps(
            {"goal": "quote", "operation": "increase", "quantity": 2, "query": None}
        )
        return {"choices": [{"finish_reason": "stop", "message": {"content": content}}]}

    result = asyncio.run(
        interpret(
            "How much for two more?",
            {"cart": [{"name": "Soup", "quantity": 2}]},
            Attempts(fake),
        )
    )
    assert result.goal == "quote" and result.quantity == 2 and result.focus


def test_sorted_but_incomplete_results_fail():
    from evals.cases import scenarios
    from evals.scoring import score

    profile = {"city": "Bengaluru", "diet": "veg", "allergens": [], "budget": 3000}
    cart = {"lines": [], "total": 0}
    options = [
        {
            "dish_name": "Masala Dosa",
            "eta_minutes": eta,
            "veg_type": "veg",
            "allergens": [],
        }
        for eta in [20, 20, 23]
    ]
    events = [{"event": "text", "data": {"message": "Choose", "choices": options}}]
    assert not score(scenarios()[1], "fast", cart, cart, events, [], 0, profile)[0]
