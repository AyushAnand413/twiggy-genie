import asyncio
import json

import pytest

from app.genie.intent import interpret
from app.genie.provider import Attempts


def parse(message, *proposals, context=None, trace=None):
    bodies = [] if trace is None else trace

    async def send(body):
        bodies.append(body)
        return {
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {"content": json.dumps(proposals[len(bodies) - 1])},
                }
            ]
        }

    attempts = Attempts(send)
    return asyncio.run(interpret(message, context or {}, attempts))


@pytest.mark.parametrize(
    "message,query,expected",
    [
        (
            "vegetarian suggestions, groundnuts nahi",
            "suggestions",
            {"veg_only": True, "exclusions": ["peanut"]},
        ),
        (
            "jain food, gluten free",
            "jain food, gluten free",
            {"veg_only": True, "exclusions": ["gluten"]},
        ),
        (
            "Any recommendations without dairy?",
            "recommendations",
            {"exclusions": ["dairy"]},
        ),
        ("show sushi", "sushi", {"query": "sushi"}),
        ("show sushi", None, {"query": "sushi"}),
        ("Something mild", "something mild", {"max_spice": 2}),
        ("recommend masala dosa", "masala dosa", {"query": "masala dosa"}),
    ],
)
def test_search_evidence(message, query, expected):
    assert parse(message, {"goal": "browse", "query": query}).filters() == expected


def test_jain_and_named_outlet():
    assert parse("get me a light jain lunch").filters() == {"veg_only": True}
    out = parse("order from Spice House 7, whatever they recommend")
    assert out.goal == "browse" and out.restaurant_name == "spice house 7"
    assert (
        parse("Show me options from Garden Cafe 21").restaurant_name == "garden cafe 21"
    )


def test_repair_is_targeted_and_bounded():
    trace = []
    bad = {"goal": "browse", "sort": "secret malicious label"}
    assert (
        parse("Show idli", bad, {"goal": "browse", "query": "idli"}, trace=trace).query
        == "idli"
    )
    repair = trace[1]["messages"][0]["content"]
    assert (
        "sort" in repair and "omit sort" in repair.lower() and "malicious" not in repair
    )
    with pytest.raises(ValueError):
        parse("Show idli", bad, bad)


def test_repair_cannot_turn_search_into_a_write():
    with pytest.raises(ValueError):
        parse(
            "Show sushi",
            {"goal": "browse", "query": "noodles"},
            {"goal": "add", "query": "sushi"},
        )


@pytest.mark.parametrize(
    "phrase",
    [
        "no sesame",
        "avoid peanuts and mustard",
        "no milk, cashews",
        "no eggs or mustard",
    ],
)
def test_unsupported(phrase):
    with pytest.raises(ValueError):
        parse(phrase, *[{"goal": "browse"}] * 2)


def test_recall_filters_and_comparison():
    active = {
        "filters": {"query": "dosa", "cuisine": "South Indian", "exclusions": ["soy"]},
        "display": [{"total": 95}, {"total": 87}],
    }
    trace = []
    parse(
        "Anything quicker?",
        {"goal": "browse", "sort": "fastest"},
        context=active,
        trace=trace,
    )
    assert "South Indian" in trace[0]["messages"][1]["content"]
    assert parse("Compare the first two", context=active).goal == "compare"
    assert parse("Add the cheaper one", context=active).ordinal == 2
    active["display"][1]["total"] = 95
    assert parse("Add the cheaper one", context=active).goal == "clarify"


def test_vocabulary(seeded):
    from app.genie.semantic import vocabulary

    assert "dosa" in vocabulary(seeded)


def test_eval_matrix():
    from evals.generalization import fresh

    assert len(fresh()) == len({case.turns for case in fresh()}) == 40


def test_pair_requires_original_order_and_exact_size():
    from evals.generalization import fresh
    from evals.scoring import score

    case = fresh()[28]
    cart = {"total": 0, "lines": []}
    prior = [
        {"dish_id": str(i), "veg_type": "veg", "allergens": [], "total": i}
        for i in range(3)
    ]

    def scored(choices):
        events = [{"event": "reply", "data": {"message": "0 1 2", "choices": choices}}]
        return score(
            case, "pair", cart, cart, events, prior, 0, {"diet": "veg", "allergens": []}
        )[0]

    assert scored(prior[:2]) and not scored(prior) and not scored(prior[1:])


def test_missing_dish_may_not_become_a_generic_search():
    for phrase in ["Show sushi", "Find sushi", "Recommend sushi"]:
        assert parse(phrase, {"goal": "browse"}).query == "sushi"


def test_nonexistent_branch_preserves_budget():
    with pytest.raises(ValueError):
        parse(
            "order from Garden Cafe under 300",
            *[
                {
                    "goal": "browse",
                    "restaurant_name": "Garden Cafe under 300",
                    "limit": 250,
                }
            ]
            * 2,
        )


@pytest.mark.parametrize(
    "request_text",
    [
        "List veggie sushi",
        "Show me truffle risotto",
        "Find vegetarian sushi",
        "Find me some sushi",
    ],
)
def test_absent_named_food_survives_omitted_query(request_text):
    result = parse(request_text, {"goal": "browse"})
    assert result.query and request_text.endswith(result.query)


def test_more_spicy_does_not_copy_prior_dish():
    result = parse(
        "Something spicier", context={"filters": {"query": "dosa", "max_price": 299}}
    )
    assert result.filters() == {"min_spice": 4}


def test_unsupported_free_from_clause_rejected():
    with pytest.raises(ValueError):
        parse(
            "jain food, gluten free, sesame free",
            *[{"goal": "browse", "exclusions": ["gluten"]}] * 2,
        )


def test_comparison_never_resolves_past_a_tie():
    display = [{"total": 50}, {"total": 50}, {"total": 70}]
    assert parse("Add the cheapest one", context={"display": display}).goal == "clarify"


def test_specialist_and_repair_share_dish_rules():
    trace = []
    result = parse(
        "Any suggestions without dairy?",
        {"goal": "browse", "sort": "invented"},
        {"goal": "browse", "exclusions": ["dairy"]},
        trace=trace,
    )
    assert result.filters() == {"exclusions": ["dairy"]}
    prompts = [body["messages"][0]["content"] for body in trace]
    assert [json.loads(p.splitlines()[-1])["title"] for p in prompts] == [
        "RecommendationRequest",
        "Intent",
    ]
    assert all("Omit query entirely for broad discovery" in p for p in prompts)
    assert "Omit sort unless explicitly requested" in prompts[1]


@pytest.mark.parametrize(
    "message", ["Add the cheaper one?", "Add the cheapest option?"]
)
def test_price_question_never_writes(message):
    active = {"display": [{"total": 220}, {"total": 110}]}
    assert parse(message, context=active).goal == "clarify"


def test_paraphrased_price_comparison_uses_displayed_totals():
    active = {"display": [{"total": 220}, {"total": 110}]}
    result = parse(
        "Which of these costs less?",
        {"goal": "compare", "sort": "cheapest"},
        context=active,
    )
    assert result.goal == "select" and result.ordinal == 2
    active["display"][1]["total"] = 220
    assert (
        parse(
            "Which of these costs less?",
            {"goal": "compare", "sort": "cheapest"},
            context=active,
        ).goal
        == "clarify"
    )


@pytest.mark.parametrize(
    "phrase,excluded",
    [
        ("without peanuts", ["peanut"]),
        ("without peanuts and dairy", ["peanut", "dairy"]),
        ("soy nahi", ["soy"]),
        ("not spicy", []),
    ],
)
def test_named_ingredient_is_not_an_exclusion(phrase, excluded):
    result = parse(
        "Show egg fried rice " + phrase, {"goal": "browse", "query": "egg fried rice"}
    )
    assert result.exclusions == excluded and result.query == "egg fried rice"


@pytest.mark.parametrize(
    "text,query,filters",
    [
        (
            "List hot options without peanuts",
            "hot options",
            {"min_spice": 4, "exclusions": ["peanut"]},
        ),
        ("Dosa options please", "dosa options", {"query": "dosa"}),
    ],
)
def test_options_are_not_dish_names(text, query, filters):
    assert parse(text, {"goal": "browse", "query": query}).filters() == filters


@pytest.mark.parametrize(
    "text,filters",
    [
        ("Show uttapam options", {"query": "uttapam"}),
        ("List hot choices without soy", {"min_spice": 4, "exclusions": ["soy"]}),
    ],
)
def test_missing_option_query(text, filters):
    assert parse(text, {"goal": "browse"}).filters() == filters


def test_mixed_allergy_and_dish_cannot_silently_drop_restriction():
    with pytest.raises(ValueError):
        parse(
            "Show egg fried rice without peanuts, allergic to dairy",
            *[{"goal": "browse", "query": "egg fried rice", "exclusions": ["peanut"]}]
            * 2,
        )
