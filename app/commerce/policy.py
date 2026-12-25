"""Order-wide restrictions, evaluated against each proposed dish."""

from collections.abc import Iterable
from dataclasses import dataclass

from app.catalog.models import Allergen, Dish

MAX_QUANTITY = 99

_ALLOWED = {
    "veg": {"veg"},
    "jain": {"veg"},
    "eggetarian": {"veg", "egg"},
    "nonveg": {"veg", "egg", "nonveg"},
}


@dataclass(frozen=True)
class FoodRules:
    diet: str
    excluded: frozenset[Allergen]
    budget: int

    @property
    def allowed_types(self) -> frozenset[str]:
        return frozenset(_ALLOWED[self.diet])

    def narrow(
        self,
        *,
        veg_only: bool = False,
        exclusions: Iterable[Allergen] = (),
        max_price: int | None = None,
    ) -> "FoodRules":
        return FoodRules(
            "veg" if veg_only and self.diet != "jain" else self.diet,
            self.excluded.union(exclusions),
            self.budget if max_price is None else min(self.budget, max_price),
        )

    def conflicts(
        self,
        dish: Dish,
        *,
        is_open: bool,
        same_city: bool,
        quantity: int = 1,
        other_total: int = 0,
        min_spice: int = 0,
        max_spice: int = 5,
    ) -> list[str]:
        """other_total is the server-computed amount for all other proposed lines."""
        if (
            type(quantity) is not int
            or not 1 <= quantity <= MAX_QUANTITY
            or other_total < 0
        ):
            raise ValueError("Invalid proposal")
        reasons = []
        if not same_city:
            reasons.append("OUT_OF_CITY")
        if not is_open:
            reasons.append("CLOSED")
        if dish.veg_type not in _ALLOWED[self.diet] or (
            self.diet == "jain" and not dish.jain_friendly
        ):
            reasons.append("DIET_CONFLICT")
        if self.excluded.intersection(dish.allergens):
            reasons.append("ALLERGEN_CONFLICT")
        if other_total + dish.price * quantity > self.budget:
            reasons.append("OVER_BUDGET")
        if not min_spice <= dish.spice_level <= max_spice:
            reasons.append("SPICE_MISMATCH")
        return reasons
