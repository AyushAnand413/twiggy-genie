from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.catalog.models import Allergen, DishID, RestaurantID
from app.transport.contracts import Quantity


class Input(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


class Constraints(Input):
    max_price: int | None = Field(
        None, gt=0, le=2147483647, description="Inclusive whole-cart limit in rupees."
    )
    max_eta_minutes: int | None = Field(
        None, gt=0, le=1440, description="Maximum delivery time for the entire cart."
    )
    veg_only: bool = Field(
        False,
        description="Keep the entire order vegetarian. Saved diet rules still apply.",
    )
    exclusions: list[Allergen] = Field(
        default_factory=list,
        max_length=7,
        description="Extra allergens to exclude from every line, in addition to the saved profile.",
    )

    @field_validator("exclusions")
    @classmethod
    def unique(cls, value):
        return sorted(set(value))

    def narrow(self, other: Self) -> Self:
        def tighter(a, b):
            return min(a, b) if a and b else a or b

        return Constraints(
            max_price=tighter(self.max_price, other.max_price),
            max_eta_minutes=tighter(self.max_eta_minutes, other.max_eta_minutes),
            veg_only=self.veg_only or other.veg_only,
            exclusions=sorted(set(self.exclusions + other.exclusions)),
        )


class Preferences(Input):
    min_spice: int = Field(
        0, ge=0, le=5, description="Minimum dish spice from 0 to 5, at most max_spice."
    )
    max_spice: int = Field(
        5, ge=0, le=5, description="Maximum dish spice from 0 to 5, at least min_spice."
    )

    @model_validator(mode="after")
    def valid_range(self):
        if self.min_spice > self.max_spice:
            raise ValueError("Empty spice range")
        return self


class Write(Input):
    request_id: str | None = Field(
        None,
        pattern=r"^[a-zA-Z0-9._:-]{1,128}$",
        description="Choose a fresh ID for each new action, including the second approval. Reuse only for an identical retry.",
    )


class Versioned(Write):
    expected_version: int | None = Field(
        None,
        ge=0,
        le=2**63 - 1,
        description="Current version from view_cart. Required for set, remove, replace and restaurant switches.",
    )


class CartEdit(Versioned):
    dish_id: DishID = Field(
        description="Exact dish ID. For replace, supply the new ID here and the previous ID in old_dish_id."
    )
    operation: Literal["add", "set", "remove", "replace", "switch"] = Field(
        "add",
        description="Add portions, set an absolute quantity, remove a line, replace old_dish_id or switch restaurants after reviewing the priced proposal.",
    )
    old_dish_id: DishID | None = Field(None, description="Existing line to replace.")
    quantity: Quantity = Field(1, description="Whole portions, 1–99.")
    constraints: Constraints = Field(
        default_factory=Constraints,
        description="Copy order-wide max_price, max_eta_minutes, veg_only and exclusions here. Search filters are not saved. Restrictions persist across edits and switches.",
    )
    preferences: Preferences | None = Field(
        None, description="Spice limits for this dish alone."
    )
    proposal_id: str | None = Field(
        None,
        pattern=r"^[0-9a-f]{32}$",
        description="Echo the latest switch proposal ID with consent. Required after a proposal changes.",
    )
    switch_restaurant: bool = Field(
        False,
        description="Only after consent to replace all existing lines with this addition.",
    )

    @model_validator(mode="after")
    def check_edit(self):
        if (self.operation == "replace") != bool(
            self.old_dish_id
        ) or self.old_dish_id == self.dish_id:
            raise ValueError("Invalid replacement")
        if self.switch_restaurant and self.operation not in {"add", "switch"}:
            raise ValueError("Switch by adding the new dish")
        if self.proposal_id and not self.switch_restaurant:
            raise ValueError("Supply proposal_id only with switch consent")
        if self.operation == "remove" and (self.quantity != 1 or self.preferences):
            raise ValueError("Remove a whole line")
        return self


class Line(BaseModel):
    dish_id: DishID
    name: str
    quantity: Quantity
    unit_price: int
    subtotal: int
    allergens: list[Allergen]
    veg_type: Literal["veg", "egg", "nonveg"]
    jain_friendly: bool
    spice_level: int
    preferences: Preferences


class Cart(BaseModel):
    version: int
    restaurant_id: RestaurantID | None
    lines: list[Line]
    constraints: Constraints
    total: int
    eta_minutes: int | None
    conflicts: list[str]
    replayed: bool = False


class Preview(Versioned):
    pass


class Place(Write):
    confirmation_id: str = Field(
        pattern=r"^[a-zA-Z0-9_-]{1,128}$",
        description="Latest review ID, only after explicit approval of the exact quote.",
    )


class Review(Cart):
    status: Literal["AWAITING_APPROVAL", "SECOND_CONFIRMATION_REQUIRED"]
    confirmation_id: str
    stage: Literal[1, 2]
    expires_at: str
    destination: str


class Order(Cart):
    status: Literal["PLACED"] = "PLACED"
    order_id: str
    placed_at: str
    can_cancel: bool = True


class Track(Input):
    order_id: UUID = Field(
        strict=False, description="Order ID returned by place_order."
    )


class Cancel(Track, Write):
    pass


class OrderStatus(Cart):
    order_id: UUID
    placed_at: str
    status: Literal[
        "PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED", "CANCELLED"
    ]
    can_cancel: bool
