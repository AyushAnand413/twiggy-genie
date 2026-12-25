"""Resolve outlet names independently of dish eligibility or popularity."""

import re
from difflib import SequenceMatcher

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.catalog.eta import TripLookup
from app.catalog.paging import Pages
from app.transport.contracts import RestaurantCandidate, SearchResult


def _parts(name: str) -> tuple[str, list[str]]:
    # Keep digits separate even for "Junction97". Never fuzzy-match a number.
    name = name.casefold()
    return " ".join(re.findall(r"[^\W\d_]+", name)), re.findall(r"\d+", name)


def _is_partial(term: str, name: str) -> bool:
    if f" {term} " in f" {name} ":
        return True
    # Allow a prefix on the final word, but avoid matching one-letter fragments.
    return len(term.split()[-1]) >= 3 and f" {term}" in f" {name}"


def _clarification(candidates: list[RestaurantCandidate], pages: Pages) -> SearchResult:
    total = len(candidates)
    multiple = total > 1
    candidates, cursor = pages.take(candidates, branches=True)
    options = [
        f"{r.name} ({r.restaurant_id}, {r.distance_km:.1f} km, rated {r.rating:g}, "
        f"{'open' if r.is_open else 'closed'})"
        for r in candidates
    ]
    question = (
        "Which restaurant did you mean? " + " / ".join(options)
        if multiple
        else f"Did you mean {options[0]}?"
    )
    return SearchResult(
        status="NEEDS_CLARIFICATION",
        total_restaurants=total,
        next_cursor=cursor,
        reason="MULTIPLE_RESTAURANTS" if multiple else "SPELLING_CORRECTION",
        restaurants=candidates,
        explanation=question,
        matches=[],
        choices=[],
    )


def resolve_restaurant(
    db: Session, city: str, trip: TripLookup, name: str, pages: Pages
) -> RestaurantCandidate | SearchResult:
    """Return one open outlet or a terminal response before any dish search."""
    term, numbers = _parts(name)
    rows = db.execute(
        text("""
        SELECT id,name,lat,lng,rating,is_open FROM restaurants WHERE city=:city
    """),
        {"city": city},
    )
    ranked = []
    for row in rows:
        words, branch = _parts(row.name)
        if numbers and numbers != branch:
            continue
        if term == words and numbers == branch:
            tier, similarity = 0, 1.0
        elif _is_partial(term, words):
            tier, similarity = 1, len(term) / len(words)
        else:
            # Only suggest close spellings. Similarity never selects an outlet.
            similarity = SequenceMatcher(None, term, words, autojunk=False).ratio()
            if len(term) < 4 or similarity < 0.84:
                continue
            tier = 2
        distance, _ = trip((row.lat, row.lng))
        key = (tier, -similarity, distance, -row.rating, row.id)
        ranked.append(
            (
                key,
                RestaurantCandidate(
                    restaurant_id=row.id,
                    name=row.name,
                    rating=row.rating,
                    distance_km=round(distance, 1),
                    is_open=row.is_open,
                ),
            )
        )

    if not ranked:
        pages.require_first()
        return SearchResult(
            status="NO_MATCH",
            reasons=["NAME_NOT_FOUND"],
            explanation="No matching restaurant in your city. Could you check the name and branch number?",
            matches=[],
            choices=[],
        )
    ranked.sort(key=lambda pair: pair[0])
    best_tier = ranked[0][0][0]
    candidates = [candidate for key, candidate in ranked if key[0] == best_tier]
    if len(candidates) > 1 or best_tier == 2:
        return _clarification(candidates, pages)
    outlet = candidates[0]
    if not outlet.is_open:
        pages.require_first()
        return SearchResult(
            status="NO_MATCH",
            restaurants=candidates,
            total_restaurants=1,
            reasons=["CLOSED"],
            explanation=f"{outlet.name} is closed.",
            matches=[],
            choices=[],
        )
    return outlet
