from app.catalog.models import Dish


def menu_conflicts(
    dish: Dish,
    diet: str,
    excluded: set[str],
    budget: int,
    is_open: bool,
    same_city: bool,
) -> list[str]:
    """Single-portion menu flags. Cart writes must check the complete proposal."""
    allowed = {
        "veg": {"veg"},
        "jain": {"veg"},
        "eggetarian": {"veg", "egg"},
        "nonveg": {"veg", "egg", "nonveg"},
    }
    reasons = []
    if not same_city:
        reasons.append("OUT_OF_CITY")
    if not is_open:
        reasons.append("CLOSED")
    if dish.veg_type not in allowed[diet] or (
        diet == "jain" and not dish.jain_friendly
    ):
        reasons.append("DIET_CONFLICT")
    if excluded.intersection(dish.allergens):
        reasons.append("ALLERGEN_CONFLICT")
    if dish.price > budget:
        reasons.append("OVER_BUDGET")
    return reasons
