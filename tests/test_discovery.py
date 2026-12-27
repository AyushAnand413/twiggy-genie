import asyncio

import pytest

from app.genie.intent import Intent, ground_literals, interpret, validate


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
    request = SimpleNamespace(
        text="Please find Jain meals", thread="x", reply_revision=None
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
