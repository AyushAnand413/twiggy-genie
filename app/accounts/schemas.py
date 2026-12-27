from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator

from app.catalog.models import Allergen, City


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class EvalProfile(Input):
    city: City
    diet: Literal["veg", "jain", "eggetarian", "nonveg"]
    allergens: list[Allergen] = Field(max_length=7)
    budget: int = Field(default=1000, gt=0, le=2147483647)


class Profile(EvalProfile):
    address: str = Field(max_length=500, pattern=r"\S")
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)
    memory_enabled: bool = False

    @field_validator("address")
    @classmethod
    def check_address(cls, value: str) -> str:
        if "\x00" in value:
            raise ValueError("Invalid address")
        return value


class ProfileEdit(Input):
    model_config = ConfigDict(extra="allow")
    revision: int = Field(ge=1, description="Revision read from GET /api/profile.")


class Login(Input):
    login: str = Field(pattern=r"^[a-zA-Z0-9_.@+-]{3,128}$")
    password: SecretStr = Field(min_length=10, max_length=256)


class Signup(Login):
    profile: Profile


class TokenResponse(BaseModel):
    token: str
