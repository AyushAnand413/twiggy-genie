import asyncio

import pytest

from app.genie.intent import Intent, ground_literals, interpret, validate
from app.genie.semantic import displayed_selection


@pytest.mark.parametrize(
    "message",
    [
        "Masala Dosa",
        "please choose the masala dosa!",
        "Pick MASALA   DOSA large please",
    ],
)
def test_named_selection_uses_display_order(message):
    choices = [{"dish_name": "Dabeli"}, {"dish_name": "Masala Dosa (Large)"}]
    assert displayed_selection(message, choices) == Intent(goal="select", ordinal=2)


def test_named_selection_requires_a_unique_whole_name():
    choices = [{"dish_name": "Dosa (Regular)"}, {"dish_name": "Dosa (Large)"}]
    assert displayed_selection("select dosa", choices).goal == "clarify"
    assert displayed_selection("Dosa (Large)", choices).ordinal == 2
    assert displayed_selection("Dosa (Large)", choices * 2).goal == "clarify"
    for message in ["don't select dosa", "select dosa without milk", "select idli"]:
        assert displayed_selection(message, choices) is None


@pytest.mark.parametrize(
    "message,query,filters",
    [
        ("Kuch spicy suggest karo", "suggest", {"min_spice": 4}),
        (
            "Find something spicy below 400",
            "something spicy",
            {"min_spice": 4, "max_price": 399},
        ),
        ("मुझे शाकाहारी खाना चाहिए", "शाकाहारी खाना", {"veg_only": True}),
        ("Food without milk", "Food without milk", {"exclusions": ["dairy"]}),
        (
            "Show two vegetarian portions under 700",
            "two vegetarian portions under 700",
            {"quantity": 2, "veg_only": True, "max_price": 699},
        ),
        (
            "a vegetarian dinner without dairy under 350",
            "dinner",
            {"veg_only": True, "exclusions": ["dairy"], "max_price": 349},
        ),
        ("get me a light jain lunch", "jain lunch", {"veg_only": True}),
        (
            "jain food, gluten free",
            "jain food",
            {"veg_only": True, "exclusions": ["gluten"]},
        ),
        ("a dessert under 150", "dessert", {"cuisine": "Desserts", "max_price": 149}),
        ("show desserts", None, {"cuisine": "Desserts"}),
        (
            "Chinese food, I am allergic to soy",
            "Chinese food",
            {"cuisine": "Chinese", "exclusions": ["soy"]},
        ),
        ("show North Indian dishes", "North Indian", {"cuisine": "North Indian"}),
        (
            "show paneer without dairy",
            "paneer",
            {"query": "paneer", "exclusions": ["dairy"]},
        ),
        ("Find not spicy food", "food", {"max_spice": 2}),
        (
            "no peanuts, I am vegetarian",
            None,
            {"exclusions": ["peanut"], "veg_only": True},
        ),
        (
            "no peanuts, dairy and gluten",
            None,
            {"exclusions": ["peanut", "dairy", "gluten"]},
        ),
    ],
)
def test_discovery(message, query, filters):
    proposal = Intent(goal="browse", query=query)
    assert validate(message, ground_literals(message, proposal)).filters() == filters


@pytest.mark.parametrize(
    "message",
    [
        "no peanuts, mustard",
        "no milk or sesame",
        "no eggs and nuts",
        "without sesame",
        "no peanuts, I am allergic to mustard",
    ],
)
def test_no_dropped_exclusions(message):
    with pytest.raises(ValueError):
        validate(message, ground_literals(message, Intent(goal="browse")))


def test_one_hinglish():
    text = "ek dosa add kar do"
    result = validate(text, ground_literals(text, Intent(goal="add", query="dosa")))
    assert result.quantity == 1 and result.query == "dosa"


def test_existing_options_and_simple_exclusion_need_no_model():
    assert asyncio.run(
        interpret("Compare these", {"display": [{}, {}]}, None)
    ) == Intent(goal="compare")
    assert asyncio.run(interpret("No eggs for me", {}, None)).filters() == {
        "exclusions": ["egg"]
    }


@pytest.mark.parametrize(
    "query", ["veg plates", "plates", "veg servings", "servings", "veg portions"]
)
def test_serving_label_is_not_a_dish(query):
    text = f"Show two {query} below 700"
    result = validate(text, ground_literals(text, Intent(goal="browse", query=query)))
    assert result.filters() == {
        "quantity": 2,
        "max_price": 699,
        **({"veg_only": True} if "veg" in query else {}),
    }


@pytest.mark.parametrize(
    "word,key", [("अंडा", "egg"), ("दूध", "dairy"), ("doodh", "dairy")]
)
def test_hindi_exclusion(word, key):
    text = f"bina {word}"
    assert validate(text, ground_literals(text, Intent(goal="browse"))).exclusions == [
        key
    ]


def test_profile_change_required_for_jain_on_ordinary_veg(monkeypatch):
    from types import SimpleNamespace

    from app.genie import turn
    from app.genie.dialogue import Vault

    monkeypatch.setattr(turn, "metadata", lambda *_: {"revision": 1, "diet": "veg"})
    state = SimpleNamespace(context={}, revision=1, pending="")
    from uuid import uuid4

    from app.genie.state import Turn

    request = Turn(
        text="Please find Jain meals",
        thread=uuid4(),
        turn_id=uuid4(),
        expected_revision=0,
    )
    reply = asyncio.run(
        turn.run(
            None,
            SimpleNamespace(user_id="x"),
            request,
            state,
            None,
            None,
            Vault(),
            None,
        )
    )
    assert "profile diet to Jain" in reply


def test_applied_spice_is_not_a_dish_name():
    from app.genie.semantic import grounded_search

    text = "A hot vegetarian meal"
    intent = Intent(goal="browse", spice="hot", veg_only=True, query=text)
    assert grounded_search(text, intent, set()).query is None
    named = intent.model_copy(update={"query": "hot chocolate"})
    assert grounded_search("hot chocolate", named, set()).query == "hot chocolate"
