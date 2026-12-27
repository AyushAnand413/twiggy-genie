import asyncio
import json

import pytest

from app.genie.intent import Intent, ground_followup, ground_literals
from app.genie.provider import Attempts


@pytest.mark.parametrize(
    "text,delta",
    [
        ("How much for four?", "set"),
        ("What is the price of four extra?", "increase"),
        ("Cost for one fewer?", "decrease"),
    ],
)
def test_hypothetical_total(text, delta):
    proposal = Intent(
        goal="quote", operation="increase", quantity=1 if "one" in text else 4
    )
    assert (
        ground_followup(text, proposal, {"cart": [{"name": "Rice"}]}).operation == delta
    )


def test_context_question():
    from app.genie.dialogue import clarification

    msg = clarification({"cart": [{"quantity": 3, "name": "Idli"}]})
    assert "Idli" in msg and "3" in msg and "?" in msg


def test_tentative_edit_is_not_a_quote():
    action = ground_followup(
        "Maybe another serving",
        Intent(goal="quote", operation="increase", quantity=1),
        {"cart": [{"name": "Idli"}]},
    )
    assert action.goal == "clarify"


def test_search_separates_diet_and_dish():
    assert (
        ground_literals(
            "veg noodles", Intent(goal="browse", query="veg noodles", veg_only=True)
        ).query
        == "noodles"
    )
    assert (
        ground_literals(
            "non veg noodles", Intent(goal="browse", query="non veg noodles")
        ).query
        == "non veg noodles"
    )


def test_small_search_and_hindi():
    from app.genie.intent import NUMBERS, ORDINALS, interpret
    from app.genie.specialists import route

    schema = route("Show noodles", {}, NUMBERS, ORDINALS)
    assert len(schema.model_fields) <= 5

    async def fake(payload):
        return {
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {
                        "content": json.dumps({"goal": "browse", "query": query})
                    },
                }
            ]
        }

    for query, expected in [("पनीर", "paneer"), ("पनीर टिक्का", "paneer tikka")]:
        result = asyncio.run(interpret(query + " दिखाओ", {}, Attempts(fake)))
        assert result.filters()["query"] == expected
