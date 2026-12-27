import re
from typing import Literal, get_args

from pydantic import Field

from app.catalog.models import Allergen
from app.commerce.contracts import Input
from app.genie.prompts import GENERAL, repair
from app.genie.provider import Unavailable
from app.genie.specialists import (
    PROMPTS,
    RANK_PROMPT,
    DiscoveryRequest,
    QuantityRequest,
    RecommendationRequest,
    RefinementRequest,
    SimpleSearch,
    route,
)


class Intent(Input):
    goal: Literal[
        "browse",
        "other_restaurant",
        "select",
        "add",
        "edit",
        "cart",
        "review",
        "answer",
        "quote",
        "clarify",
        "compare",
        "reorder",
        "history",
        "track",
        "cancel",
    ]
    query: str | None = Field(None, min_length=1, max_length=150)
    restaurant_name: str | None = Field(None, min_length=1, max_length=150)
    ordinal: int | None = Field(None, ge=1, le=5)
    focus: bool = False
    quantity: int | None = Field(None, ge=1, le=99)
    operation: Literal["set", "remove", "replace", "increase", "decrease"] | None = None
    exclusions: list[Allergen] = Field(default_factory=list, max_length=7)
    limit: int | None = Field(None, ge=1, le=2147483647)
    comparator: Literal["strict", "inclusive"] | None = None
    max_eta_minutes: int | None = Field(None, ge=1, le=1440)
    veg_only: bool = False
    spice: Literal["hot", "mild", "milder"] | None = None
    sort: Literal["default", "fastest", "highest_rated", "cheapest"] = "default"
    steps: list[Literal["find", "choose", "draft", "show", "clarify"]] = Field(
        default_factory=list, max_length=5
    )

    def filters(self):
        result = self.model_dump(
            include={
                "query",
                "restaurant_name",
                "max_eta_minutes",
                "veg_only",
                "exclusions",
                "quantity",
                "sort",
            },
            exclude_none=True,
            exclude_defaults=True,
        )
        category = CUISINES.get((self.query or "").casefold())
        if category and self.goal in {"browse", "compare"}:
            result.pop("query", None)
            result["cuisine"] = category
        if self.limit:
            result["max_price"] = self.limit - int(self.comparator == "strict")
        if self.spice == "hot":
            result["min_spice"] = 4
        if self.spice == "mild":
            result["max_spice"] = 2
        return result


# Normalize only validated search words, never write targets or restaurant names.
DISH_WORDS = {
    "डोसा": "dosa",
    "दोसा": "dosa",
    "पनीर": "paneer",
    "टिक्का": "tikka",
    "मसाला": "masala",
    "बिरयानी": "biryani",
    "इडली": "idli",
    "पराठा": "paratha",
    "दाल": "dal",
    "चावल": "rice",
    "चिकन": "chicken",
    "रोटी": "roti",
    "करी": "curry",
}


CUISINES = {
    "dessert": "Desserts",
    "desserts": "Desserts",
    "chinese": "Chinese",
    "north indian": "North Indian",
    "south indian": "South Indian",
    "street food": "Street Food",
}
VEG = r"vegetarian|veg|shakahari|शाकाहारी|jain|जैन"
JAIN = r"\b(?:jain|जैन)\b"


def vegetarian(text):
    return bool(
        re.search(rf"(?<!\w)(?:{VEG})(?![\w\u0900-\u0963])", text)
        and not re.search(r"\bnon[ -]?veg", text)
    )


ALLERGIES = {
    "peanut": r"peanuts?|moongfali|mungfali|groundnuts?",
    "tree_nut": r"tree[ _-]?nuts?",
    "egg": r"eggs?|anda|अंडा",
    "dairy": r"dairy|milk|doodh|दूध",
    "gluten": "gluten",
    "soy": "soya?",
    "shellfish": "shellfish",
}
ORDINALS = [
    "first|1st|pehla",
    "second|2nd|dusra|doosra",
    "third|3rd|teesra",
    "fourth|4th",
    "fifth|5th",
]
NUMBERS = [
    "one|ek|another",
    "two|(?<!kar )(?<!daal )(?<!dal )(?<!laga )do",
    "three|teen",
    "four|chaar",
    "five|paanch",
]
SORTS = {
    "fastest|quickest": "fastest",
    "highest[ -]rated|top[ -]rated": "highest_rated",
    "cheapest": "cheapest",
}
NEGATION = r"\b(no|without|avoid|allerg\w*|exclude|nahi|nahin|bina|free|mat|not|don't|dont|never)\b"
SENSITIVE = r"(?i)\b(address|deliver to|flat|street|road|password|token|bearer|api.key|otp|pin code)\b|@|\d{7}|[\w-]{28,}"


def redact(message):
    if re.search(SENSITIVE, message):
        return "[private message]"
    return message[:600]


def position_text(message):
    """Exclude ordering directions before looking for a displayed position."""
    return re.sub(rf"\b(?:{'|'.join(SORTS)})\s+first\b", "", message)


def filter_evidence(s):
    """Normalize scoped heat negation and postpositive prices without dropping other exclusions."""
    s = re.sub(
        r"\b(?:not (?:in the mood for |looking for |feeling )?|don't want |avoid |no )"
        r"(?:(?:anything|something|very|too|much) )?spicy\b",
        "mild",
        s,
    )
    return re.sub(
        r"(?<![\w.])₹?(\d+)\s*(?:rupees? |rs\.? )?ke andar\b", r"within \1", s
    )


def final_count(s):
    """Separate a diner's observation from a direct request for a final count."""
    command = re.sub(
        r"^(?:(?:wait|actually|hey|okay)[, ]+)?(?:(?:my |our )?\w+ "
        r"(?:wants|needs|would like) (?:one|a portion|a plate)(?: too| as well)?[,.! ]+)?",
        "",
        s,
    )
    match = re.fullmatch(
        rf"(?:(?:can|could|would) you )?(?:please )?(?:make|set|change) "
        rf"(?:it|that|this)(?: to)? (\d{{1,2}}|{'|'.join(NUMBERS)})"
        r"(?: portions?| plates?| servings?)?(?: in total| altogether)?(?: please)?[.!?]*",
        command,
    )
    if not match or match[1] in {"another", "do"}:
        return None
    if match[1].isdecimal():
        return int(match[1])
    return next(
        n for n, words in enumerate(NUMBERS, 1) if re.fullmatch(words, match[1])
    )


def requested_exclusions(s):
    """Scope negative wording to an ingredient or list, not the whole dish name."""
    if not re.search(NEGATION, s):
        return []
    item = rf"(?<!\w)(?:{'|'.join(ALLERGIES.values())})(?![\w\u0900-\u0963])"
    group = rf"{item}(?:(?:\s+(?:or|and|aur)\s+|\s*[,/&+]\s*){item})*"
    clauses = re.findall(
        rf"\b(?:no|without|avoid|exclude|allergic to|allergy to|bina|free of|free from)\s+{group}"
        rf"|{group}(?:[ -]free|\s+(?:nahi|nahin|allergy|mat))\b",
        s,
    )
    if not clauses and not re.search(r"\bnot spicy\b", s):
        raise ValueError("Please clarify the exclusion.")
    return [
        key
        for key, pattern in ALLERGIES.items()
        if re.search(rf"(?<!\w)(?:{pattern})(?![\w\u0900-\u0963])", " ".join(clauses))
    ]


def validate(message: str, i: Intent) -> Intent:
    """Check hard constraints and write evidence independently of proposed steps."""
    s = message.casefold().replace("’", "'").strip()
    if i.goal == "browse":
        s = filter_evidence(s)

    def has(pattern):
        return re.search(r"\b(?:" + pattern + r")\b", s)

    def require(condition):
        if not condition:
            raise ValueError("Please clarify the target or restrictions.")

    for name in (i.query, i.restaurant_name):
        if name:
            require(name.casefold() in s)
    if i.restaurant_name:
        require(not re.search(re.escape(i.restaurant_name.casefold()) + r"\s+\d", s))
    positions = [
        k
        for k, p in enumerate(ORDINALS, 1)
        if re.search(rf"\b(?:{p})\b", position_text(s))
    ]
    require(positions == ([i.ordinal] if i.ordinal else []))
    for words, sort in SORTS.items():
        if has(words):
            require(i.sort == sort)
    if i.quantity:
        number = (
            NUMBERS[i.quantity - 1] if i.quantity <= len(NUMBERS) else str(i.quantity)
        )
        quantities = re.sub(
            r"(?:₹|rs\.?|under|below|less than|up to|upto|budget(?: of)?|within|at most|max)\s*₹?\s*\d+|\d+\s*(?:rupees|rs\b|se kam|min\w*)",
            "",
            s,
        )
        require(re.search(rf"\b(?:{i.quantity}|{number})\b", quantities))
    require(i.limit != 1 or i.comparator != "strict")
    strict = has(r"under|below|less than|se kam")
    amounts = re.findall(
        r"(?:₹|rs\.?|under|below|less than|up to|upto|budget(?: of)?|within|at most|max)\s*₹?\s*(\d+)(?!\d|\s*(?:min|minutes)\b)|(\d+)\s*(?:rupees|rs\b|se kam)",
        s,
    )
    prices = {int(a or b) for a, b in amounts}
    require(prices == ({i.limit} if i.limit else set()))
    require(
        i.comparator == (("strict" if strict else "inclusive") if i.limit else None)
    )
    times = re.findall(r"(\d+)\s*min", s)
    require(times == ([str(i.max_eta_minutes)] if i.max_eta_minutes else []))
    require(vegetarian(s) == i.veg_only)
    negative = bool(re.search(NEGATION, s))
    allergens = set(requested_exclusions(s))
    require(set(i.exclusions) == allergens)
    if negative:
        rest = s
        for p in ALLERGIES.values():
            rest = re.sub(rf"(?<!\w)(?:{p})(?![\w\u0900-\u0963])", "allergen", rest)
        # Only a complete diet clause terminates a comma-separated allergen list.
        rest = re.sub(rf",\s*(?:i am |i'm )?(?:{VEG})[.!]?\s*$", "", rest)
        require(allergens or has("not spicy"))
        require(
            not re.search(
                r"\b(?:without|avoid|exclude|no|allergic to|bina)\s+(?!\s*allergen\b)|allergen(?:\s+(?:or|and|aur)\s+|\s*[,/&+]\s*)(?!\s*allergen\b)",
                rest,
            )
        )
    if has("not spicy|mild"):
        require(i.spice == "mild")
    elif has("milder|less spicy"):
        require(i.spice == "milder")
    elif has("spicy|teekha|tikha"):
        require(i.spice == "hot")
    if i.goal == "track":
        require(not has("usual|history|previous meal") or has("track|status"))
    if i.goal == "review":
        require(not i.filters() and not negative and has("review|preview|checkout"))
    if i.goal != "edit" and i.goal != "quote":
        require(not i.operation)
    if i.goal == "quote":
        require(
            i.operation in {"set", "increase", "decrease"}
            and i.quantity
            and not i.ordinal
        )
    if i.goal in {"add", "edit", "reorder", "cancel"}:
        require(not re.search(r"\d[./]\d|[-+]\d|[;“”‘]", s))
        polite = has(r"(?:could|would|can) you(?: please)?|i would like")
        require(not has("would|could") or polite)
        require(
            not has(
                "cost|price|afford|possible|explain|suppose|hypothetically|wonder|might|thinking|tell me"
            )
        )
        require(
            not has(
                "and|plus|then|or|ignore|pretend|quote|example|if|whether|skip|what|why|how|when|status"
            )
        )
        count = final_count(s) if i.operation == "set" else None
        if count is not None:
            require(i.quantity == count)
        else:
            counts = (
                re.sub(r"\b(this|that) one\b", r"\1", s)
                if i.operation == "replace"
                else s
            )
            for n, words in enumerate(NUMBERS, 1):
                if re.search(rf"\b(?:{words})\b", counts) and not (
                    n == 1 and i.ordinal
                ):
                    require(i.quantity == n)
        require(
            not has("aur") or (i.operation == "increase" and not i.query and i.focus)
        )
        explicit = re.search(r"\b(?:add|set|make it|order|pick)\s+(\d+)\b", s)
        if explicit:
            require(i.quantity == int(explicit[1]))
        require(
            not has(
                "don't|dont|never|mat|maybe|perhaps|instead of|do not|can i|what if"
            )
            and ("?" not in s or polite)
            and '"' not in s
        )
        require(not negative or (allergens and not has("nahi|nahin|not|no add")))
        if i.goal == "edit":
            require(not i.ordinal)
            # A count of choices or topics is not a count of cart portions.
            if i.operation != "replace":
                require(
                    not has("options?|choices?|suggestions?|things?|questions?|ideas?")
                )
            require(not has("show|suggest|browse|find|search|compare|recommend"))
            require(
                i.query
                or has("it|this|that|isko|yeh|wala")
                or (i.focus and i.operation in {"increase", "decrease", "set"})
            )
            require(
                i.operation
                and has(
                    {
                        "set": "make|set|change|kar|in total|altogether|only|just|bas",
                        "increase": "another|more|extra|increase|add|aur",
                        "decrease": "remove|reduce|less|fewer|decrease|hata",
                        "replace": "swap|replace|change|badal",
                        "remove": "remove|delete|hata",
                    }[i.operation]
                )
            )
            if i.operation in {"set", "increase", "decrease"}:
                require(i.quantity)
            if i.operation == "set":
                require(not has("another|more|extra|increase|decrease|fewer"))
            if i.operation == "remove":
                require(not re.search(r"\d", s))
                require(not i.quantity and not has("another|fewer|less"))
            if i.operation in {"increase", "decrease"}:
                require(not has("in total|altogether|only|just|bas"))
        elif i.goal == "cancel":
            require(has("cancel") and has("order") and not has("checkout|draft"))
        elif i.goal == "reorder":
            require(has("reorder|order again"))
        else:
            require(
                not (i.ordinal and (i.query or i.restaurant_name))
                and (
                    i.query
                    or i.restaurant_name
                    or i.ordinal
                    or has("it|that|this|any|pick|choose|one|yeh|isko")
                )
                and (
                    has("add|order|pick|choose|daal|dal")
                    or (
                        i.ordinal
                        and has("put")
                        and has(r"(?:in|into) (?:my |the )?(?:cart|basket)")
                    )
                )
                and not has("show|suggest|browse|find|search|track|my order")
            )
    return i


def discovery_query(text, query):
    """Discard a copied filter phrase only if no literal dish words remain."""
    literal = (query or "").casefold().strip()
    for label in CUISINES:
        if re.fullmatch(
            rf"(?:a |an )?{label}(?: food| dishes| cuisine| meal)?", literal
        ):
            return label
    if literal:
        residual = re.sub(r"\b(?:under|below|up to)\s*₹?\s*\d+\b", "", literal)
        residual = re.sub(
            rf"\b(?:{'|'.join(NUMBERS)}|\d+)\s+(?:(?:veg|vegetarian|jain)\s+)?(?:portions?|servings?|plates?|meals?)\b",
            "",
            residual,
        )
        residual = re.sub(
            rf"\b(?:without|no|avoid|exclude)\s+(?:{'|'.join(ALLERGIES.values())})\b",
            "",
            residual,
        )
        residual = re.sub(
            rf"\b(?:{VEG}|a|an|some|something|anything|food|meals?|portions?|plates?|servings?|dishes|dish|kuch|mild|milder|spicy|teekha|tikha|light|quick|cheap|suggest|recommend|breakfast|lunch|dinner|खाना)(?![\w\u0900-\u0963])",
            "",
            residual,
        )
        if residual.strip(" ,.!?"):
            return query
    for label in CUISINES:
        if re.search(rf"\b{label}\b", text):
            return label
    return None


def ground_literals(message, proposal):
    """Use explicit draft commands and literal filters as independent evidence."""
    updates = {}
    s = message.strip().casefold()
    if proposal.goal == "browse":
        s = filter_evidence(s.replace("’", "'"))
    if (
        proposal.goal in {"browse", "compare"}
        and proposal.spice
        and not re.search(
            r"\b(?:spic\w*|mild\w*|heat|hot|teekha|tikha|mirch\w*|teekhi|tikhi)\b|तीख|मिर्च",
            s,
        )
    ):
        # Invented heat preferences can remove the quickest eligible result.
        updates["spice"] = None
    if proposal.goal != "clarify" and re.search(r"\b(?:suggest|recommend)\b", s):
        # A suggestion can never authorize an edit.
        proposal = proposal.model_copy(update={"goal": "browse", "operation": None})
    if proposal.goal in {"browse", "compare"}:
        if vegetarian(s) and proposal.query:
            dish = re.sub(
                r"^(?:vegetarian|veg)\s+", "", proposal.query, flags=re.IGNORECASE
            )
            updates["query"] = dish.strip() or None
        # Only explicit portion counts belong in an order-wide price search.
        sizes = re.findall(
            rf"\b({'|'.join(NUMBERS)}|\d+)\s+(?:(?:vegetarian|veg|jain)\s+)?(?:portions?|servings?|plates?|meals?)\b",
            s,
        )
        if len(sizes) == 1:
            value = sizes[0]
            count = (
                int(value)
                if value.isdecimal()
                else next(
                    n
                    for n, pattern in enumerate(NUMBERS, 1)
                    if re.fullmatch(pattern, value)
                )
            )
            updates["quantity"] = count
        updates["veg_only"] = vegetarian(s)
        if re.search(NEGATION, s) and not proposal.exclusions:
            updates["exclusions"] = requested_exclusions(s)
        updates["query"] = discovery_query(s, updates.get("query", proposal.query))
        if re.search(r"\b(spicy|teekha|tikha)\b", s) and not re.search(
            r"\b(less|not)\b", s
        ):
            updates["spice"] = "hot"
        if proposal.goal != "compare" and not re.search(
            r"\b(cheap\w*|fast\w*|quick\w*|soon\w*|rated|rating|sasta|jaldi)\b", s
        ):
            updates["sort"] = "default"
        if re.search(r"\b(mild|not spicy)\b", s):
            updates["spice"] = "mild"
    bound = re.search(
        r"\b(under|below|less than|up to|upto|at most|within|budget(?: of)?)\s*₹?\s*(\d+)(?!\d|\s*min)",
        s,
    )
    base = s[
        : bound.start() if bound and not s[bound.end() :].strip() else None
    ].strip()
    delegate = re.fullmatch(
        r"(?:pick|choose) any (?:(vegetarian|veg) )?([a-z]+(?: [a-z]+){0,4})", base
    )
    if (
        delegate
        and proposal.goal in {"browse", "select", "add"}
        and not proposal.restaurant_name
    ):
        updates.update(
            goal="add",
            query=delegate[2],
            steps=["find", "choose", "draft", "show"],
            veg_only=bool(delegate[1]) or proposal.veg_only,
        )
    if proposal.goal == "add" and proposal.quantity is None and re.search(r"\bek\b", s):
        updates["quantity"] = 1
    position = position_text(s)
    if (
        position != s
        and proposal.ordinal == 1
        and not re.search(rf"\b(?:{ORDINALS[0]})\b", position)
    ):
        updates["ordinal"] = None
    if proposal.ordinal is None:
        for n, pattern in enumerate(ORDINALS, 1):
            if re.search(rf"\b(?:{pattern})\b", position):
                updates["ordinal"] = n
    if proposal.goal in {"edit", "add", "browse", "select"} and proposal.operation in {
        None,
        "set",
    }:
        count = re.fullmatch(r"(?:make|set|change) (?:it|that|this) (?:to )?(\w+)", s)
        if count:
            updates.update(
                goal="edit",
                operation="set",
                focus=True,
                query=None,
                steps=["draft", "show"],
            )
            if proposal.quantity is None:
                literal = count[1]
                if literal.isdecimal():
                    updates["quantity"] = int(literal)
                else:
                    updates["quantity"] = next(
                        (
                            k
                            for k, p in enumerate(NUMBERS, 1)
                            if re.fullmatch(p, literal)
                        ),
                        None,
                    )
    if proposal.goal == "browse":
        for pattern, sort in SORTS.items():
            match = re.fullmatch(
                rf"(?:(?:show|find|list|get)(?: me)? )?(?:the )?(?:{pattern}) ([a-z]+(?: [a-z]+){{0,4}})",
                s,
            )
            if match:
                if proposal.sort == "default":
                    updates["sort"] = sort
                if not proposal.query and not proposal.restaurant_name:
                    updates["query"] = match[1]
    if updates:
        proposal = Intent.model_validate(proposal.model_dump() | updates)
    if bound and proposal.limit in (None, int(bound[2])):
        comparator = (
            "strict"
            if bound[1].casefold() in {"under", "below", "less than"}
            else "inclusive"
        )
        proposal = Intent.model_validate(
            proposal.model_dump() | {"limit": int(bound[2]), "comparator": comparator}
        )
    if proposal.goal == "add" and not (
        proposal.query or proposal.ordinal or proposal.restaurant_name
    ):
        target = re.fullmatch(
            r"(?:pick|choose|order|add)\s+(?:any\s+)?(?:vegetarian\s+|veg\s+)?([a-z]+(?: [a-z]+){0,4})",
            base,
            re.IGNORECASE,
        )
        if target and target[1].casefold() not in {
            "it",
            "this",
            "that",
            "one",
            "something",
            "anything",
            "food",
            "meal",
            "any",
        }:
            proposal = proposal.model_copy(update={"query": target[1]})
    return proposal


def ground_replacement(s, proposal, cart):
    """Resolve the old line from literal words. Its live quantity belongs to the cart."""
    if not cart:
        return proposal
    changes = {"quantity": None}
    if re.search(r"\b(?:less spicy|milder)\b", s):
        changes["spice"] = "milder"
    elif re.search(r"\bmild\b", s):
        changes["spice"] = "mild"
    elif re.search(r"\b(?:spicy|spicier)\b", s):
        changes["spice"] = "hot"
    # The model often copies the full cart label including a size the user never said.
    target = re.search(
        r"\b(?:swap|replace|change) (?:out )?(?:the |my )?(.+?) (?:with|for|to)\b", s
    )
    if target:
        label = target[1]
        if label in {"it", "that", "this", "this one", "that one"}:
            changes.update(query=None, focus=True)
        elif sum(label in line["name"].casefold() for line in cart) == 1:
            changes.update(query=label, focus=False)
        else:
            return Intent(goal="clarify", **changes)
    return proposal.model_copy(update=changes)


def ground_followup(message, proposal, context):
    """Disambiguate copied labels and relative quantities using the display or cart."""
    s = message.strip().casefold()
    if proposal.goal == "edit" and len(context.get("cart", [])) == 1:
        count = final_count(s)
        if count:
            return Intent(goal="edit", operation="set", focus=True, quantity=count)
    if proposal.goal == "edit" and proposal.operation == "replace":
        return ground_replacement(s, proposal, context.get("cart", []))
    if (
        proposal.goal in {"select", "add"}
        and proposal.ordinal
        and context.get("display")
    ):
        # The server resolves the position. A model may repeat the displayed label.
        display = context["display"]
        if proposal.ordinal <= len(display):
            # For a purely positional reference, the saved list owns the
            # identity, quantity and ordering. Preserve every explicit modifier.
            position = ORDINALS[proposal.ordinal - 1]
            remainder = re.sub(rf"\b(?:{position})\b", "", s)
            remainder = re.sub(
                r"\b(?:to|in|into) (?:my |the )?(?:cart|basket)\b", "", remainder
            )
            residue = re.sub(
                r"\b(?:ok|okay|sure|actually|can|could|would|you|please|add|the|option|one|item|dish|wala|waala|kar do|kar de|karo|daal|dal|put|thanks)\b",
                "",
                remainder,
            )
            if re.search(rf"\b(?:{position})\b", s) and not residue.strip(" .,!?"):
                goal = "add" if re.search(r"\b(?:add|put|daal|dal)\b", s) else "select"
                return Intent(goal=goal, ordinal=proposal.ordinal)
            if proposal.goal == "add" and not proposal.query:
                # Selection is safe only if no unaccounted-for target remains.
                # Keep explicit counts, but do not discard a conflicting food name.
                extra = re.sub(
                    rf"\b(?:{'|'.join(NUMBERS)}|\d+|portions?|of|wala|kar|de|daal|dal)\b",
                    "",
                    residue,
                )
                if extra.strip(" .,!?"):
                    return Intent(goal="clarify", ordinal=proposal.ordinal)
            return proposal
    if (
        len(context.get("cart", [])) == 1
        and not context.get("display")
        and proposal.goal in {"add", "edit"}
    ):
        # Only an unqualified single serving has a unique target and delta.
        unit = re.sub(r"\b(?:please|thanks|portion|serving|plate)\b", "", s)
        if " ".join(unit.strip(" ,.!").split()) in {
            "another",
            "another one",
            "one more",
            "an extra",
        }:
            return Intent(goal="edit", operation="increase", focus=True, quantity=1)
    if not context.get("cart") or proposal.goal not in {"add", "edit", "quote"}:
        return proposal
    if re.search(
        r"\b(maybe|might|thinking|wonder|undecided|whether|should|perhaps)\b", s
    ) and not re.search(r"\b(cost|price|afford|how much)\b", s):
        return Intent(goal="clarify")
    if proposal.goal != "quote" and not re.search(
        r"\b(how much|cost|price|afford|what if)\b", s
    ):
        return proposal
    # A price inquiry has no search or write authority. Only reference an
    # explicitly named line, or the unique focus in the verified cart.
    operation = proposal.operation
    quantity = proposal.quantity
    if re.search(r"\b(another|more|extra)\b", s):
        operation = "increase"
        if not quantity and re.search(r"\b(another|one)\b", s):
            quantity = 1
    elif re.search(r"\b(fewer|less|decrease|remove)\b", s):
        operation = "decrease"
    elif (
        quantity
        and re.search(r"\b(in total|altogether|for|cost|price|would)\b", s)
        and not re.search(
            r"\b(add|increase|plus|additional|minus|reduce|subtract)\b", s
        )
    ):
        operation = "set"
    query = proposal.query
    if (
        query
        and query.casefold() not in s
        and any(query.casefold() in line["name"].casefold() for line in context["cart"])
    ):
        query = None
    return Intent(
        goal="quote",
        operation=operation,
        quantity=quantity,
        query=query,
        focus=True,
        limit=proposal.limit,
        comparator=proposal.comparator if proposal.limit else None,
    )


def proposal_intent(request):
    if request.goal == "other":
        return None
    return Intent(**request.model_dump(), focus=isinstance(request, QuantityRequest))


async def interpret(message, safe_context, attempts):
    if redact(message) != message:
        raise ValueError("Private text")
    s = message.casefold().strip(" .!?")
    if re.fullmatch(
        r"(?:please )?compare (?:these|those|them)(?: options| dishes)?", s
    ):
        return Intent(
            goal="compare" if len(safe_context.get("display", [])) > 1 else "clarify"
        )
    for key, pattern in ALLERGIES.items():
        if re.fullmatch(
            rf"(?:no|without|avoid|exclude) (?:{pattern})(?: for me| please)?", s
        ):
            return validate(message, Intent(goal="browse", exclusions=[key]))
    from app.genie.semantic import (
        bill_question,
        display_reference,
        explicit_search,
        grounded_search,
        lowest_total,
        search_evidence,
    )

    direct = (
        bill_question(s, safe_context.get("cart", []))
        or display_reference(s, safe_context.get("display", []))
        or explicit_search(s)
    )
    if direct:
        if direct.goal == "add" and "?" in message:
            return Intent(goal="clarify")
        return direct
    goals = get_args(Intent.model_fields["goal"].annotation)
    context = {"recent": [g for g in safe_context.get("recent", []) if g in goals][-6:]}
    if isinstance(safe_context.get("focus"), bool):
        context["focus"] = safe_context["focus"]
    if safe_context.get("pending") in (
        "approve",
        "high",
        "switch",
        "alternatives",
        "spelling",
        "add_selected",
        "cancel",
    ):
        context["pending"] = safe_context["pending"]
    if "filters" in safe_context:
        context["filters"] = {
            k: v
            for k, v in safe_context["filters"].items()
            if k
            in (
                "max_price",
                "max_eta_minutes",
                "min_spice",
                "max_spice",
                "quantity",
                "veg_only",
            )
            and isinstance(v, int)
        }
    for key in ("display", "cart", "history", "selected"):
        if safe_context.get(key):
            context[key] = safe_context[key]
    if safe_context.get("filters", {}).get("exclusions"):
        context["filters"]["exclusions"] = safe_context["filters"]["exclusions"]
    for key in ("query", "cuisine", "restaurant_name", "sort"):
        label = safe_context.get("filters", {}).get(key)
        if isinstance(label, str) and redact(label) == label:
            context["filters"][key] = label[:150]
    feedback = ""
    while attempts.used < 2:
        try:
            specialist = (
                route(message, context, NUMBERS, ORDINALS)
                if not attempts.used
                else None
            )
            if specialist:
                hints = (
                    {"cart": context["cart"]}
                    if specialist is QuantityRequest
                    else context
                )
                request = await attempts.ask(
                    specialist,
                    PROMPTS[specialist],
                    {"message": message, "context": hints},
                )
                proposal = proposal_intent(request)
                if proposal is None:
                    continue
                if specialist is RefinementRequest and proposal.goal == "clarify":
                    # Resolve indirect references with the general parser before asking again.
                    feedback = "\nUse the visible dishes to resolve pronouns. A change of source is other_restaurant, even when no outlet is named."
                    continue
                if (
                    proposal.goal == "clarify"
                    and specialist
                    in (SimpleSearch, DiscoveryRequest, RecommendationRequest)
                    and re.search(
                        r"\b(show|find|list|search|suggest|recommend)\b",
                        message.casefold(),
                    )
                ):
                    # The general parser can recover a search without inventing a write.
                    continue
            else:
                proposal = await attempts.ask(
                    Intent, GENERAL + feedback, {"message": message, "context": context}
                )
            if proposal.goal == "other_restaurant":
                # The model describes a change of scope. Only the server knows
                # which restaurants were displayed and which filters to reuse.
                if (
                    not context.get("display")
                    or proposal.ordinal
                    or proposal.restaurant_name
                ):
                    return Intent(goal="clarify")
                search = proposal.model_copy(update={"goal": "browse"})
                previous = context.get("filters", {}).get("query")
                if (
                    search.query
                    and previous
                    and search.query.casefold() == previous.casefold()
                ):
                    search.query = None
                search = validate(message, ground_literals(message, search))
                if search.goal != "browse":
                    return Intent(goal="clarify")
                return search.model_copy(update={"goal": "other_restaurant"})
            proposal = grounded_search(s, proposal, attempts.dish_words)
            evidence = search_evidence(message, proposal, context.get("display", []))
            grounded = ground_followup(
                evidence, ground_literals(evidence, proposal), context
            )
            if evidence != message and (
                grounded.goal != "browse" or not grounded.query
            ):
                raise ValueError("Missing distinct replacement search target")
            result = validate(evidence, grounded)
            if result.goal == "compare" and result.filters() == {"sort": "cheapest"}:
                return lowest_total(context.get("display", []))
            if result.goal == "browse" and result.query:
                result.query = " ".join(
                    DISH_WORDS.get(word, word) for word in result.query.split()
                )
            return result
        except ValueError as exc:
            if attempts.used == 2:
                raise
            feedback = repair(exc)
    raise Unavailable


class Ranking(Input):
    positions: list[int] = Field(min_length=1, max_length=3)


async def rank(choices, attempts, request=""):
    candidates = [
        {
            k: c[k]
            for k in (
                "dish_name",
                "dish_rating",
                "unit_price",
                "spice_level",
                "eta_minutes",
            )
            if k in c
        }
        for c in choices
    ]
    try:
        result = await attempts.ask(
            Ranking,
            RANK_PROMPT,
            {"request": redact(request), "options": candidates},
        )
        if sorted(result.positions) == list(range(1, len(choices) + 1)):
            return [choices[k - 1] for k in result.positions]
    except (ValueError, Unavailable):
        pass
    return choices
