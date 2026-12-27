"""Read-only discovery. Only structured catalogue fields enter the search."""

import re
from collections.abc import Sequence

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.catalog.eta import trips_to
from app.catalog.models import Dish
from app.catalog.paging import Pages
from app.catalog.restaurants import resolve_restaurant
from app.commerce.policy import FoodRules
from app.core.security import Principal
from app.transport.contracts import (
    Alternative,
    Choice,
    Match,
    RestaurantCandidate,
    SearchQuery,
    SearchResult,
)


def normalized(name: str) -> str:
    return " ".join(re.findall(r"[^\W_]+", name.casefold()))


def family(name: str) -> str:
    return normalized(name.partition("(")[0])


_DISH_ALIASES = {
    "kadhai": "kadai",
    "dosas": "dosa",
    "biryanis": "biryani",
    "idlis": "idli",
    "parathas": "paratha",
    "chili": "chilli",
    "sambhar": "sambar",
}


def name_tier(term: str, dish: str, restaurant: str) -> int | None:
    # A partial restaurant name like "Dosa" cannot qualify its entire menu.
    if not term:
        return 0
    dish_name = normalized(dish)
    if term in (dish_name, normalized(restaurant)):
        return 0
    term = " ".join(_DISH_ALIASES.get(word, word) for word in term.split())
    if term in (family(dish), dish_name):
        return 1
    # A complete variant includes its family. A bare family remains a broad search.
    variant = normalized(dish.partition("(")[2])
    if variant and term.endswith(" " + variant):
        return None
    if f" {term} " in f" {dish_name} ":
        return 2
    return None


def rank(choice: Choice, query: SearchQuery) -> tuple:
    primary = {
        "default": 0,
        "fastest": choice.eta_minutes,
        "highest_rated": -choice.dish_rating,
        "cheapest": choice.total,
    }
    return (
        primary[query.sort],
        choice.eta_minutes,
        -choice.dish_rating,
        choice.total,
        choice.dish_id,
    )


def shortlist(ranked: Sequence[Choice]) -> list[Choice]:
    """Prefer distinct families, then display the selected dishes in rank order."""
    first, repeats = [], []
    seen = set()
    for index, item in enumerate(ranked):
        key = family(item.dish_name)
        (repeats if key in seen else first).append(index)
        seen.add(key)
        if len(first) == 3:
            break
    return [ranked[index] for index in sorted((first + repeats)[:3])]


_REASONS = {
    "NAME_NOT_FOUND": "That name is missing from the city catalogue. Check the dish or restaurant name.",
    "CUISINE_NOT_FOUND": "No matching restaurant serves that cuisine in this city.",
    "CLOSED": "The restaurant is closed.",
    "DIET_CONFLICT": "The dish conflicts with the required diet.",
    "ALLERGEN_CONFLICT": "The dish lists an excluded allergen.",
    "OVER_BUDGET": "The requested quantity exceeds the budget.",
    "ETA_EXCEEDED": "Delivery would miss the requested time.",
    "SPICE_MISMATCH": "The heat level is outside the requested range.",
    "LOW_RATING": "The restaurant rating is below the requested minimum.",
}


def no_match(
    failures: set[tuple[str, ...]],
    proposals: list[tuple[int, Alternative]],
    query: SearchQuery,
    *,
    budget: int,
    minimum_total: int | None,
    outlets: list[RestaurantCandidate],
) -> SearchResult:
    # Report checks on the closest rows, never imply every row failed every check.
    closest = min(map(len, failures), default=0)
    codes = sorted({code for row in failures if len(row) == closest for code in row})
    if not codes:
        codes = ["NAME_NOT_FOUND"]
    if minimum_total is not None:
        explanation = (
            f"The cheapest option meeting the other filters costs INR {minimum_total} "
            f"for the requested quantity. The budget is INR {budget}."
        )
    elif outlets and codes == ["NAME_NOT_FOUND"]:
        explanation = f"No matching dish at {outlets[0].name}."
    elif outlets and codes == ["CUISINE_NOT_FOUND"]:
        explanation = f"{outlets[0].name} does not list that cuisine."
    elif len(codes) == 1:
        explanation = _REASONS[codes[0]]
    else:
        explanation = (
            "No dish meets all filters. Reasons across the closest options include "
            + ", ".join(c.lower().replace("_", " ") for c in codes)
            + "."
        )
    proposals.sort(
        key=lambda p: (
            abs(p[1].requested - p[1].proposed),
            p[0],
            rank(p[1].dish, query),
        )
    )
    if proposals:
        best = proposals[0][1]
        label = {
            "min_spice": "minimum heat",
            "max_spice": "maximum heat",
            "min_rating": "minimum restaurant rating",
        }[best.change]
        dish = best.dish
        explanation += (
            f" Ask before changing {label} from {best.requested:g}/5 to {best.proposed:g}/5. "
            f"One option is {dish.quantity} x {dish.dish_name} at {dish.restaurant_name} "
            f"for INR {dish.total}, about {dish.eta_minutes} min."
        )
    return SearchResult(
        status="NO_MATCH",
        restaurants=outlets,
        total_restaurants=len(outlets),
        matches=[],
        choices=[],
        reasons=codes,
        explanation=explanation,
        alternatives=[p for _, p in proposals[:3]],
    )


def alternative(item: Choice, reason: str, query: SearchQuery) -> Alternative:
    if reason == "LOW_RATING":
        return Alternative(
            change="min_rating",
            requested=query.min_rating,
            proposed=item.restaurant_rating,
            dish=item,
        )
    field = "min_spice" if item.spice_level < query.min_spice else "max_spice"
    return Alternative(
        change=field,
        requested=getattr(query, field),
        proposed=item.spice_level,
        dish=item,
    )


def _candidates(
    db: Session,
    city: str,
    branch: str | None,
    term: str,
    query: SearchQuery,
    rules: FoodRules,
    *,
    diagnostic: bool,
):
    # Conservative word filter. Preserve exact restaurant names, aliases and
    # non-ASCII labels where Python casefold can differ from PostgreSQL lower.
    word = max(term.split(), key=len, default="")
    params = {
        "city": city,
        "branch": branch,
        "word": word,
        "dish_word": _DISH_ALIASES.get(word, word),
        "price": rules.budget // query.quantity,
        "minimum": query.min_spice,
        "maximum": query.max_spice,
        "rating": query.min_rating,
        "types": sorted(rules.allowed_types),
        "jain": rules.diet == "jain",
        "excluded": sorted(rules.excluded),
        "minutes": query.max_eta_minutes,
        "diagnostic": diagnostic,
    }
    # The second pass only reads rejected rows and only for a zero-result
    # search. Keep the original Python policy and diagnostic ranking intact.
    return db.execute(
        text("""
        SELECT d.id,d.restaurant_id,d.name,d.rating,d.veg_type,d.jain_friendly,
               d.spice_level,d.allergens,d.price,d.prep_minutes,
               r.name AS restaurant_name,r.rating AS restaurant_rating,
               r.cuisine,r.lat,r.lng,r.is_open
        FROM restaurants r JOIN dishes d ON d.restaurant_id=r.id
        WHERE r.city=:city AND (CAST(:branch AS text) IS NULL OR r.id=:branch)
          AND (:word='' OR strpos(lower(d.name COLLATE "C"),:dish_word)>0
               OR (:dish_word<>:word AND strpos(lower(d.name COLLATE "C"),:word)>0)
               OR strpos(lower(r.name COLLATE "C"),:word)>0
               OR octet_length(d.name)<>length(d.name)
               OR octet_length(r.name)<>length(r.name))
          AND (r.is_open AND d.price<=:price AND d.spice_level BETWEEN :minimum AND :maximum
               AND r.rating>=:rating AND d.veg_type=ANY(:types)
               AND (NOT :jain OR d.jain_friendly)
               AND NOT (d.allergens && CAST(:excluded AS text[]))
               AND (CAST(:minutes AS integer) IS NULL OR d.prep_minutes<=:minutes)
          ) <> :diagnostic
    """),
        params,
    ).mappings()


def _profile(db: Session, actor: Principal):
    return db.execute(
        text("""
        SELECT city,lat,lng,diet,allergens,budget,revision FROM profiles WHERE user_id=:owner
    """),
        {"owner": actor.user_id},
    ).one()


def catalogue(db: Session, actor: Principal | None) -> list[Choice]:
    """Return eligible dishes for the bounded city catalogue, without creating a session."""
    from app.accounts.service import guest_profile

    profile = _profile(db, actor) if actor else guest_profile()
    results = _ranked(
        db, profile, SearchQuery(), trips_to((profile.lat, profile.lng)), None, []
    )
    return [] if isinstance(results, SearchResult) else results


def _ranked(
    db, profile, query, trip, branch_id, outlets
) -> list[Choice] | SearchResult:
    rules = FoodRules(
        profile.diet, frozenset(profile.allergens), profile.budget
    ).narrow(
        veg_only=query.veg_only, exclusions=query.exclusions, max_price=query.max_price
    )
    term = normalized(query.query or "")
    cuisine = normalized(query.cuisine or "")
    ranked = []
    failures = set()
    minimum_total = None
    proposals = []
    found_name = False
    found_cuisine = False

    def candidates():
        for diagnostic in (False, True):
            yield from _candidates(
                db, profile.city, branch_id, term, query, rules, diagnostic=diagnostic
            )
            if ranked:
                return

    for row in candidates():
        tier = name_tier(term, row["name"], "" if branch_id else row["restaurant_name"])
        if tier is None:
            continue
        found_name = True
        if cuisine and normalized(row["cuisine"]) != cuisine:
            continue
        found_cuisine = True
        if not row["is_open"]:
            continue
        dish = Dish.model_validate({k: row[k] for k in Dish.model_fields})
        conflicts = rules.conflicts(
            dish,
            is_open=row["is_open"],
            same_city=True,
            quantity=query.quantity,
            min_spice=query.min_spice,
            max_spice=query.max_spice,
        )
        if row["restaurant_rating"] < query.min_rating:
            conflicts.append("LOW_RATING")
        _, minutes = trip((row["lat"], row["lng"]))
        eta = minutes + dish.prep_minutes
        if query.max_eta_minutes is not None and eta > query.max_eta_minutes:
            conflicts.append("ETA_EXCEEDED")
        if conflicts:
            failures.add(tuple(conflicts))
            if conflicts == ["OVER_BUDGET"]:
                total = dish.price * query.quantity
                if minimum_total is None or total < minimum_total:
                    minimum_total = total
            if conflicts not in (["SPICE_MISMATCH"], ["LOW_RATING"]):
                continue
        item = Choice(
            restaurant_id=dish.restaurant_id,
            restaurant_name=row["restaurant_name"],
            restaurant_rating=row["restaurant_rating"],
            cuisine=row["cuisine"],
            dish_id=dish.id,
            dish_name=dish.name,
            dish_rating=dish.rating,
            veg_type=dish.veg_type,
            jain_friendly=dish.jain_friendly,
            spice_level=dish.spice_level,
            allergens=dish.allergens,
            quantity=query.quantity,
            unit_price=dish.price,
            total=query.quantity * dish.price,
            eta_minutes=eta,
        )
        if conflicts:
            proposals.append((tier, alternative(item, conflicts[0], query)))
        else:
            ranked.append((tier, item))
    if not ranked:
        if found_cuisine and not failures:
            failures.add(("CLOSED",))
        elif found_name and not found_cuisine:
            failures.add(("CUISINE_NOT_FOUND",))
        return no_match(
            failures,
            proposals,
            query,
            budget=rules.budget,
            minimum_total=minimum_total,
            outlets=outlets,
        )
    ranked.sort(key=lambda pair: (pair[0], rank(pair[1], query)))
    return [item for _, item in ranked]


def search(db: Session, actor: Principal, query: SearchQuery) -> SearchResult:
    profile = _profile(db, actor)
    pages = Pages(actor.user_id, profile.revision, query)
    trip = trips_to((profile.lat, profile.lng))
    outlets = []
    branch_id = None
    if query.restaurant_name is not None:
        outlet = resolve_restaurant(
            db, profile.city, trip, query.restaurant_name, pages
        )
        if isinstance(outlet, SearchResult):
            return outlet
        outlets = [outlet]
        branch_id = outlet.restaurant_id

    ranked = _ranked(db, profile, query, trip, branch_id, outlets)
    if isinstance(ranked, SearchResult):
        pages.require_first()
        return ranked
    choices, cursor = pages.take(ranked)
    return SearchResult(
        status="MATCHED",
        total_matches=len(ranked),
        next_cursor=cursor,
        restaurants=outlets,
        total_restaurants=len(outlets),
        matches=[
            Match(restaurant_id=c.restaurant_id, dish_id=c.dish_id) for c in choices
        ],
        choices=shortlist(choices),
    )
