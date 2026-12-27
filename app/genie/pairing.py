"""Read-only meal suggestions. Only a subsequent selection may edit the cart."""

import re
from dataclasses import dataclass
from difflib import get_close_matches

from app.catalog.search import normalized
from app.commerce.contracts import Constraints
from app.genie.context import remember_cart
from app.genie.intent import ALLERGIES, CUISINES, Intent, requested_exclusions


@dataclass(frozen=True)
class Pairing:
    side: str
    anchor: str = ""
    displayed: bool = False
    cap: int | None = None
    exclusions: tuple[str, ...] = ()


def food(phrase, labels, words):
    """Correct only unique near-matches in food names, never commands or IDs."""
    phrase = re.sub(r"^(?:a|an|some|the) ", "", phrase)
    if phrase in CUISINES:
        return phrase
    tokens = phrase.split()
    if not 1 <= len(tokens) <= 6:
        return None
    for i, token in enumerate(tokens):
        if token in words:
            continue
        if len(token) < 5:
            return None
        matches = get_close_matches(token, words, n=2, cutoff=0.8)
        if len(matches) != 1:
            return None
        tokens[i] = matches[0]
    name = " ".join(tokens)
    if any(f" {name} " in f" {normalized(label)} " for label in labels):
        return name


def pairing(message, labels, words):
    """Consume a complete request or leave additional restrictions to normal validation."""
    s = " ".join(message.split()).strip(" .!?")
    if re.fullmatch(
        r"(?:(?:see|show|suggest)(?: me)? )?(?:other|more) (?:dishes|sides|options)", s
    ):
        return Pairing("")
    exclusions = ()
    allergen = rf"(?:{'|'.join(ALLERGIES.values())})"
    clause = re.search(
        rf"[, ]+(?:no|without|avoid|exclude) {allergen}(?:(?: and |, ){allergen})*$", s
    )
    if clause:
        exclusions = tuple(requested_exclusions(clause[0]))
        s = s[: clause.start()]
    cap = None
    price = re.search(
        r" (under|below|up to|within) \u20b9?\s*(\d{1,9})(?: rupees)?$", s
    )
    if price:
        cap = int(price[2]) - int(price[1] in {"under", "below"})
        s = s[: price.start()]
    s = re.sub(r"^no[, ]+(?=add |suggest |recomm?en?d |show |i want )", "", s)
    s = re.sub(
        r"^(?:please |can you )?(?:(?:i want|i'd like)(?: to)? )?(?:(?:order|add|suggest|recomm?en?d|show|find|get)(?: me)? )?",
        "",
        s,
    )
    s = re.sub(r"[, ]+(?:show me some|please)$", "", s)
    if match := re.fullmatch(r"(.+?) (?:as well|too|also|to my cart|on the side)", s):
        side = food(match[1], labels, words)
        return Pairing(side, cap=cap, exclusions=exclusions) if side else None
    parts = re.split(r" (?:along with|to go with|with|and|plus|\+) ", s)
    if len(parts) != 2:
        return None
    first = food(parts[0], labels, words)
    if not first:
        return None
    if parts[1] in {"this", "that", "it", "my cart", "my order"}:
        return Pairing(first, cap=cap, exclusions=exclusions)
    ref = re.match(r"(?:this|that) (.+)$", parts[1])
    second = food(ref[1] if ref else parts[1], labels, words)
    if second:
        return (
            Pairing(first, second, True, cap, exclusions)
            if ref
            else Pairing(second, first, False, cap, exclusions)
        )


def matches(name, term):
    return f" {term} " in f" {normalized(name)} "


async def suggest(request, ctx, cart, profile, limits, call):
    """Bind references to live lines or displayed cards before doing any new search."""
    side, anchor = request.side, request.anchor
    constraints = cart.constraints.narrow(Constraints(**limits))
    constraints = constraints.narrow(Constraints(exclusions=list(request.exclusions)))
    if request.cap is not None:
        if request.cap <= 0:
            return "No dish fits that budget. Your cart is unchanged."
        constraints = constraints.narrow(Constraints(max_price=request.cap))
    filters = constraints.model_dump(exclude_defaults=True)
    cap = min(profile["budget"], constraints.max_price or profile["budget"])
    cards = ctx.get("choices", [])
    remember_cart(ctx, cart)
    for field in ("selected", "compared", "outlets", "choices", "excluded_outlets"):
        ctx.pop(field, None)
    ctx["filters"] = filters
    if any(
        set(line.allergens).intersection(constraints.exclusions) for line in cart.lines
    ):
        return "Your current cart conflicts with the requested exclusions. Please remove the conflicting items first."
    if anchor and any(matches(line.name, anchor) for line in cart.lines):
        anchor = ""
    elif (
        not request.displayed
        and side
        and any(matches(line.name, side) for line in cart.lines)
        and anchor
    ):
        side, anchor = anchor, ""
    if anchor and request.displayed:
        refs = [c for c in cards if matches(c["dish_name"], anchor)]
        names = ", ".join(line.name for line in cart.lines)
        current = f"Your cart contains {names} for ₹{cart.total}. " if names else ""
        if len(refs) != 1:
            return (
                current
                + f"Which {anchor} should I check with {side}? Please specify the restaurant."
            )
        ref = refs[0]
        if cart.lines:
            remaining = cap - ref["total"]
            result = await search(
                call,
                filters,
                side,
                restaurant_name=ref["restaurant_name"],
                max_price=max(0, remaining),
            )
            fits = any(c.restaurant_id == ref["restaurant_id"] for c in result.choices)
            detail = (
                f"I found {side} there, but this would be a different meal."
                if fits
                else f"I couldn't find {side} there within the ₹{max(0, remaining)} left for that pairing."
            )
            return (
                current
                + f"{ref['dish_name']} at {ref['restaurant_name']} was a suggestion for ₹{ref['total']}. "
                + detail
                + " Your cart is unchanged. Say ‘see other dishes’ for sides with your current meal."
            )
        return await at_outlet(
            call,
            filters,
            side,
            ref["restaurant_id"],
            ref["restaurant_name"],
            cap - ref["total"],
            [],
            ref,
        )
    if anchor:
        if cart.lines:
            return (
                f"Your cart already contains {cart.lines[0].name}. "
                f"To look for {anchor} and {side} separately, start a new cart. Your cart is unchanged."
            )
        return await find_pair(call, filters, anchor, side, cap)
    if not cart.lines:
        return "Your cart is empty. Which dish should I pair this with?"
    menu = await call("get_menu", restaurant_id=cart.restaurant_id)
    return await at_outlet(
        call,
        filters,
        side,
        cart.restaurant_id,
        menu.name,
        cap - cart.total,
        [line.dish_id for line in cart.lines],
    )


async def search(call, filters, food_name, **kwargs):
    query = Intent(goal="browse", query=food_name or None).filters()
    return await call(
        "search_restaurants",
        **(filters | query | kwargs),
        sort="cheapest",
        page_size=50,
    )


async def at_outlet(call, filters, side, rid, name, remaining, existing, ref=None):
    label = side or "other dishes"
    prefix = f"{ref['dish_name']} costs ₹{ref['total']}. " if ref else ""
    if remaining <= 0:
        return prefix + "There is no room left in your budget. Your cart is unchanged."
    result = await search(
        call, filters, side, restaurant_name=name, max_price=remaining
    )
    choices = [
        c.model_dump(mode="json")
        for c in result.choices
        if c.restaurant_id == rid
        and (side or c.dish_id not in existing)
        and (not ref or c.dish_id != ref["dish_id"])
    ]
    if not choices:
        return (
            prefix + f"I couldn't find {label} at {name} within the ₹{remaining} left. "
            "One order can only include dishes from one restaurant. Your cart is unchanged. "
            + (
                "Say ‘see other dishes’ to check compatible sides."
                if side and not ref
                else "Try a different dish or ask for review."
            )
        )
    if ref:
        choices = [ref, choices[0]]
        return pair_message(choices)
    return {
        "message": f"These fit the ₹{remaining} left at {name}. Which would you like to add?",
        "choices": choices,
    }


def pair_message(choices):
    total = sum(c["total"] for c in choices)
    return {
        "message": f"Together at {choices[0]['restaurant_name']} these cost ₹{total}. "
        "Choose one to add first. Your cart is unchanged.",
        "choices": choices,
    }


async def find_pair(call, filters, first, second, cap):
    """Intersect eligible restaurant IDs. Fetch details only for a shared outlet."""
    left = await search(call, filters, first, max_price=cap)
    right = await search(call, filters, second, max_price=cap)
    right_ids = {m.restaurant_id for m in right.matches}
    common = list(
        dict.fromkeys(
            m.restaurant_id for m in left.matches if m.restaurant_id in right_ids
        )
    )
    for rid in common:
        a = [c for c in left.choices if c.restaurant_id == rid]
        b = [c for c in right.choices if c.restaurant_id == rid]
        if a and b and a[0].total + b[0].total <= cap and a[0].dish_id != b[0].dish_id:
            return pair_message([c.model_dump(mode="json") for c in (a[0], b[0])])
    if common:
        rid = common[0]
        menu = await call("get_menu", restaurant_id=rid)
        a = await search(call, filters, first, restaurant_name=menu.name, max_price=cap)
        b = await search(
            call, filters, second, restaurant_name=menu.name, max_price=cap
        )
        for x in a.choices:
            for y in b.choices:
                if (
                    x.restaurant_id == y.restaurant_id == rid
                    and x.dish_id != y.dish_id
                    and x.total + y.total <= cap
                ):
                    return pair_message([c.model_dump(mode="json") for c in (x, y)])
    return (
        f"I couldn't verify {first} and {second} together at one restaurant within ₹{cap}. "
        "Which dish would you like to start with?"
    )
