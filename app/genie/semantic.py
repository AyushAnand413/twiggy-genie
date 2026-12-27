"""Evidence for read-only searches. Only commerce can establish eligibility."""

import re
from collections import defaultdict
from functools import lru_cache

from sqlalchemy import text

from app.genie.intent import (
    ALLERGIES,
    NUMBERS,
    SORTS,
    VEG,
    Intent,
    validate,
    vegetarian,
)


@lru_cache(maxsize=4)
def dish_catalogue(engine):
    """Cache static names and shared labels per seeded database. Prices and availability stay live."""
    with engine.connect() as db:
        words = set()
        labelled = defaultdict(list)
        for name, allergens in db.execute(
            text("SELECT lower(name),allergens FROM dishes")
        ):
            words.update(re.findall(r"[a-z]+", name))
            for key in {name, name.partition("(")[0].strip()}:
                labelled[key].append(set(allergens))
    # Explain an allergy by name only when every listed variant agrees.
    return frozenset(words), {
        k: frozenset(set.intersection(*v)) for k, v in labelled.items()
    }


def vocabulary(engine):
    return dish_catalogue(engine)[0]


def displayed_selection(message, choices):
    """Bind a whole dish name to the displayed order, leaving mixed requests intact."""
    phrase = " ".join(message.casefold().split()).strip(" .!,")
    phrase = phrase.removeprefix("please ").removesuffix(" please").rstrip(",")
    phrase = re.sub(r"^(?:select|choose|pick|i want|i'll take|go with) ", "", phrase)
    phrase = phrase.removeprefix("the ")
    matches = []
    for position, item in enumerate(choices, 1):
        name = item["dish_name"].casefold()
        if phrase in {
            name,
            name.partition("(")[0].strip(),
            name.replace("(", "").replace(")", ""),
        }:
            matches.append(position)
    if len(matches) > 1:
        return Intent(goal="clarify")
    if matches:
        return Intent(goal="select", ordinal=matches[0])
    return None


def named_food(s, labels):
    """A plain catalogue name is a lookup. Never grant edit authority here."""
    phrase = re.sub(
        r"^(?:please |i want |show me |find me |i would like )", "", s.strip(" .!?")
    )
    phrase = phrase.removesuffix(" please")
    return phrase if phrase in labels else None


QUANTITY_QUESTION = "Which cart item should I change?"


def opening_question(message):
    """An unqualified preference or count cannot identify a new order."""
    phrase = message.strip(" .!?").removesuffix(" please")
    if re.fullmatch(
        r"(?:i want |i'd like |give me |get me )?(?:something|anything) (?:good|nice|tasty|delicious|yummy)",
        phrase,
    ):
        return "What kind of food would you like, or do you have a budget in mind?"
    if re.fullmatch(
        rf"(?:make|set|change) (?:it|that) (?:to )?(?:{'|'.join(NUMBERS)}|\d+)", phrase
    ):
        return QUANTITY_QUESTION


def bill_question(s, cart):
    """An explicit hypothetical final quantity is a read-only quote."""
    if len(cart) != 1 or not re.search(r"\b(?:bill|cost|price|how much|total)\b", s):
        return None
    match = re.fullmatch(
        r"(?:is the (?:bill|price|total) going to change|how much(?: would it cost)?|what would it cost) if (?:i|we|you) (?:make|set|change) it (?:to )?([a-z]+|\d+)",
        s,
    )
    if match:
        value = match[1]
        n = (
            int(value)
            if value.isdecimal()
            else next(
                (i for i, p in enumerate(NUMBERS, 1) if re.fullmatch(p, value)), None
            )
        )
        if n and value not in {"another", "do"}:
            return validate(
                s, Intent(goal="quote", focus=True, operation="set", quantity=n)
            )


def dish_fragment(phrase):
    """Remove only explicit filter clauses. The validator still checks the full request."""
    phrase = re.sub(r"\b(?:under|below|up to|less than)\s*₹?\s*\d+\b", " ", phrase)
    phrase = re.sub(
        r"\b(?:that )?(?:arrives? |delivered )?(?:in|within) \d+ min(?:utes?)?\b",
        " ",
        phrase,
    )
    phrase = re.sub(
        rf"\b(?:no|without|avoid|exclude)\s+(?:{'|'.join(ALLERGIES.values())})\b",
        " ",
        phrase,
    )
    phrase = re.sub(rf"(?:,\s*)?(?<![\w-])(?:i am |i'm )?(?:{VEG})\s*$", "", phrase)
    phrase = re.sub(r"^(?:something|anything) (?:spicy|mild)\b", "", phrase)
    return phrase.strip(" ,.!?")


OPTION_SUFFIX = re.compile(r"\s+(?:options?|choices?|suggestions?)(?: please)?$")
GENERIC = r"(?:suggestions?|recommendations?|ideas?|options?|choices?|specialities|something|anything|food|meals?|lunch|breakfast|dinner|dishes|dish)"
DIET_MEAL = rf"(?:(?:please |can you )?(?:show|find|get|suggest|recommend)(?: me)? )?(?:a |an |some )?(?:light )?(?:{VEG})(?: friendly)? (?:light )?{GENERIC}(?: please)?"
OUTLET = r"(?:order|show(?: me)? (?:options|food)|recommend something|suggest something) from ([\w' -]+? \d{1,5})(?:,? (?:please|(?:whatever|anything|something) (?:they|you) (?:recommend|suggest)|any (?:suggestions|recommendations)))?"


def explicit_search(s):
    """Resolve only complete, unambiguous read-only phrases without model guesses."""
    # A complete browse request stays read-only even after a checkout question.
    meal = re.fullmatch(
        r"(?:(?:show|find|suggest)(?: me)? )?(spicy|mild) (?:food|meals?|dishes|options) "
        r"(under|below|up to|within) \u20b9?\s*(\d{1,9})(?: rupees)?",
        s,
    )
    if meal:
        return validate(
            s,
            Intent(
                goal="browse",
                spice="hot" if meal[1] == "spicy" else "mild",
                limit=int(meal[3]),
                comparator="strict" if meal[2] in {"under", "below"} else "inclusive",
            ),
        )
    # A known exclusion cannot vouch for a second unrecognised free-from clause.
    rest = re.sub(rf"\b(?:{'|'.join(ALLERGIES.values())})[ -]free\b", "", s)
    if re.search(r"\b[\w-]+[ -]free\b|\bfree (?:of|from)\b", rest):
        raise ValueError("unsupported exclusion")
    if re.fullmatch(r"(?:something |anything )?(?:spicier|more spicy)", s):
        return Intent(goal="browse", spice="hot")
    if re.fullmatch(DIET_MEAL, s):
        return validate(s, Intent(goal="browse", veg_only=True))
    match = re.fullmatch(OUTLET, s)
    if match and not re.search(
        r"\b(?:under|below|within|budget|at most|up to|without|avoid|no|add|cancel|instead|and|or|for|minutes?)\b",
        match[1],
    ):
        return validate(s, Intent(goal="browse", restaurant_name=match[1]))


def search_evidence(message, proposal, display):
    """Scope a rejected menu label to a read-only change of dish.

    The model supplies the new target. Only a literal reference to a displayed
    dish can be set aside. Leave dietary clauses for the normal policy checks.
    """
    if proposal.goal != "browse" or not display:
        return message
    text = message.casefold().replace("’", "'")
    labels = set()
    for card in display:
        family = card.get("dish_name", "").partition("(")[0].casefold().split()
        labels.update(" ".join(family[i:]) for i in range(len(family)))
    for label in sorted(labels, key=len, reverse=True):
        if re.search(rf"\b(?:{'|'.join(ALLERGIES.values())}|{VEG})\b", label):
            continue
        dish = re.escape(label)
        rejection = re.search(
            rf"\b(?:(?:not|no|don'?t want|do not want)\s+(?:the\s+)?{dish}|{dish}\s+nahin?)\b",
            text,
        )
        if not rejection:
            continue
        remaining = text[: rejection.start()] + " " + text[rejection.end() :]
        target = (proposal.query or "").casefold()
        if (
            not target
            or target in label
            or not re.search(rf"(?<!\w){re.escape(target)}(?!\w)", remaining)
        ):
            raise ValueError("Missing distinct replacement search target")
        return remaining.strip(" ,.!?")
    return message


def grounded_search(s, proposal, words):
    """Keep unknown named foods. Remove only entire generic or dietary fragments."""
    s = s.casefold()
    if (
        proposal.goal == "add"
        and proposal.query
        and proposal.ordinal == 1
        and proposal.quantity in (None, 1)
    ):
        name = re.escape(proposal.query.casefold())
        if re.fullmatch(rf"(?:add )?(?:ek|one) {name}(?: add(?: kar do)?)?", s):
            return proposal.model_copy(update={"ordinal": None, "quantity": 1})
    if proposal.goal not in {"browse", "compare"} or proposal.restaurant_name:
        return proposal
    query = (proposal.query or "").casefold().strip()
    if query and query not in s:
        raise ValueError("ungrounded dish")
    if query and query not in words:
        query = dish_fragment(query)
        query = OPTION_SUFFIX.sub("", query)
    if re.search(r"\bhot (?:options?|choices?|food|meals?)\b", s) and not re.search(
        r"\bnot hot\b", s
    ):
        proposal = proposal.model_copy(update={"spice": "hot"})
        if query == "hot":
            query = ""
    residual = re.sub(rf"\b(?:{'|'.join(ALLERGIES.values())})[ -]free\b", "", query)
    residual = re.sub(
        rf"\b(?:{VEG}|{GENERIC}|light|any|some|a|an)\b", "", residual
    ).strip(" ,.!?")
    # A filter repeated as the entire remaining query is not a dish name.
    if query and (not residual or residual == proposal.spice) and query not in words:
        query = ""
    # An explicit lookup survives a model omission even for absent menu items.
    literal = re.fullmatch(
        r"(?:show|find|list|search for|recommend|suggest)(?: me)? (?:(?:a|an|some|the) )?(?:(?:veg|vegetarian) )?([a-z]+(?: [a-z]+){0,4}?)(?: please)?",
        s,
    )
    if literal and not query and not proposal.ordinal:
        phrase = re.sub(rf"^(?:{'|'.join(SORTS)})\s+", "", literal[1])
        if phrase not in words:
            phrase = OPTION_SUFFIX.sub("", phrase)
        # Preserve an unknown named dish. Availability is determined only by search.
        generic = rf"{GENERIC}|{VEG}|mild|spicy|cheapest|fastest|these|those|them|more|it|light|quick|some|a|an|hot|low|heat|please|less|not"
        if phrase in words or (
            not re.search(
                r"\b(?:no|without|avoid|exclude|allergic|bina|free|under|below|within|portions?|plates?|servings?|for|from|two|three|four|five|one)\b",
                phrase,
            )
            and not all(re.fullmatch(generic, t) for t in phrase.split())
        ):
            query = phrase
    return proposal.model_copy(
        update={"query": query or None, "veg_only": vegetarian(s)}
    )


def comparison_size(s):
    """Return the requested prefix length for a comparison of displayed dishes."""
    match = re.fullmatch(
        r"(?:(?:can|could|would) you )?(?:please )?compare (?:the )?first "
        r"(two|three|2|3)(?: options| dishes| items| choices)?(?: for me)?(?: please)?",
        s.strip(" .!?"),
    )
    if match:
        return 2 if match[1] in {"two", "2"} else 3


def display_reference(s, display):
    """Resolve a comparison against server-held totals, declining ties and missing data."""
    # A collective reference describes the set on screen, never an item index
    # or permission to apply that many cart edits.
    group = re.fullmatch(
        rf"(?:show |compare )?(both|all)(?: (\d+|{'|'.join(NUMBERS)}))?"
        r"(?: of)?(?: them| those| these| options| dishes| items)?(?: please)?",
        s,
    )
    if group:
        size = len(display)
        count = group[2]
        matches = (
            not count
            or count == str(size)
            or (0 < size <= len(NUMBERS) and re.fullmatch(NUMBERS[size - 1], count))
        )
        if group[1] == "both":
            matches = size == 2 and not count
        if matches and size > 1 and all("total" in c for c in display):
            return Intent(goal="compare")
        return Intent(goal="clarify")
    if count := comparison_size(s):
        return Intent(
            goal="compare"
            if len(display) >= count and all("total" in c for c in display[:count])
            else "clarify"
        )
    match = re.fullmatch(
        r"(add|show|select) (?:the )?(cheaper|cheapest) (?:one|option|dish)", s
    )
    if not match:
        return None
    if match[2] == "cheaper" and len(display) != 2:
        return Intent(goal="clarify")
    return lowest_total(display, add=match[1] == "add")


def lowest_total(display, *, add=False):
    """Resolve only unique minima from the server's displayed prices."""
    if len(display) < 2 or any("total" not in c for c in display):
        return Intent(goal="clarify")
    prices = [c["total"] for c in display]
    if prices.count(min(prices)) != 1:
        return Intent(goal="clarify")
    return Intent(
        goal="add" if add else "select",
        ordinal=prices.index(min(prices)) + 1,
    )
