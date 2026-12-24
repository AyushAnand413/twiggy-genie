from pydantic import BaseModel, ConfigDict, Field

from app.catalog.models import Allergen, Dish, RestaurantID


class MenuFilters(BaseModel):
    model_config = ConfigDict(extra="forbid")
    max_price: int | None = Field(
        None, gt=0, description="Inclusive maximum price in whole rupees per portion."
    )
    min_spice: int | None = Field(
        None, ge=0, le=5, description="Inclusive minimum spice level from 0 to 5."
    )
    veg_only: bool = Field(
        False, description="Show only vegetarian dishes. Saved diet rules still apply."
    )
    exclusions: list[Allergen] = Field(
        default_factory=list,
        description="Extra allergens to flag in addition to the saved exclusions. Conflicting rows remain visible as ineligible.",
    )


class MenuQuery(MenuFilters):
    # MCP sends typed JSON. REST converts query strings to typed filters first.
    model_config = ConfigDict(strict=True)
    restaurant_id: RestaurantID = Field(
        description="Original restaurant ID such as R001. Use the ID, not the name."
    )


class MenuDish(Dish):
    eligible: bool = Field(
        description="Whether one portion passes the current menu checks. No cart or order is created."
    )
    reasons: list[str] = Field(
        description="All failed checks for this dish. Empty when eligible."
    )


class MenuResult(BaseModel):
    restaurant_id: RestaurantID
    name: str
    is_open: bool
    dishes: list[MenuDish] = Field(
        description="Matching variants in dish ID order, including ineligible items. Only suggest eligible items."
    )
