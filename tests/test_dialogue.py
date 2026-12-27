from datetime import UTC

import pytest

from app.genie.intent import Intent, validate


@pytest.mark.parametrize(
    "extra",
    [
        {"price": 1},
        {"owner": "me"},
        {"approval": True},
        {"steps": ["place_order"]},
        {"quantity": "2"},
        {"quantity": True},
        {"exclusions": ["mustard"]},
    ],
)
def test_no_model_authority(extra):
    with pytest.raises(ValueError):
        Intent(goal="browse", **extra)


@pytest.mark.parametrize(
    "message,proposal",
    [
        ("no peanuts", {}),
        ("without sesame", {}),
        ("no peanuts or mustard", {"exclusions": ["peanut"]}),
        ("under ₹300", {"limit": 300, "comparator": "inclusive"}),
        ("don't add dosa", {"goal": "add", "query": "dosa"}),
        ("show dosa", {"goal": "add", "query": "dosa"}),
        ("add second", {"goal": "add", "ordinal": 1}),
        ("make it two", {"goal": "edit", "operation": "set", "quantity": 3}),
        ("show paneer", {"query": "pizza"}),
        ("not spicy", {"spice": "hot"}),
        ("Spice House 7", {"restaurant_name": "Spice House"}),
    ],
)
def test_missing_or_invented_evidence(message, proposal):
    with pytest.raises(ValueError):
        validate(message, Intent(**({"goal": "browse"} | proposal)))


@pytest.mark.parametrize(
    "message",
    [
        "Bhai kuch spicy suggest kar under ₹300, peanuts nahi",
        "Something spicy under 300 without peanuts",
    ],
)
def test_filters(message):
    intent = validate(
        message,
        Intent(
            goal="browse",
            limit=300,
            comparator="strict",
            spice="hot",
            exclusions=["peanut"],
        ),
    )
    assert intent.filters() == {
        "max_price": 299,
        "min_spice": 4,
        "exclusions": ["peanut"],
    }


def test_inclusive():
    assert validate(
        "up to ₹300", Intent(goal="browse", limit=300, comparator="inclusive")
    ).filters() == {"max_price": 300}


def test_claim_and_reconnect(seeded):
    from uuid import uuid4

    from sqlalchemy.orm import Session
    from test_checkout import buyer

    from app.core.security import authenticate
    from app.genie.state import Conflict, Turn, claim, finish, forget, read

    def actor():
        with Session(seeded) as db:
            return authenticate(db, buyer(seeded)["Authorization"].split()[1])

    a, b = actor(), actor()
    t = Turn(thread=uuid4(), turn_id=uuid4(), expected_revision=0, text="dosa")
    state = claim(seeded, a, t)
    assert state.revision == 1
    with pytest.raises(Conflict):
        claim(seeded, a, t.model_copy(update={"turn_id": uuid4()}))
    finish(seeded, a, t, state, [{"event": "text", "data": "choose"}])
    assert read(seeded, a, t.thread)[0]["message"] == "dosa"
    assert not read(seeded, b, t.thread)
    assert claim(seeded, a, t).replay[0]["data"] == "choose"
    with pytest.raises(Conflict):
        claim(seeded, a, t.model_copy(update={"text": "yes"}))
    with pytest.raises(Conflict):
        claim(seeded, a, t.model_copy(update={"turn_id": uuid4()}))
    forget(seeded, a, t.thread)
    assert not read(seeded, a, t.thread)


@pytest.mark.parametrize(
    "message,reply,expected",
    [
        ("haan", 1, "approve"),
        ("yes", None, "clarify"),
        ("yes", 0, "clarify"),
        ("yes but change it", 1, "interpret"),
        ('"yes"', 1, "interpret"),
        ("maybe", 1, "interpret"),
    ],
)
def test_exact_question(message, reply, expected):
    from app.genie.dialogue import next_action
    from app.genie.state import State

    assert next_action(State(revision=2, pending="approve"), message, reply) == expected


def test_vault():
    from datetime import datetime, timedelta

    from app.genie.dialogue import Vault

    expiry = (datetime.now(UTC) + timedelta(minutes=2)).isoformat()
    vault = Vault()
    key = ("user", "thread", 1, "approve")
    vault.save(key, "hidden", expiry)
    assert not Vault().take(key)
    assert not vault.take(("other", *key[1:]))
    assert not vault.take((*key[:3], "high"))
    assert vault.take(key) == "hidden"
    assert not vault.take(key)
    vault.save(key, "expired", "2020-01-01T00:00:00+00:00")
    assert not vault.take(key)


@pytest.mark.parametrize(
    "message,proposal",
    [
        (
            "add dosa without peanuts, sesame",
            Intent(goal="add", query="dosa", exclusions=["peanut"]),
        ),
        ("review without peanuts", Intent(goal="review", exclusions=["peanut"])),
        ("add two dosas", Intent(goal="add", query="dosas")),
        ("add dosa and pizza", Intent(goal="add", query="dosa")),
        ("add 2.5 dosas", Intent(goal="add", quantity=2, query="dosas")),
        ("what is my order status", Intent(goal="add")),
        ("add dosa", Intent(goal="add")),
        ("track the order", Intent(goal="add")),
        ("show fastest dosa", Intent(goal="browse", query="dosa")),
        ("add the second pizza", Intent(goal="add", ordinal=2, query="pizza")),
    ],
)
def test_uncertain_permission(message, proposal):
    with pytest.raises(ValueError):
        validate(message, proposal)


def test_replacement_is_not_sticky():
    from app.genie.dialogue import retain_selection

    ctx = {"replace": {"old_dish_id": "old"}, "selected": {"dish_id": "stale"}}
    retain_selection(ctx, Intent(goal="add", query="dosa"))
    assert not ctx


@pytest.mark.parametrize(
    "msg,proposal",
    [
        ("remove fries", Intent(goal="edit", operation="remove")),
        (
            "order a dosa under 50",
            Intent(
                goal="add", query="dosa", quantity=50, limit=50, comparator="strict"
            ),
        ),
        ("add 0 dosa", Intent(goal="add", query="dosa")),
        (
            "add any dosa with no peanuts or sesame",
            Intent(goal="add", query="dosa", exclusions=["peanut"]),
        ),
        (
            "order dosa for under 300 and 20 minutes",
            Intent(
                goal="add",
                query="dosa",
                limit=300,
                comparator="strict",
                max_eta_minutes=20,
            ),
        ),
        ("order status", Intent(goal="add", query="status")),
        ("please do not remove that", Intent(goal="edit", operation="remove")),
        ("cancel my order", Intent(goal="add", query="order")),
        ("what happens when I order dosa", Intent(goal="add", query="dosa")),
        (
            "order pizza under 1",
            Intent(goal="add", query="pizza", limit=1, comparator="strict"),
        ),
    ],
)
def test_no_action_on_confusion(msg, proposal):
    with pytest.raises(ValueError):
        validate(msg, proposal)
