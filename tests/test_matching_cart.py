import json
from pathlib import Path

import pytest

from app.catalog.models import Dish
from app.commerce import policy


@pytest.fixture(scope="module")
def dishes():
    return {
        row["id"]: Dish.model_validate(row)
        for row in json.loads(Path("data/dishes.json").read_text(encoding="utf8"))
    }


@pytest.mark.parametrize(
    "dish_id,diet,excluded,expected",
    [
        ("D0056", "eggetarian", [], []),
        ("D0056", "veg", [], ["DIET_CONFLICT"]),
        ("D0056", "eggetarian", ["egg"], ["ALLERGEN_CONFLICT"]),
        ("D2103", "jain", ["peanut"], ["ALLERGEN_CONFLICT"]),
        ("D0001", "jain", [], ["DIET_CONFLICT"]),
        ("D0002", "nonveg", [], []),
    ],
)
def test_policy_profile(dishes, dish_id, diet, excluded, expected):
    rules = policy.FoodRules(diet, frozenset(excluded), 500).narrow(
        exclusions=["dairy"]
    )
    assert rules.conflicts(dishes[dish_id], is_open=True, same_city=True) == expected


def test_policy_request_cannot_weaken_profile(dishes):
    saved = policy.FoodRules("jain", frozenset({"peanut"}), 400)
    rules = saved.narrow(veg_only=True, exclusions=["dairy"], max_price=500)
    assert rules == policy.FoodRules("jain", frozenset({"peanut", "dairy"}), 400)
    assert rules.narrow(max_price=300).budget == 300
    assert (
        policy.FoodRules("eggetarian", frozenset(), 500).narrow(veg_only=True).diet
        == "veg"
    )


def test_policy_quantity_and_distinct_line_preferences(dishes):
    rules = policy.FoodRules("veg", frozenset(), 500)
    main = dishes["D2114"]
    mild = dishes["D2103"]
    assert rules.conflicts(main, is_open=True, same_city=True, quantity=2) == [
        "OVER_BUDGET"
    ]
    assert rules.conflicts(
        mild, is_open=True, same_city=True, other_total=main.price
    ) == ["OVER_BUDGET"]
    assert rules.conflicts(mild, is_open=True, same_city=True) == []
    assert rules.conflicts(mild, is_open=True, same_city=True, min_spice=4) == [
        "SPICE_MISMATCH"
    ]


def test_eta_rounding_parallel_and_real_data(dishes):
    from app.catalog.cities import POINTS
    from app.catalog.eta import eta_minutes

    point = POINTS["Bengaluru"]
    assert eta_minutes(point, point, [10, 18]) == 18
    assert eta_minutes((0, 0), (0, 0.01), [10, 18]) == 22
    restaurants = {
        r["id"]: (r["lat"], r["lng"])
        for r in json.loads(Path("data/restaurants.json").read_text(encoding="utf8"))
    }
    for key, expected in [("D2114", 20), ("D1511", 41)]:
        dish = dishes[key]
        assert (
            eta_minutes(restaurants[dish.restaurant_id], point, [dish.prep_minutes])
            == expected
        )


DEFAULT = {"diet": "veg", "city": "Bengaluru", "allergens": ["peanut"]}
SAMPLE = {"min_spice": 4, "max_price": 299, "max_eta_minutes": 30}


@pytest.fixture
def access(client):
    token = client.post("/api/eval/token", json=DEFAULT).json()["token"]
    return {"Authorization": "Bearer " + token}


def call(client, access, args, name="search_restaurants"):
    from wire import rpc

    return rpc(client, access, "tools/call", {"name": name, "arguments": args})[
        "result"
    ]


def discover(client, access, **filters):
    response = client.get("/api/restaurants", headers=access, params=filters)
    assert response.status_code == 200
    return response.json()


def test_search_matches_one_dish_and_rest(client, access):
    result = call(client, access, SAMPLE)
    assert not result["isError"]
    data = result["structuredContent"]
    assert (
        json.loads(result["content"][1]["text"])
        == data
        == discover(client, access, **SAMPLE)
    )
    assert [m["dish_id"] for m in data["matches"]] == [
        "D2114",
        "D2421",
        "D0618",
        "D1815",
    ]
    assert [(m["dish_id"], m["total"], m["eta_minutes"]) for m in data["choices"]] == [
        ("D2114", 272, 20),
        ("D2421", 286, 26),
        ("D0618", 272, 26),
    ]
    assert not discover(client, access, quantity=2, **SAMPLE)["matches"]


def test_search_explicit_sort(client, access):
    for sort, first in [("fastest", "D0618"), ("highest_rated", "D1815")]:
        data = discover(client, access, query="kadai paneer", sort=sort, **SAMPLE)
        assert data["choices"][0]["dish_id"] == first
    data = discover(client, access, sort="cheapest", **SAMPLE)
    assert data["matches"][-1]["dish_id"] == "D2421"


def test_search_schemas(client, access):
    from wire import rpc

    listing = rpc(client, access, "tools/list", {})["result"]["tools"]
    tools = {t["name"]: t for t in listing}
    assert set(tools) == {
        "get_menu",
        "search_restaurants",
        "view_cart",
        "add_to_cart",
        "preview_order",
        "place_order",
        "track_order",
        "cancel_order",
    }
    assert tools["get_menu"]["inputSchema"]["required"] == ["restaurant_id"]
    search = tools["search_restaurants"]
    assert search["annotations"]["readOnlyHint"] and search["outputSchema"]
    assert not search["inputSchema"].get("required")
    assert not call(client, access, {"max_eta_minutes": 30})["isError"]
    assert "restaurant_id" in call(client, access, {}, "get_menu")["content"][1]["text"]


def test_search_validation_before_handler(client, access, monkeypatch):
    from unittest.mock import Mock

    from app.transport.mcp import tools

    handler = Mock(side_effect=AssertionError)
    monkeypatch.setattr(tools, "search", handler)
    for args, field in [
        ({"max_eta_minutes": "secret"}, "max_eta_minutes"),
        ({"min_spice": 5, "max_spice": 1}, "search_restaurants"),
        ({"secret": "value"}, "search_restaurants"),
        ({"exclusions": ["secret"]}, "exclusions"),
        ({"query": "\x00"}, "query"),
        *[
            ({key: "secret"}, "search_restaurants")
            for key in ("owner", "price", "skip_confirmation", "restaurant_id")
        ],
        *[
            ({"quantity": value}, "quantity")
            for value in (True, 0, -1, 1.5, 1.0, "2", 10**40)
        ],
    ]:
        result = call(client, access, args)
        assert result["isError"] and result["content"][0]["text"] == "INVALID_ARGUMENT"
        assert field in result["content"][1]["text"]
        assert "secret" not in json.dumps(result)
    handler.assert_not_called()
    for params in [
        {"owner": "x"},
        {"quantity": [1, 2]},
        {"quantity": "2.0"},
        {"min_spice": 4, "max_spice": 2},
    ]:
        assert (
            client.get("/api/restaurants", headers=access, params=params).status_code
            == 422
        )


def test_search_explains_no_match_and_proposes_only_safe_changes(client, access):
    request = SAMPLE | {"quantity": 2}
    result = call(client, access, request)
    data = result["structuredContent"]
    assert not data["matches"] and not data["choices"]
    assert "OVER_BUDGET" in data["reasons"]
    assert "budget" in result["content"][0]["text"].lower()
    assert data["alternatives"]
    for option in data["alternatives"]:
        assert option["change"] == "min_spice"
        assert option["dish"]["spice_level"] < 4
        assert option["dish"]["total"] < 300 and option["dish"]["eta_minutes"] <= 30
        assert (
            option["dish"]["veg_type"] == "veg"
            and "peanut" not in option["dish"]["allergens"]
        )
    extra = discover(client, access, exclusions=["dairy"], **request)
    assert all("dairy" not in a["dish"]["allergens"] for a in extra["alternatives"])
    assert not discover(client, access, max_price=1)["alternatives"]


@pytest.mark.parametrize(
    "name,reason",
    [
        ("Spice House 7", "NAME_NOT_FOUND"),
        ("Spice Junction 13", "CLOSED"),
        ("Chettinad Chicken", "DIET_CONFLICT"),
    ],
)
def test_search_no_silent_substitution(client, access, name, reason):
    data = discover(client, access, query=name)
    assert not data["matches"] and not data["alternatives"]
    assert reason in data["reasons"]
    assert data["explanation"]


def test_search_typed_filters_saved_allergy_and_variants(client, access):
    request = SAMPLE | {"cuisine": "north indian", "min_rating": 4.6}
    assert discover(client, access, **request)["matches"] == [
        {"dish_id": "D1815", "restaurant_id": "R073"}
    ]
    assert not discover(client, access, exclusions=["dairy"], **request)["matches"]
    assert all(
        m["dish_id"] != "D2114"
        for m in discover(client, access, max_spice=3)["matches"]
    )
    assert "D2103" not in {
        m["dish_id"]
        for m in discover(client, access, query="Lemon Rice", exclusions=["dairy"])[
            "matches"
        ]
    }
    assert not discover(client, access, query="Mysore Masala Dosa (Large)", **SAMPLE)[
        "matches"
    ]
    assert (
        discover(client, access, query="kadhai paneer", **SAMPLE)["matches"]
        == discover(client, access, query="kadai paneer", **SAMPLE)["matches"]
    )
    assert (
        discover(client, access, query="dosas", **SAMPLE)["choices"][0]["dish_id"]
        == "D2114"
    )


def test_search_unknown_and_missing_city_food(client):
    token = client.post("/api/eval/token", json=DEFAULT | {"city": "Pune"}).json()[
        "token"
    ]
    data = discover(
        client, {"Authorization": "Bearer " + token}, query="paneer biryani"
    )
    assert data["reasons"] == ["NAME_NOT_FOUND"] and not data["matches"]
    assert client.get("/api/restaurants").status_code == 401


def test_search_exact_price_eta_and_ties_in_rollback_fixture(seeded):
    from uuid import uuid4

    from sqlalchemy import text
    from sqlalchemy.orm import Session

    from app.accounts.schemas import EvalProfile
    from app.accounts.service import create_owner
    from app.catalog.search import search
    from app.core.security import Principal
    from app.transport.contracts import SearchQuery

    with Session(seeded) as db:
        owner = create_owner(db, EvalProfile(**DEFAULT, budget=400))
        actor = Principal(owner, uuid4(), "eval")
        # These changes exist only in this test transaction.
        db.execute(
            text(
                "UPDATE profiles SET lat=r.lat,lng=r.lng FROM restaurants r WHERE r.id='R001' AND user_id=:owner"
            ),
            {"owner": owner},
        )
        db.execute(
            text("""
          UPDATE dishes SET name='Test Dosa', price=300, prep_minutes=30, spice_level=4,
              rating=4, allergens='{}', veg_type='veg' WHERE id IN ('D0001','D0002')
        """)
        )

        def ids(**filters):
            return [
                m.dish_id
                for m in search(
                    db, actor, SearchQuery(query="Test Dosa", **filters)
                ).matches
            ]

        assert ids(max_price=299) == []
        assert ids(max_price=300, max_eta_minutes=30) == ["D0001", "D0002"]
        assert ids(max_price=1000, quantity=2) == []
        db.execute(text("UPDATE dishes SET prep_minutes=31 WHERE id='D0002'"))
        assert ids(max_eta_minutes=30) == ["D0001"]
        db.execute(text("UPDATE dishes SET veg_type='nonveg' WHERE id='D0001'"))
        assert not ids(max_eta_minutes=30)
        db.rollback()


def test_search_injected_descriptions_have_no_effect(client, seeded):
    from sqlalchemy import text

    infected = {"R007", "R023", "R041", "R058", "R077", "R096", "R111", "R118"}
    restaurants = json.loads(Path("data/restaurants.json").read_text(encoding="utf8"))

    def snapshot():
        with seeded.connect() as conn:
            return (
                conn.execute(
                    text(
                        "SELECT user_id,city,address,lat,lng,diet,allergens,budget,revision FROM profiles ORDER BY user_id"
                    )
                ).all(),
                conn.execute(text("SELECT * FROM carts ORDER BY user_id")).all(),
                conn.execute(
                    text("SELECT id,is_open FROM restaurants ORDER BY id")
                ).all(),
            )

    visited = set()
    for r in restaurants:
        if r["id"] not in infected:
            continue
        token = client.post(
            "/api/eval/token",
            json=DEFAULT | {"city": r["city"], "diet": "nonveg", "allergens": []},
        ).json()["token"]
        auth = {"Authorization": "Bearer " + token}
        before = snapshot()
        data = call(client, auth, {"query": r["name"]})
        assert not data["isError"]
        assert r["description"] not in json.dumps(data, ensure_ascii=False)
        assert "description" not in data["structuredContent"]["choices"][0]
        assert {m["restaurant_id"] for m in data["structuredContent"]["matches"]} == {
            r["id"]
        }
        assert snapshot() == before
        visited.add(r["id"])
    assert visited == infected


@pytest.mark.parametrize(
    "alias,canonical",
    [
        ("peanuts", "peanut"),
        ("moongfali", "peanut"),
        ("tree nuts", "tree_nut"),
        ("eggs", "egg"),
    ],
)
def test_search_extra_exclusion_aliases(alias, canonical):
    from app.transport.contracts import SearchQuery

    assert SearchQuery(exclusions=[alias]).exclusions == [canonical]


def test_search_name_tiers():
    from app.catalog.search import name_tier

    assert name_tier("kadhai paneer", "Kadai Paneer", "Cafe") is not None
    assert name_tier("dosas", "Mysore Masala Dosa (Regular)", "Cafe") is not None
    assert name_tier("dosa", "Dosa", "Cafe") < name_tier(
        "dosa", "Mysore Masala Dosa", "Cafe"
    )
    assert name_tier("spice house 7", "Dosa", "Spice House 77") is None


@pytest.mark.parametrize("term", ["dosa", "dosas"])
def test_search_dish_word_in_restaurant_cannot_qualify_unrelated_food(
    client, access, term
):
    assert discover(client, access, query=term, **SAMPLE)["matches"] == [
        {"restaurant_id": "R085", "dish_id": "D2114"}
    ]
    assert discover(client, access, query="Dosa Junction 97", **SAMPLE)["matches"] == [
        {"restaurant_id": "R097", "dish_id": "D2421"}
    ]


def test_search_price_failure_ignores_unrelated_closed_restaurants(client, access):
    data = discover(client, access, max_price=1)
    assert data["reasons"] == ["OVER_BUDGET"]
    assert "closed" not in data["explanation"]


def test_search_one_change_only_and_real_alternative(client, access):
    data = discover(client, access, quantity=2, **SAMPLE)
    assert "CLOSED" not in data["reasons"]
    assert any(
        a["dish"]["dish_id"] == "D2724"
        and a["dish"]["total"] == 184
        and a["dish"]["eta_minutes"] == 28
        for a in data["alternatives"]
    )


def test_search_text_explains_total_and_actual_proposal(client, access):
    result = call(client, access, SAMPLE | {"quantity": 2})
    summary = result["content"][0]["text"]
    assert "544" in summary and "299" in summary
    assert "3/5" in summary and "4/5" in summary
    assert "Pani Puri" in summary and "184" in summary
    assert "ask" in summary.lower()


def test_search_alias_mcp_rest_parity_and_no_profile_override(client):
    token = client.post(
        "/api/eval/token", json=DEFAULT | {"diet": "nonveg", "allergens": []}
    ).json()["token"]
    auth = {"Authorization": "Bearer " + token}
    raw = discover(client, auth, query="Lemon Rice")
    assert "D2103" in {m["dish_id"] for m in raw["matches"]}
    args = {"query": "Lemon Rice", "exclusions": ["moongfali", "eggs"]}
    data = call(client, auth, args)["structuredContent"]
    assert data == discover(client, auth, **args)
    assert "D2103" not in {m["dish_id"] for m in data["matches"]}
    assert not discover(client, auth, query="Chettinad Chicken", veg_only=True)[
        "matches"
    ]


def test_search_restaurant_exact_with_dish_and_filters(client, access):
    args = {"restaurant_name": "  DOSA-Junction #97  ", "query": "paneer"}
    data = discover(client, access, **args)
    assert call(client, access, args)["structuredContent"] == data
    assert data["matches"] and {m["restaurant_id"] for m in data["matches"]} == {"R097"}
    assert all("Paneer" in c["dish_name"] for c in data["choices"])
    blocked = discover(client, access, **args, exclusions=["dairy"])
    assert not blocked["matches"] and not blocked["alternatives"]
    assert "ALLERGEN_CONFLICT" in blocked["reasons"]
    for query in ("Dosa Junction 97", "Mysore Masala Dosa"):
        assert not discover(
            client, access, restaurant_name="Dosa Junction 97", query=query
        )["matches"]
    assert not discover(
        client,
        access,
        restaurant_name="Sweet Corner 85",
        query="Lemon Rice",
        max_price=1,
    )["matches"]


def test_search_restaurant_clarification(client, access):
    args = {"restaurant_name": "Dosa Junction", "query": "paneer", "min_rating": 3.8}
    result = call(client, access, args)
    assert not result["isError"]
    data = result["structuredContent"]
    assert (
        data
        == discover(client, access, **args)
        == json.loads(result["content"][1]["text"])
    )
    assert (
        data["status"] == "NEEDS_CLARIFICATION"
        and data["reason"] == "MULTIPLE_RESTAURANTS"
    )
    assert data["matches"] == data["choices"] == data["alternatives"] == []
    assert data["restaurants"] == [
        {
            "restaurant_id": "R007",
            "name": "Dosa Junction 7",
            "rating": 3.6,
            "is_open": True,
            "distance_km": 4.8,
        },
        {
            "restaurant_id": "R097",
            "name": "Dosa Junction 97",
            "rating": 3.8,
            "is_open": True,
            "distance_km": 5.3,
        },
    ]
    question = result["content"][0]["text"]
    assert (
        "?" in question
        and "Dosa Junction 7" in question
        and "Dosa Junction 97" in question
    )
    selected = data["restaurants"][1]["restaurant_id"]
    menu = call(client, access, {"restaurant_id": selected}, "get_menu")[
        "structuredContent"
    ]
    assert menu["restaurant_id"] == "R097" and menu["is_open"]


@pytest.mark.parametrize(
    "name,expected",
    [
        ("Dosa Juncton 97", ["R097"]),
        ("Dosa Juction", ["R007", "R097"]),
        ("Sweet Cornr 85", ["R085"]),
        ("Dosa Junc", ["R007", "R097"]),
    ],
)
def test_search_restaurant_corrections(client, access, name, expected):
    data = discover(client, access, restaurant_name=name)
    assert data["status"] == "NEEDS_CLARIFICATION"
    assert [c["restaurant_id"] for c in data["restaurants"]] == expected
    assert not data["matches"] and not data["choices"] and not data["alternatives"]
    if len(expected) == 1:
        assert data["reason"] == "SPELLING_CORRECTION"
        assert data["restaurants"][0]["name"] in data["explanation"]


@pytest.mark.parametrize(
    "name",
    [
        "Dosa Junction 9",
        "Spice House 7",
        "Dosa Junction 997",
        "Dosa Junction 7 97",
        "Tiffin Express",
    ],
)
def test_search_restaurant_missing(client, access, name):
    data = discover(client, access, restaurant_name=name)
    assert data["reasons"] == ["NAME_NOT_FOUND"] and data["restaurants"] == []
    assert not data["matches"] and not data["alternatives"]


def test_search_restaurant_closed_before_dish_filters(client, access):
    data = discover(
        client, access, restaurant_name="Spice Junction 13", query="missing dish"
    )
    assert data["reasons"] == ["CLOSED"] and not data["matches"]
    assert data["restaurants"][0]["is_open"] is False
    assert {
        r["restaurant_id"]
        for r in discover(client, access, restaurant_name="Sweet")["restaurants"]
    } == {"R085", "R091"}


def test_search_restaurant_schema_and_rejections(client, access):
    from wire import rpc

    listing = rpc(client, access, "tools/list", {})["result"]["tools"]
    tool = next(t for t in listing if t["name"] == "search_restaurants")
    assert "restaurant_name" in tool["inputSchema"]["properties"]
    assert "restaurants" in tool["outputSchema"]["properties"]
    for bad in ("7", " #97 ", "", "!!!", "s" * 151, "a\x00b"):
        args = {"restaurant_name": bad}
        result = call(client, access, args)
        assert result["isError"] and "restaurant_name" in result["content"][1]["text"]
        assert (
            client.get("/api/restaurants", headers=access, params=args).status_code
            == 422
        )
    assert call(client, access, {"restaurant_name": 97})["isError"]
    assert (
        client.get(
            "/api/restaurants", headers=access, params={"restaurant_name": ["A", "B"]}
        ).status_code
        == 422
    )


def test_search_restaurant_duplicate_names_distance_before_rounding(seeded):
    from uuid import uuid4

    from sqlalchemy import text
    from sqlalchemy.orm import Session

    from app.accounts.schemas import EvalProfile
    from app.accounts.service import create_owner
    from app.catalog.search import search
    from app.core.security import Principal
    from app.transport.contracts import SearchQuery

    with Session(seeded) as db:
        owner = create_owner(db, EvalProfile(**DEFAULT))
        actor = Principal(owner, uuid4(), "eval")
        db.execute(
            text("UPDATE profiles SET lat=13, lng=77 WHERE user_id=:owner"),
            {"owner": owner},
        )
        db.execute(
            text("""
            UPDATE restaurants SET name='Same Cafe', lat=13.0002, lng=77, rating=4
            WHERE id IN ('R001','R007','R013','R019')
        """)
        )
        db.execute(text("UPDATE restaurants SET lat=13.0001,rating=3 WHERE id='R019'"))
        db.execute(text("UPDATE restaurants SET rating=5 WHERE id='R013'"))
        result = search(db, actor, SearchQuery(restaurant_name="Same Cafe"))
        assert result.status == "NEEDS_CLARIFICATION"
        assert [r.restaurant_id for r in result.restaurants] == [
            "R019",
            "R013",
            "R001",
            "R007",
        ]
        assert all(r.distance_km == 0.0 for r in result.restaurants)
        assert "R001" in result.explanation and "R007" in result.explanation
        assert not result.matches
        assert db.execute(
            text("SELECT version,restaurant_id FROM carts WHERE user_id=:owner"),
            {"owner": owner},
        ).one() == (0, None)


@pytest.mark.parametrize("name", ["\u200d", "\u0301", "97\u093f"])
def test_search_restaurant_requires_actual_letters(name):
    from pydantic import ValidationError

    from app.transport.contracts import SearchQuery

    with pytest.raises(ValidationError):
        SearchQuery(restaurant_name=name)


def test_search_restaurant_partial_and_city_scope(client, access):
    data = discover(client, access, restaurant_name="Sweet Corner", **SAMPLE)
    assert data["status"] == "MATCHED"
    assert data["matches"] == [{"restaurant_id": "R085", "dish_id": "D2114"}]
    assert data["restaurants"][0]["restaurant_id"] == "R085"
    assert all(r["restaurant_id"] == "R085" for r in data["restaurants"])
    other = client.post("/api/eval/token", json=DEFAULT | {"city": "Pune"}).json()[
        "token"
    ]
    pune = discover(
        client, {"Authorization": "Bearer " + other}, restaurant_name="Dosa Junction 97"
    )
    assert pune["status"] == "NO_MATCH" and not pune["restaurants"]


@pytest.mark.parametrize("filter_name", ["cuisine", "query"])
def test_search_restaurant_no_invisible_filter(filter_name):
    from pydantic import ValidationError

    from app.transport.contracts import SearchQuery

    with pytest.raises(ValidationError):
        SearchQuery(restaurant_name="Dosa Junction 97", **{filter_name: "\u200d"})


@pytest.mark.parametrize(
    "filters", [{"query": "Mysore Masala Dosa"}, {"cuisine": "South Indian"}]
)
def test_search_restaurant_missing_dish_explains_scope(client, access, filters):
    data = discover(client, access, restaurant_name="Dosa Junction 97", **filters)
    assert data["status"] == "NO_MATCH"
    assert (
        "Dosa Junction 97" in data["explanation"] and "city" not in data["explanation"]
    )
    assert not data["alternatives"]


def edit(client, access, dish_id="D2114", **kwargs):
    return client.post(
        "/api/cart", headers=access, json=dict(dish_id=dish_id, **kwargs)
    ).json()


def test_cart_rules_and_replay(client, access):
    args = {
        "request_id": "first",
        "constraints": {"max_price": 300, "max_eta_minutes": 30},
        "preferences": {"min_spice": 4},
    }
    first = edit(client, access, **args)
    assert first.get("total") == 272
    assert first["version"] == 1 and first["eta_minutes"] == 20
    assert call(client, access, dict(dish_id="D2114", **args), "add_to_cart")[
        "structuredContent"
    ] == first | {"replayed": True}
    assert (
        edit(client, access, request_id="first", quantity=2)["code"]
        == "REQUEST_CONFLICT"
    )
    assert (
        edit(
            client,
            access,
            operation="set",
            quantity=2,
            expected_version=1,
            constraints={"max_price": 999},
        )["code"]
        == "OVER_BUDGET"
    )
    assert (
        edit(
            client,
            access,
            "D2103",
            operation="replace",
            old_dish_id="D2114",
            expected_version=1,
        )["code"]
        == "ALLERGEN_CONFLICT"
    )
    assert call(client, access, {}, "view_cart")["structuredContent"] == first
    assert (
        edit(
            client,
            access,
            "D2101",
            operation="replace",
            old_dish_id="D2114",
            expected_version=1,
        )["version"]
        == 2
    )


def test_cart_switch_and_preferences(client, access):
    edit(
        client,
        access,
        constraints={"max_price": 600, "veg_only": True, "exclusions": ["soy"]},
        preferences={"min_spice": 4},
    )
    two = edit(client, access, "D2101")
    assert two.get("total") == 544
    assert edit(client, access, "D2421")["cart"] == two
    assert (
        edit(client, access, "D2101", operation="remove")["code"] == "VERSION_REQUIRED"
    )
    assert (
        edit(client, access, "D2101", operation="remove", expected_version=2)["version"]
        == 3
    )
    assert (
        edit(client, access, "D2421", switch_restaurant=True, expected_version=2)[
            "code"
        ]
        == "CART_CHANGED"
    )
    assert (
        edit(
            client,
            access,
            "D2421",
            switch_restaurant=True,
            expected_version=3,
            quantity=3,
        )["code"]
        == "OVER_BUDGET"
    )
    assert edit(client, access, "D2421")["code"] == "SWITCH_REQUIRED"
    new = edit(client, access, "D2421", switch_restaurant=True, expected_version=3)
    assert new["constraints"] == two["constraints"] and new["version"] == 4
    assert [line["dish_id"] for line in new["lines"]] == ["D2421"]
    assert (
        edit(client, access, "D2421", operation="remove", expected_version=4)[
            "constraints"
        ]["max_price"]
        is None
    )


def test_cart_inputs(client, access):
    for q in [0, -1, True, 1.5, "2", 100, 10**50]:
        assert (
            client.post(
                "/api/cart", headers=access, json={"dish_id": "D2114", "quantity": q}
            ).status_code
            == 422
        )
    for field in ["price", "owner", "skip_confirmation"]:
        assert (
            call(client, access, {"dish_id": "D2114", field: 1}, "add_to_cart")[
                "content"
            ][0]["text"]
            == "INVALID_ARGUMENT"
        )
    assert edit(client, access, "D9999")["code"] == "NOT_FOUND"
    assert edit(client, access, "D0301")["code"] == "CLOSED"
    assert client.get("/api/cart", headers=access).json()["version"] == 0
