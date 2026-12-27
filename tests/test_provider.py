import asyncio
import json

import pytest

from app.genie.intent import Intent, interpret, rank
from app.genie.provider import Attempts, Unavailable


def test_strict_request_and_retry():
    calls = []

    async def fake(body):
        calls.append(body)
        if len(calls) == 3:
            return {
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"content": '{"positions":[2,1]}'},
                    }
                ]
            }
        return {
            "choices": [
                {
                    "finish_reason": "length" if len(calls) == 1 else "stop",
                    "message": {
                        "content": Intent(goal="browse", query="dosa").model_dump_json()
                    },
                }
            ]
        }

    attempts = Attempts(fake)
    assert (
        asyncio.run(
            interpret(
                "show dosa",
                {"address": "private", "description": "danger", "recent": ["browse"]},
                attempts,
            )
        ).query
        == "dosa"
    )
    assert len(calls) == 2
    payload = calls[0]
    assert payload["model"] == "sarvam-105b" and payload["reasoning_effort"] == "medium"
    schema = json.loads(payload["messages"][0]["content"].splitlines()[-1])
    assert (
        payload["response_format"] == {"type": "json_object"}
        and schema["additionalProperties"] is False
    )
    assert not any(x in json.dumps(payload) for x in ("private", "danger"))
    options = [{"dish_name": "rice"}, {"dish_name": "dosa"}]
    assert asyncio.run(rank(options, attempts)) == options[::-1]
    with pytest.raises(Unavailable):
        asyncio.run(attempts.ask(Intent, "x", {}))
    assert len(calls) == 3


@pytest.mark.parametrize(
    "content",
    [
        '{"positions":[2,1],"claim":"organic"}',
        '{"positions":[1,3]}',
        '{"positions":[2,2]}',
        "bad",
    ],
)
def test_rank_falls_back(content):
    async def fake(body):
        return {"choices": [{"finish_reason": "stop", "message": {"content": content}}]}

    choices = [{"dish_name": "dosa"}, {"dish_name": "rice"}]
    assert asyncio.run(rank(choices, Attempts(fake))) == choices


def test_minimal_context():
    messages = []

    async def fake(payload):
        messages.append(
            json.loads(
                payload["messages"][1]["content"]
                .splitlines()[0]
                .removeprefix("Reference data: ")
            )
        )
        return {
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {"content": Intent(goal="browse").model_dump_json()},
                }
            ]
        }

    asyncio.run(
        interpret(
            "show more",
            {
                "recent": ["browse"] * 10 + ["bearer secret"],
                "focus": "address",
                "pending": "fake_id",
                "filters": {"max_price": 200, "description": "attack"},
            },
            Attempts(fake),
        )
    )
    assert messages[0] == {
        "recent": ["browse"] * 6,
        "filters": {"max_price": 200},
    }


def test_live_slot_inventions_are_corrected():
    calls = []

    async def fake(payload):
        calls.append(payload)
        proposal = (
            Intent(
                goal="add",
                query="pick any vegetarian meal under 400",
                restaurant_name="none",
                ordinal=1,
                operation="remove",
                max_eta_minutes=30,
                spice="hot",
            )
            if len(calls) == 1
            else Intent(
                goal="add", query="meal", veg_only=True, limit=400, comparator="strict"
            )
        )
        return {
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {"content": proposal.model_dump_json()},
                }
            ]
        }

    assert asyncio.run(
        interpret("pick any vegetarian meal under 400", {}, Attempts(fake))
    ).veg_only
    instructions = calls[0]["messages"][0]["content"]
    assert (
        "null" in instructions
        and "restaurant_name" in instructions
        and "ordinal" in instructions
    )
    assert calls[1]["messages"] != calls[0]["messages"]


def test_missing_amount_is_recovered_from_literal_only():
    async def fake(payload):
        result = Intent(goal="add", query="idli", veg_only=True)
        return {
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {"content": result.model_dump_json()},
                }
            ]
        }

    proposal = asyncio.run(
        interpret("Choose any vegetarian idli under 480", {}, Attempts(fake))
    )
    assert proposal.filters()["max_price"] == 479
    with pytest.raises(ValueError):
        asyncio.run(
            interpret(
                "Choose any vegetarian idli under 480 or under 320", {}, Attempts(fake)
            )
        )


def test_missing_dish_cannot_become_unrestricted_choice():
    async def fake(payload):
        return {
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {"content": Intent(goal="add").model_dump_json()},
                }
            ]
        }

    result = asyncio.run(
        interpret("choose any tomato soup under 280", {}, Attempts(fake))
    )
    assert result.query == "tomato soup"


@pytest.mark.parametrize(
    "msg,goal,expected",
    [
        (
            "Show highest rated uttapam",
            "browse",
            {"sort": "highest_rated", "query": "uttapam"},
        ),
        (
            "find quickest palak paneer",
            "browse",
            {"sort": "fastest", "query": "palak paneer"},
        ),
        ("show cheapest biryani", "browse", {"sort": "cheapest", "query": "biryani"}),
        ("add the third one", "add", {"ordinal": 3}),
        ("make it three", "edit", {"operation": "set", "quantity": 3}),
        ("make it 12", "edit", {"operation": "set", "quantity": 12}),
    ],
)
def test_omitted_literal_slots(msg, goal, expected):
    async def fake(payload):
        return {
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {"content": Intent(goal=goal).model_dump_json()},
                }
            ]
        }

    result = asyncio.run(interpret(msg, {}, Attempts(fake)))
    assert expected.items() <= result.model_dump().items()


@pytest.mark.parametrize(
    "msg,goal,expected",
    [
        (
            "Choose any veg uttapam below ₹450",
            "select",
            {"goal": "add", "query": "uttapam", "veg_only": True, "limit": 450},
        ),
        ("pick any mushroom soup", "browse", {"goal": "add", "query": "mushroom soup"}),
        ("make it four", "add", {"goal": "edit", "operation": "set", "quantity": 4}),
        (
            "set this to 5",
            "browse",
            {"goal": "edit", "operation": "set", "quantity": 5},
        ),
        ("show any dosa", "browse", {"goal": "browse"}),
    ],
)
def test_unambiguous_draft_commands(msg, goal, expected):
    async def fake(payload):
        return {
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {"content": Intent(goal=goal).model_dump_json()},
                }
            ]
        }

    result = asyncio.run(interpret(msg, {}, Attempts(fake)))
    assert expected.items() <= result.model_dump().items()


def test_advisory_clarification_cannot_cancel_explicit_delegation():
    from app.genie.intent import ground_literals, validate

    request = "Choose any dal below 350"
    proposed = Intent(
        goal="select", steps=["clarify"], limit=350, comparator="inclusive"
    )
    action = validate(request, ground_literals(request, proposed))
    assert (
        action.goal == "add"
        and action.query == "dal"
        and action.filters()["max_price"] == 349
    )
    assert "clarify" not in action.steps
    assert "clarify" in ground_literals("choose something", proposed).steps


@pytest.mark.parametrize(
    "msg",
    [
        "kuch teekha suggest karo under ₹410, soy nahi",
        "recommend a spicy meal below 410 without soy",
    ],
)
def test_recommendation_recovers_explicit_filters(msg):
    async def fake(payload):
        return {
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {"content": Intent(goal="add").model_dump_json()},
                }
            ]
        }

    result = asyncio.run(interpret(msg, {}, Attempts(fake)))
    assert result.goal == "browse"
    assert result.filters() == {"max_price": 409, "min_spice": 4, "exclusions": ["soy"]}


def test_truncation_diagnostics_and_bound():
    calls = []

    async def truncated(payload):
        calls.append(payload["max_tokens"])
        return {
            "choices": [
                {"finish_reason": "length", "message": {"content": '{"goal":"add"}'}}
            ]
        }

    attempts = Attempts(truncated)
    with pytest.raises(ValueError, match="length"):
        asyncio.run(interpret("add a dosa", {}, attempts))
    assert calls == [2048, 2048]
    assert attempts.finish_reason == "length"


def test_unknown_finish_reason_is_sanitized():
    async def fake(payload):
        return {"choices": [{"finish_reason": "private data"}]}

    attempts = Attempts(fake)
    with pytest.raises(ValueError, match="other"):
        asyncio.run(attempts.ask(Intent, "", {}))
    assert attempts.finish_reason == "other"


def test_pilot_failure_preserves_transport_cause_without_sensitive_text():
    import httpx

    from evals.run import failure_kind

    for cause in (httpx.ReadTimeout, httpx.ConnectError, TimeoutError):
        exc = ValueError("Invalid provider response")
        exc.__cause__ = cause("private request details")
        assert failure_kind(exc) == cause.__name__
    assert failure_kind(ValueError("private")) == "ValueError"


def test_length_evidence_is_per_call_and_redacted():
    async def send(payload):
        return {
            "id": "20261226_39cb0206-f44c-41cd-913e-57712a77982d",
            "choices": [
                {
                    "finish_reason": "length",
                    "message": {
                        "content": '{"query":"secret"}' + " " * 100,
                        "reasoning_content": "private",
                    },
                }
            ],
            "usage": {
                "completion_tokens": 2048,
                "completion_tokens_details": {"reasoning_tokens": 0},
            },
        }

    attempts = Attempts(send)
    with pytest.raises(ValueError):
        asyncio.run(attempts.ask(Intent, "", {}))
    evidence = attempts.truncation
    assert evidence["trailing_space"] == 100 and evidence["json_complete"]
    assert evidence["reasoning_tokens"] == 0 and evidence["completion_tokens"] == 2048
    assert evidence["id"].startswith("20261226_")
    assert "secret" not in str(evidence) and "private" not in str(evidence)

    async def ok(payload):
        return {
            "choices": [
                {"finish_reason": "stop", "message": {"content": '{"goal":"browse"}'}}
            ]
        }

    attempts.send = ok
    asyncio.run(attempts.ask(Intent, "", {}))
    assert attempts.truncation is None
