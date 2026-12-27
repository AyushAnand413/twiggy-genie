from typing import Annotated, Literal, Self

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    ValidationInfo,
    field_validator,
    model_validator,
)

from app.catalog.models import Allergen, Dish, DishID, RestaurantID
from app.commerce.policy import MAX_QUANTITY

Quantity = Annotated[int, Field(ge=1, le=MAX_QUANTITY)]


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


_EXCLUSION_ALIASES = {
    "peanuts": "peanut",
    "moongfali": "peanut",
    "tree nuts": "tree_nut",
    "tree nut": "tree_nut",
    "eggs": "egg",
    "anda": "egg",
}


def canonical_exclusion(value: object) -> object:
    if isinstance(value, str):
        return _EXCLUSION_ALIASES.get(value, value)
    return value


SearchExclusion = Annotated[
    Allergen,
    BeforeValidator(
        canonical_exclusion,
        json_schema_input_type=Allergen
        | Literal["peanuts", "moongfali", "tree nuts", "tree nut", "eggs", "anda"],
    ),
]


class SearchFilters(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    page_size: int = Field(
        20,
        ge=1,
        le=50,
        description="Dishes per page, 1 to 50. Branch questions show at most five outlets.",
    )
    cursor: str | None = Field(
        None,
        pattern=r"^[1-9][0-9]{0,8}\.[0-9a-f]{64}$",
        description="Use next_cursor with the same filters and page_size. Omit to restart.",
    )
    restaurant_name: str | None = Field(
        None,
        min_length=1,
        max_length=150,
        pattern=r"[^\W\d_]",
        description="Restaurant name including any known branch number. Use query for a dish. Ask the returned question before selecting an ambiguous or corrected name.",
    )
    query: str | None = Field(
        None,
        min_length=1,
        max_length=150,
        pattern=r"[^\W_]",
        description="Dish words or variant. Without restaurant_name, a full restaurant name also works.",
    )
    cuisine: str | None = Field(
        None,
        min_length=1,
        max_length=80,
        pattern=r"[^\W_]",
        description="Restaurant cuisine, e.g. South Indian.",
    )
    veg_only: bool = Field(
        False,
        description="Restrict to vegetarian dishes, preserving saved restrictions.",
    )
    min_rating: float = Field(
        0, ge=0, le=5, description="Minimum restaurant rating (0-5)."
    )
    min_spice: int = Field(
        0, ge=0, le=5, description="Minimum heat level, inclusive. Use 4 for spicy."
    )
    max_spice: int = Field(5, ge=0, le=5, description="Maximum heat level, inclusive.")
    max_price: int | None = Field(
        None,
        ge=0,
        le=2147483647,
        description="Inclusive total in whole rupees for the requested quantity. Under 300 means 299.",
    )
    max_eta_minutes: int | None = Field(
        None,
        ge=0,
        le=2147483647,
        description="Maximum estimated prep plus travel time in minutes, inclusive.",
    )
    quantity: Quantity = Field(
        1,
        description="Whole portions of one dish, from 1 through 99.",
    )
    exclusions: list[SearchExclusion] = Field(
        default_factory=list,
        max_length=7,
        description="Extra listed allergens to exclude alongside saved restrictions.",
    )
    sort: Literal["default", "fastest", "highest_rated", "cheapest"] = Field(
        "default",
        description="Order matching dishes by ETA, dish rating or total within each name tier.",
    )

    @field_validator("query", "cuisine", "restaurant_name")
    @classmethod
    def searchable_text(cls, value: str | None, info: ValidationInfo) -> str | None:
        if value is None:
            return None
        # Combining marks and joiners alone may pass the schema regex but
        # disappear during tokenization. A branch number alone is ambiguous.
        valid = str.isalpha if info.field_name == "restaurant_name" else str.isalnum
        if "\x00" in value or not any(map(valid, value)):
            raise ValueError("Invalid text")
        return value

    @field_validator(
        "page_size",
        "quantity",
        "min_spice",
        "max_spice",
        "max_price",
        "max_eta_minutes",
        mode="before",
    )
    @classmethod
    def integer_parameter(cls, value):
        if isinstance(value, str) and not (value.isascii() and value.isdecimal()):
            raise ValueError("Expected a whole number")
        return value

    @model_validator(mode="after")
    def valid_range(self) -> Self:
        if self.min_spice > self.max_spice:
            raise ValueError("Invalid spice range")
        return self


class SearchQuery(SearchFilters):
    model_config = ConfigDict(strict=True)


class Match(BaseModel):
    restaurant_id: RestaurantID
    dish_id: DishID


class Choice(Match):
    restaurant_name: str
    restaurant_rating: float
    cuisine: str
    dish_name: str
    dish_rating: float
    veg_type: Literal["veg", "egg", "nonveg"]
    jain_friendly: bool
    spice_level: int
    allergens: list[Allergen]
    quantity: Quantity
    unit_price: int
    total: int
    eta_minutes: int


class Alternative(BaseModel):
    change: Literal["min_spice", "max_spice", "min_rating"]
    requested: float
    proposed: float
    dish: Choice


class RestaurantCandidate(BaseModel):
    restaurant_id: RestaurantID
    name: str
    distance_km: float = Field(
        ge=0,
        description="Straight-line distance from the saved delivery point, rounded to 0.1 km.",
    )
    rating: float = Field(ge=0, le=5)
    is_open: bool


class SearchResult(BaseModel):
    total_matches: int = Field(
        0, ge=0, description="Number of eligible dishes across all pages."
    )
    total_restaurants: int = Field(
        0, ge=0, description="Number of named outlets across all pages."
    )
    next_cursor: str | None = Field(
        None, description="Continue the same search with cursor. Null on the last page."
    )
    status: Literal["MATCHED", "NO_MATCH", "NEEDS_CLARIFICATION"] = Field(
        description="Ask for a selection or spelling confirmation before proceeding when NEEDS_CLARIFICATION is returned."
    )
    reason: Literal["MULTIPLE_RESTAURANTS", "SPELLING_CORRECTION"] | None = Field(
        None, description="Why the restaurant identity needs clarification."
    )
    restaurants: list[RestaurantCandidate] = Field(
        default_factory=list,
        max_length=5,
        description="Named outlets in the account city. Use the selected restaurant_id with get_menu and recheck availability.",
    )
    reasons: list[str] = Field(
        default_factory=list,
        description="Failed checks on the closest candidates when nothing matches.",
    )
    explanation: str | None = None
    alternatives: list[Alternative] = Field(
        default_factory=list,
        max_length=3,
        description="Separate proposals requiring consent before changing a preference. Never treat as matches.",
    )
    matches: list[Match] = Field(
        max_length=50,
        description="This page of eligible IDs in rank order. Inspect remaining variants with get_menu.",
    )
    choices: list[Choice] = Field(
        max_length=3,
        description="Up to three choices in rank order, preferring different dish families. For follow-ups use the dish_id at the displayed position, which can differ from the same position in matches.",
    )
