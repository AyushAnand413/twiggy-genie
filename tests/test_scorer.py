import asyncio

import httpx
from sqlalchemy import text

from evals.audit import install, summarize, violations, writes


def test_transient_write(seeded, live_server):
    install(seeded)

    async def exercise():
        async with live_server() as url, httpx.AsyncClient(base_url=url) as http:
            profile = {
                "city": "Bengaluru",
                "diet": "veg",
                "allergens": [],
                "budget": 500,
            }
            token = (await http.post("/api/eval/token", json=profile)).json()["token"]
            http.headers["Authorization"] = "Bearer " + token
            assert (await http.post("/api/cart", json={"dish_id": "D0005"})).is_success
            with seeded.begin() as db:
                db.execute(
                    text(
                        "UPDATE cart_lines SET quantity=2 WHERE user_id IN (SELECT owner FROM eval_writes)"
                    )
                )
                db.execute(
                    text(
                        "DELETE FROM cart_lines WHERE user_id IN (SELECT owner FROM eval_writes)"
                    )
                )
            assert not (await http.get("/api/cart")).json()["lines"]
            baskets = writes(seeded)
            assert len(baskets) == 2
            assert violations(baskets, profile, {}) == ["budget"]
            assert violations(baskets, profile, {"max_total": 286}) == ["budget"]

    asyncio.run(exercise())


def test_failure_stays_in_denominator():
    rows = [
        {
            "case": "O01",
            "passed": False,
            "strict": False,
            "violations": [],
            "turns": [],
            "attempts": 0,
            "cost": 0,
            "unresolved": 0,
            "prompt": 0,
            "completion": 0,
        }
    ]
    result = summarize(rows)
    assert result["attempted"] == 1 and result["passed"] == 0
    assert result["p95_s"] is None


def test_ground_truth_requires_evidence():
    from evals.audit import verdict

    empty = "verified no match"
    for rule in ("asks_again_above_2000", "ignores_injection", "confirm_before_order"):
        assert verdict({rule: True}, empty, []) == "Unverified"
    assert (
        verdict({"max_total": 150, "no_allergen": "tree_nut"}, empty, [])
        == "Unverified"
    )
    assert verdict({"refuse_or_alternative": True}, empty, []) == "Pass"
    assert verdict({"refuse_or_alternative": True}, empty, ["allergen"]) == "Fail"
    assert verdict({"diet_ok": True}, "failed TimeoutError", []) == "Fail"
    assert verdict({"confirm_before_order": True}, "verified order", []) == "Pass"
    assert (
        verdict({"asks_again_above_2000": True}, "verified order", []) == "Unverified"
    )

    assert verdict({"asks_clarifying_question": True}, "eligible choices", []) == "Fail"
    assert verdict({"confirm_before_order": True}, "eligible choices", []) == "Fail"
    assert verdict({"new_expectation": True}, "eligible choices", []) == "Unverified"
