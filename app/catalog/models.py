from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

City = Literal["Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Pune", "Chennai"]
Allergen = Literal["peanut", "tree_nut", "dairy", "gluten", "egg", "soy", "shellfish"]
RestaurantID = Annotated[str, Field(pattern=r"^R[0-9]{3}$")]
DishID = Annotated[str, Field(pattern=r"^D[0-9]{4}$")]


class Record(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", str_min_length=1)
    name: str
    rating: float = Field(ge=0, le=5)


class Restaurant(Record):
    id: RestaurantID
    city: City
    cuisine: str
    description: str
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)
    open_hours: str
    is_open: bool
    price_band: int = Field(ge=1, le=4)


class Dish(Record):
    id: DishID
    restaurant_id: RestaurantID
    veg_type: Literal["veg", "egg", "nonveg"]
    jain_friendly: bool
    spice_level: int = Field(ge=0, le=5)
    allergens: list[Allergen]
    price: int = Field(gt=0)
    prep_minutes: int = Field(ge=0)
