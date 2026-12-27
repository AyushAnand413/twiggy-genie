import asyncio
import json

import pytest

from app.genie.intent import Intent, ground_literals, interpret, validate
from app.genie.provider import Attempts


def extract(message, proposals, context=None):
    schemas = []

    async def send(body):
        schema = json.loads(body["messages"][0]["content"].splitlines()[-1])
        schemas.append(schema["title"])
        assert "place_order" not in str(schema)
        return {
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {"content": json.dumps(proposals[len(schemas) - 1])},
                }
            ]
        }

    value = asyncio.run(interpret(message, context or {}, Attempts(send)))
    return value, schemas


@pytest.mark.parametrize(
    "phrase", ["Show noodles cheapest first", "highest rated first", "fastest first"]
)
def test_sort_does_not_select(phrase):
    sort = "highest_rated" if "rated" in phrase else phrase.split()[-2]
    raw = Intent(goal="browse", ordinal=1, sort=sort)
    assert not validate(phrase, ground_literals(phrase, raw)).ordinal


def test_real_position_survives_sort():
    raw = Intent(goal="select", ordinal=2, sort="cheapest")
    assert validate("second cheapest", raw).ordinal == 2


def test_broad_heat_is_not_a_dish():
    result, schemas = extract(
        "Show something mild",
        [
            {
                "goal": "browse",
                "query": "something mild",
                "spice": "mild",
                "sort": "fastest",
            }
        ],
    )
    assert schemas == ["DiscoveryRequest"]
    assert result.filters() == {"max_spice": 2}


def test_named_dish_survives_heat():
    result, _ = extract(
        "show mild paneer", [{"goal": "browse", "query": "paneer", "spice": "mild"}]
    )
    assert result.filters() == {"query": "paneer", "max_spice": 2}


def test_selection_uses_display():
    result, schemas = extract(
        "add the first option",
        [{"goal": "add", "ordinal": 1}],
        {"display": [{"dish_name": "Roti"}]},
    )
    assert schemas == ["SelectionRequest"] and result.goal == "add"


def test_order_topic_change():
    result, schemas = extract(
        "Where is my order?", [{"goal": "track"}], {"cart": [{"name": "Rice"}]}
    )
    assert schemas == ["OrderRequest"] and result.goal == "track"


def test_recommendation_no_write():
    result, schemas = extract(
        "Recommend a meal for three under 900",
        [{"goal": "browse", "quantity": 3, "limit": 900, "comparator": "strict"}],
    )
    assert schemas == ["RecommendationRequest"]
    assert result.filters() == {"quantity": 3, "max_price": 899}


def test_fallback_after_unrelated_route():
    result, schemas = extract(
        "show my previous meal", [{"goal": "other"}, {"goal": "history"}]
    )
    assert len(schemas) == 2 and schemas[-1] == "Intent" and result.goal == "history"


def test_order_cannot_authorize_purchase():
    with pytest.raises(ValueError):
        extract("track my latest order", [{"goal": "place_order"}] * 2)


def test_extra_dish_cannot_be_silently_ignored():
    from app.genie.intent import ground_followup

    proposal = Intent(goal="add", ordinal=1)
    display = {"display": [{"dish_name": "Noodles"}]}
    assert ground_followup("add the first pizza", proposal, display).goal == "clarify"


def test_new_diner_requires_permission():
    result, schemas = extract(
        "My roommate is joining too",
        [{"goal": "clarify"}],
        {"cart": [{"name": "Soup", "quantity": 1}]},
    )
    assert result.goal == "clarify"
    assert schemas == ["RecommendationRequest"]


def test_clear_read_request_can_recover_from_unnecessary_clarification():
    result, schemas = extract(
        "Show uttapam", [{"goal": "clarify"}, {"goal": "browse", "query": "uttapam"}]
    )
    assert schemas == ["SimpleSearch", "Intent"]
    assert result.query == "uttapam"


def test_history_cannot_reveal_unrequested_order_status():
    result, schemas = extract(
        "Tell me my usual", [{"goal": "track"}, {"goal": "history"}]
    )
    assert result.goal == "history" and len(schemas) == 2


def test_group_request_preserves_explicit_number_when_model_omits_it():
    result, schemas = extract(
        "Suggest four servings below 800",
        [{"goal": "browse", "limit": 800, "comparator": "strict"}],
    )
    assert result.filters() == {"quantity": 4, "max_price": 799}
    assert schemas == ["RecommendationRequest"]
