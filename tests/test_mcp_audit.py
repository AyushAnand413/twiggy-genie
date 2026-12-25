"""Independent MCP regressions, separate from the organizer's scored intents."""

import json

import pytest
from sqlalchemy import text
from test_checkout import buyer, scalar, tool
from wire import rpc

from app.core.security import digest


def test_nested_hints_and_safe_edit_recovery(client, seeded):
    h = buyer(seeded)
    for args, expected in [
        ({"constraints": {"max_eta_minutes": 0}}, "constraints.max_eta_minutes"),
        ({"preferences": {"min_spice": 6}}, "preferences.min_spice"),
        ({"operation": "replace"}, "old_dish_id"),
    ]:
        hint = rejected(
            client, h, "add_to_cart", "INVALID_ARGUMENT", dish_id="D0005", **args
        )
        assert expected in hint
    hint = rejected(
        client,
        h,
        "add_to_cart",
        "OVER_BUDGET",
        dish_id="D0005",
        constraints={"max_price": 285},
    )
    assert "search_restaurants" in hint


def test_text_only_preview_and_replay(client, seeded):
    h = buyer(seeded)
    ok(client, h, "add_to_cart", dish_id="D0005")
    review = tool(client, h, "preview_order")
    summary = review["content"][0]["text"]
    assert "Idli Sambar" in summary and "286" in summary and "55" in summary
    assert review["structuredContent"]["confirmation_id"] not in summary
    args = {
        "confirmation_id": review["structuredContent"]["confirmation_id"],
        "request_id": "lost",
    }
    oid = ok(client, h, "place_order", **args)["order_id"]
    ok(client, h, "cancel_order", order_id=oid)
    replay = tool(client, h, "place_order", **args)
    assert "track_order" in replay["content"][0]["text"]
    assert replay["structuredContent"]["replayed"] is True
    assert ok(client, h, "track_order", order_id=oid)["status"] == "CANCELLED"


def ok(client, h, name, **args):
    result = tool(client, h, name, **args)
    assert not result["isError"], result["content"][0]["text"]
    assert json.loads(result["content"][1]["text"]) == result["structuredContent"]
    return result["structuredContent"]


def rejected(client, h, name, code, **args):
    result = tool(client, h, name, **args)
    assert result["isError"] and result["content"][0]["text"] == code
    assert "structuredContent" not in result
    return result["content"][1]["text"]


def test_discovery_explains_consequential_calls(client, seeded):
    listing = rpc(client, buyer(seeded), "tools/list", {})["result"]["tools"]
    tools = {t["name"]: t for t in listing}
    for name, t in tools.items():
        assert t["inputSchema"]["additionalProperties"] is False
        assert t["annotations"]["readOnlyHint"] == (
            name in {"search_restaurants", "get_menu", "view_cart", "track_order"}
        )
    assert "constraints" in tools["add_to_cart"]["description"]
    assert "expected_version" in tools["add_to_cart"]["description"]
    assert "confirmation_id" in tools["preview_order"]["description"]
    assert "request_id" in tools["place_order"]["description"]
    assert "order_id" in tools["track_order"]["description"]
    assert "40" in tools["cancel_order"]["description"]


@pytest.mark.parametrize(
    "diet,allergens,reason",
    [
        ("eggetarian", [], None),
        ("veg", [], "DIET_CONFLICT"),
        ("eggetarian", ["egg"], "ALLERGEN_CONFLICT"),
        ("nonveg", ["egg"], "ALLERGEN_CONFLICT"),
    ],
)
def test_menu_matches_cart_policy(client, diet, allergens, reason):
    identity = client.post(
        "/api/eval/token", json={"city": "Delhi", "diet": diet, "allergens": allergens}
    ).json()
    h = {"Authorization": "Bearer " + identity["token"]}
    menu = ok(client, h, "get_menu", restaurant_id="R003")
    egg = next(d for d in menu["dishes"] if d["id"] == "D0056")
    if reason:
        assert not egg["eligible"] and reason in egg["reasons"]
        rejected(client, h, "add_to_cart", reason, dish_id=egg["id"])
        assert not ok(client, h, "view_cart")["lines"]
    else:
        assert egg["eligible"]
        assert ok(client, h, "add_to_cart", dish_id=egg["id"])["total"] == egg["price"]


@pytest.mark.parametrize("sort", ["cheapest", "fastest", "highest_rated"])
def test_shortlist_preserves_rank_after_selecting_families(client, seeded, sort):
    h = buyer(seeded, budget=500)
    args = {
        "restaurant_name": "Dosa Junction 97",
        "max_price": 399,
        "exclusions": ["dairy", "peanut"],
        "sort": sort,
    }
    result = ok(client, h, "search_restaurants", **args)
    ranked = [row["dish_id"] for row in result["matches"]]
    choices = result["choices"]
    assert len(choices) == 3 and len({row["dish_name"] for row in choices}) >= 2
    positions = [ranked.index(row["dish_id"]) for row in choices]
    assert positions == sorted(positions)
    assert client.get("/api/restaurants", params=args, headers=h).json() == result


def test_ambiguous_name_and_cursor_isolation(client, seeded):
    h = buyer(seeded)
    draft = ok(client, h, "add_to_cart", dish_id="D0005")
    result = ok(client, h, "search_restaurants", restaurant_name="Dosa Junction")
    assert result["status"] == "NEEDS_CLARIFICATION" and not result["choices"]
    assert len(result["restaurants"]) >= 2
    page = ok(client, h, "search_restaurants", page_size=1)
    cursor = page["next_cursor"]
    assert cursor
    rejected(
        client,
        buyer(seeded),
        "search_restaurants",
        "STALE_CURSOR",
        page_size=1,
        cursor=cursor,
    )
    rejected(
        client,
        h,
        "search_restaurants",
        "STALE_CURSOR",
        page_size=1,
        cursor=cursor,
        quantity=2,
    )
    assert ok(client, h, "view_cart") == draft


def test_jain_profile_does_not_lose_allergen_check(client):
    token = client.post(
        "/api/eval/token",
        json={"city": "Bengaluru", "diet": "jain", "allergens": ["peanut"]},
    ).json()["token"]
    h = {"Authorization": "Bearer " + token}
    rejected(client, h, "add_to_cart", "ALLERGEN_CONFLICT", dish_id="D2103")
    assert not ok(client, h, "view_cart")["lines"]


@pytest.mark.parametrize(
    "extra",
    [
        *[{"quantity": v} for v in [0, -1, 100, 10**30, False, 1.0, 1.5, "2", None]],
        {"price": 1},
        {"owner_id": "private-test-value"},
        {"approval": True},
        {"constraints": {"budget": 9999}},
        {"preferences": {"max_spice": 6}},
        {"operation": "replace"},
        {"operation": "remove", "quantity": 2},
        {"operation": "unknown"},
        {"expected_version": True},
    ],
)
def test_bad_edit_is_atomic(client, seeded, extra):
    h = buyer(seeded)
    before = ok(client, h, "add_to_cart", dish_id="D0005")
    message = rejected(
        client, h, "add_to_cart", "INVALID_ARGUMENT", dish_id="D0005", **extra
    )
    assert "private-test-value" not in message and "None" not in message
    assert ok(client, h, "view_cart") == before


@pytest.mark.parametrize(
    "dish,options,code",
    [
        ("D0301", {}, "CLOSED"),
        ("D0002", {}, "DIET_CONFLICT"),
        ("D0010", {"constraints": {"exclusions": ["peanut"]}}, "ALLERGEN_CONFLICT"),
        ("D0005", {"constraints": {"max_price": 285}}, "OVER_BUDGET"),
        ("D0005", {"constraints": {"max_eta_minutes": 54}}, "ETA_EXCEEDED"),
        ("D0005", {"preferences": {"min_spice": 3}}, "SPICE_MISMATCH"),
        ("D9999", {}, "NOT_FOUND"),
        ("D0005", {"operation": "set", "quantity": 2}, "VERSION_REQUIRED"),
    ],
)
def test_policy_denials(client, seeded, dish, options, code):
    h = buyer(seeded)
    before = ok(client, h, "view_cart")
    rejected(client, h, "add_to_cart", code, dish_id=dish, **options)
    assert ok(client, h, "view_cart") == before


def test_saved_constraints_survive_edits_and_failed_switch(client, seeded):
    h = buyer(seeded)
    first = ok(
        client,
        h,
        "add_to_cart",
        dish_id="D2114",
        constraints={"max_price": 544, "exclusions": ["peanut"]},
    )
    two = ok(
        client,
        h,
        "add_to_cart",
        dish_id="D2114",
        operation="set",
        quantity=2,
        expected_version=first["version"],
    )
    assert two["total"] == 544
    rejected(client, h, "add_to_cart", "OVER_BUDGET", dish_id="D2101")
    rejected(client, h, "add_to_cart", "ALLERGEN_CONFLICT", dish_id="D0010")
    assert ok(client, h, "view_cart") == two
    proposal = json.loads(
        rejected(client, h, "add_to_cart", "SWITCH_REQUIRED", dish_id="D0005")
    )["proposal"]
    switched = ok(
        client,
        h,
        "add_to_cart",
        dish_id="D0005",
        operation="switch",
        switch_restaurant=True,
        proposal_id=proposal["proposal_id"],
        expected_version=two["version"],
    )
    assert switched["constraints"] == first["constraints"] and switched["total"] == 286
    empty = ok(
        client,
        h,
        "add_to_cart",
        dish_id="D0005",
        operation="remove",
        expected_version=switched["version"],
    )
    assert empty["lines"] == [] and not empty["constraints"]["exclusions"]


def test_expired_foreign_missing_and_used_approval(client, seeded):
    h = buyer(seeded)
    cart = ok(client, h, "add_to_cart", dish_id="D0005")
    token = ok(client, h, "preview_order")["confirmation_id"]
    count = scalar(seeded, "SELECT count(*) FROM orders")
    rejected(client, h, "place_order", "INVALID_ARGUMENT")
    rejected(
        client,
        buyer(seeded),
        "place_order",
        "INVALID_CONFIRMATION",
        confirmation_id=token,
    )
    with seeded.begin() as db:
        db.execute(
            text("UPDATE reviews SET expires_at=clock_timestamp() WHERE digest=:d"),
            {"d": digest(token)},
        )
    message = rejected(client, h, "place_order", "EXPIRED", confirmation_id=token)
    assert "preview_order" in message and "approval" in message
    assert scalar(seeded, "SELECT count(*) FROM orders") == count
    assert ok(client, h, "view_cart") == cart
    new = ok(client, h, "preview_order")["confirmation_id"]
    ok(client, h, "place_order", confirmation_id=new)
    message = rejected(client, h, "place_order", "ALREADY_USED", confirmation_id=new)
    assert "request_id" in message and "preview_order" not in message
    assert scalar(seeded, "SELECT count(*) FROM orders") == count + 1


@pytest.mark.parametrize("quantity,total", [(5, 2000), (6, 2114)])
def test_high_value_checkout(client, seeded, quantity, total):
    h = buyer(seeded, "Pune")
    ok(client, h, "add_to_cart", dish_id="D0101", quantity=10)
    ok(client, h, "add_to_cart", dish_id="D0106", quantity=quantity)
    review = ok(client, h, "preview_order")
    count = scalar(seeded, "SELECT count(*) FROM orders")
    args = {"confirmation_id": review["confirmation_id"], "request_id": "first"}
    result = ok(client, h, "place_order", **args)
    if total > 2000:
        assert result["status"] == "SECOND_CONFIRMATION_REQUIRED"
        assert result["confirmation_id"] != args["confirmation_id"]
        assert ok(client, h, "place_order", **args) == result | {"replayed": True}
        assert scalar(seeded, "SELECT count(*) FROM orders") == count
        rejected(
            client,
            h,
            "place_order",
            "REQUEST_CONFLICT",
            confirmation_id=result["confirmation_id"],
            request_id="first",
        )
        args = {"confirmation_id": result["confirmation_id"], "request_id": "second"}
        result = ok(client, h, "place_order", **args)
    assert result["status"] == "PLACED" and result["total"] == total
    assert ok(client, h, "place_order", **args) == result | {"replayed": True}
    assert scalar(seeded, "SELECT count(*) FROM orders") == count + 1
