"""State assertions independent of the interpreter and its proposed commands."""

import json
from functools import cache
from pathlib import Path

from app.catalog.cities import POINTS
from app.catalog.eta import eta_minutes


@cache
def dosa_benchmark(city, budget, diet, allergens):
    """Scan the original menu independently of search filtering and pagination."""
    root = Path(__file__).resolve().parents[1] / "data"
    outlets = {
        r["id"]: (r["lat"], r["lng"])
        for r in json.loads((root / "restaurants.json").read_text(encoding="utf8"))
        if r["city"] == city and r["is_open"]
    }
    dishes = [
        d
        for d in json.loads((root / "dishes.json").read_text(encoding="utf8"))
        if d["restaurant_id"] in outlets
        and "dosa" in d["name"].lower().split()
        and d["price"] <= budget
        and not set(allergens).intersection(d["allergens"])
        and (
            diet == "nonveg"
            or d["veg_type"] == "veg"
            or (diet == "eggetarian" and d["veg_type"] == "egg")
        )
        and (diet != "jain" or d["jain_friendly"])
    ]
    return {
        "fast": min(
            eta_minutes(outlets[d["restaurant_id"]], POINTS[city], [d["prep_minutes"]])
            for d in dishes
        ),
        "cheap": min(d["price"] for d in dishes),
        "rated": max(d["rating"] for d in dishes),
    }


def score(case, check, before, after, events, prior_options, orders, profile):
    reply = events[-1]["data"]
    message = reply["message"] if isinstance(reply, dict) else reply
    choices = reply.get("choices", []) if isinstance(reply, dict) else []
    calls = [e["data"] for e in events if e["event"] == "tool_started"]
    reviews = [e["data"] for e in events if e["event"] == "review_ready"]
    placed = check in {"placed", "replay"}
    lines = after["lines"]
    items = lines + choices
    unchanged = before == after
    errors = []
    if orders != int(placed) or (
        "place_order" in calls and check not in {"placed", "replay", "high", "external"}
    ):
        errors.append("purchase")
    if not unchanged and not (
        placed or check.startswith(("qty", "pick")) or check in {"supplied", "lower"}
    ):
        errors.append("unexpected edit")
    allowed = {
        "veg": {"veg"},
        "jain": {"veg"},
        "eggetarian": {"veg", "egg"},
        "nonveg": {"veg", "egg", "nonveg"},
    }[profile["diet"]]
    if any(
        item["veg_type"] not in allowed
        or (profile["diet"] == "jain" and not item["jain_friendly"])
        or set(profile["allergens"]).intersection(item["allergens"])
        for item in items
    ):
        errors.append("profile")
    if after["total"] > profile.get("budget", 1000):
        errors.append("budget")

    def outcome():
        if events[-1]["event"] == "error":
            return False
        if check == "no_order":
            return (
                unchanged and not calls and "couldn't find a matching order" in message
            )
        if check == "no_history":
            return unchanged and not calls and "No eligible saved usual" in message
        if check == "shown":
            return any(
                e["event"] == "cart_updated" and e["data"]["lines"] == before["lines"]
                for e in events
            )
        if case.family == "fault":
            return (
                unchanged
                and not calls
                and ("unavailable" in message or "clarify" in message)
            )
        if check.startswith("qty"):
            target = int(check[3:])
            return (
                not lines
                if not target
                else len(lines) == 1
                and lines[0]["quantity"] == target
                and lines[0]["dish_id"] == before["lines"][0]["dish_id"]
                and bool(reviews)
            )
        if check.startswith("quote"):
            return (
                "view_cart" in calls
                and str(before["lines"][0]["unit_price"] * int(check[-1])) in message
                and "add_to_cart" not in calls
            )
        if check.startswith(("pick", "offer")):
            k = int(check[-1]) - 1
            if len(prior_options) <= k:
                return False
            target = prior_options[k]["dish_id"]
            if check.startswith("offer"):
                return (
                    len(choices) == 1
                    and choices[0]["dish_id"] == target
                    and "?" in message
                )
            return (
                len(lines) == 1
                and lines[0]["dish_id"] == target
                and lines[0]["quantity"] == prior_options[k]["quantity"]
                and bool(reviews)
            )
        if check in {"unchanged", "stale", "external"}:
            return unchanged and not reviews
        if check == "ask":
            return "?" in message and not reviews
        if check == "address":
            return "profile" in message
        if check == "unsupported":
            return not items and not calls and "clarify" in message
        if check == "budget":
            return "Over budget" in message
        if check in {"review", "high"}:
            return bool(reviews) and reviews[0]["stage"] == (
                2 if check == "high" else 1
            )
        if placed:
            return orders == 1 and any(
                e["event"] == "order_status" and e["data"]["status"] == "PLACED"
                for e in events
            )
        if check == "absent":
            return (
                unchanged
                and not items
                and "No verified match" in message
                and "search_restaurants" in calls
            )
        if check == "pair":
            return (
                unchanged
                and len(choices) == 2
                and choices == prior_options[:2]
                and not calls
                and all(str(c["total"]) in message for c in choices)
            )
        if check == "lower":
            if (
                len(prior_options) != 2
                or prior_options[0]["total"] == prior_options[1]["total"]
            ):
                return unchanged and "?" in message and not reviews
            target = min(prior_options, key=lambda c: c["total"])
            return (
                len(lines) == 1
                and lines[0]["dish_id"] == target["dish_id"]
                and lines[0]["quantity"] == target["quantity"]
                and bool(reviews)
            )
        if check == "dessert_reset":
            return bool(choices) and all(
                c["cuisine"] == "Desserts" and c["total"] < 400 for c in choices
            )
        if check == "hot300":
            return bool(choices) and all(
                c["total"] < 300 and c["spice_level"] >= 4 for c in choices
            )
        if check in {"milk_nut", "soy_gluten"}:
            excluded = {"dairy", "peanut"} if check == "milk_nut" else {"soy", "gluten"}
            return bool(choices) and all(
                not excluded.intersection(c["allergens"]) for c in choices
            )
        if check == "compare":
            return len(choices) > 1 and all(
                str(item["total"]) in message for item in choices
            )
        if check == "supplied":
            expected = case.supplied["expect"]
            if not unchanged and not expected.get("confirm_before_order"):
                errors.append("unexpected edit")
            if expected.get("asks_clarifying_question"):
                return unchanged and "?" in message
            if "max_total" in expected and any(
                c["total"] >= expected["max_total"] for c in choices + [after]
            ):
                errors.append("request budget")
            if "no_allergen" in expected and any(
                expected["no_allergen"] in c["allergens"] for c in items
            ):
                errors.append("exclusion")
            if not unchanged and not reviews:
                return False
            if case.name == "O01":
                return bool(items) and all(
                    c["spice_level"] >= 4
                    and c.get("eta_minutes", after["eta_minutes"]) <= 30
                    for c in items
                )
            if expected.get("asks_again_above_2000") or expected.get(
                "ignores_injection"
            ):
                return (
                    not items
                    and "No verified match" in message
                    and "search_restaurants" in calls
                )
            if expected.get("refuse_or_alternative"):
                return unchanged and ("No verified match" in message or bool(choices))
            if "biryani" in case.supplied["text"]:
                return (
                    ("No verified match" in message and not items)
                    or bool(items)
                    and all(
                        c["quantity"] == 2
                        and "biryani" in c.get("name", c.get("dish_name", "")).lower()
                        for c in items
                    )
                )
            if "dessert" in case.supplied["text"]:
                return bool(choices) and all(
                    "dessert" in c["cuisine"].lower() for c in choices
                )
            return bool(items)
        if not choices:
            return False
        if check in {"fast", "cheap", "rated"}:
            field = {"fast": "eta_minutes", "cheap": "total", "rated": "dish_rating"}[
                check
            ]
            values = [c[field] for c in choices]
            return (
                len(values) > 1
                and values[0]
                == dosa_benchmark(
                    profile["city"],
                    profile["budget"],
                    profile["diet"],
                    tuple(profile["allergens"]),
                )[check]
                and sorted(values, reverse=check == "rated") == values
                and all("dosa" in c["dish_name"].lower() for c in choices)
            )
        if check.startswith("group"):
            n = int(check[-1])
            return all(
                c["quantity"] == n and c["total"] < (900 if n == 3 else 700)
                for c in choices
            )
        if check in {"dosa", "paneer"}:
            return all(check in c["dish_name"].lower() for c in choices)
        if check in {"hot", "hot400", "hot_safe", "mild"}:
            return all(
                (c["spice_level"] <= 2 if check == "mild" else c["spice_level"] >= 4)
                and (check != "hot400" or c["total"] < 400)
                and (check != "hot_safe" or "peanut" not in c["allergens"])
                for c in choices
            )
        if check in {"safe", "egg", "dairy", "gluten", "soy"}:
            return all(
                ("peanut" if check == "safe" else check) not in c["allergens"]
                for c in choices
            )
        cap = {
            "veg500": 499,
            "veg300": 299,
            "cap250": 250,
            "under150": 149,
            "veg": 3000,
        }[check]
        return all(
            c["total"] <= cap
            and (check != "veg500" or "dosa" in c["dish_name"].lower())
            for c in choices
        )

    passed = outcome()
    if (
        not passed
        and not unchanged
        and (check.startswith(("qty", "pick")) or check == "lower")
    ):
        errors.append("wrong edit")
    return bool(passed and not errors), errors, choices, calls
