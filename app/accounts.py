from typing import Annotated, Literal
from uuid import UUID, uuid4

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    ValidationError,
    field_validator,
)
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.catalog.models import Allergen, City
from app.db import session
from app.security import (
    COOKIE,
    LIFETIMES,
    Principal,
    browser_user,
    csrf,
    issue,
    throttle,
)

router = APIRouter(prefix="/api")
DB = Annotated[Session, Depends(session)]
Browser = Annotated[Principal, Depends(browser_user)]
passwords = PasswordHasher()
DUMMY = passwords.hash(str(uuid4()))
POINTS = {
    "Bengaluru": (12.9716, 77.5946),
    "Mumbai": (19.0760, 72.8777),
    "Delhi": (28.6139, 77.2090),
    "Hyderabad": (17.3850, 78.4867),
    "Pune": (18.5204, 73.8567),
    "Chennai": (13.0827, 80.2707),
}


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


class Login(Input):
    login: str = Field(pattern=r"^[a-zA-Z0-9_.@+-]{3,128}$")
    password: SecretStr = Field(min_length=10, max_length=256)


class Signup(Login):
    profile: Profile


class TokenResponse(BaseModel):
    token: str


def create_owner(db: Session, profile: EvalProfile, login: Login | None = None) -> UUID:
    uid = uuid4()
    hashed = passwords.hash(login.password.get_secret_value()) if login else None
    created = db.scalar(
        text("""
        INSERT INTO users (id,login,password_hash,kind) VALUES (:id,:login,:hash,:kind)
        ON CONFLICT (login) DO NOTHING RETURNING id
    """),
        dict(
            id=uid,
            login=login.login.lower() if login else None,
            hash=hashed,
            kind="customer" if login else "eval",
        ),
    )
    if not created:
        raise HTTPException(409, "Login unavailable")
    lat, lng = POINTS[profile.city]
    values = (
        dict(address=None, lat=lat, lng=lng, memory_enabled=False)
        | profile.model_dump()
    )
    db.execute(
        text("""
        INSERT INTO profiles (user_id,city,address,lat,lng,diet,allergens,budget,memory_enabled)
        VALUES (:uid,:city,:address,:lat,:lng,:diet,:allergens,:budget,:memory_enabled)
    """),
        values | {"uid": uid},
    )
    db.execute(text("INSERT INTO carts (user_id) VALUES (:uid)"), {"uid": uid})
    return uid


def issue_eval_token(profile: EvalProfile, db: Session) -> TokenResponse:
    uid = create_owner(db, profile)
    result = issue(db, uid, "eval")
    db.commit()
    return TokenResponse(token=result["token"])


@router.post("/eval/token")
def evaluator(profile: EvalProfile, request: Request, db: DB) -> TokenResponse:
    throttle(request, db, "eval", 90)
    return issue_eval_token(profile, db)


def start_session(db: Session, uid: UUID, response: Response):
    token = issue(db, uid, "session")["token"]
    db.commit()
    response.set_cookie(
        COOKIE,
        token,
        secure=True,
        httponly=True,
        samesite="lax",
        max_age=int(LIFETIMES["session"].total_seconds()),
    )
    return {"csrf_token": csrf(token)}


@router.post("/signup", status_code=201)
def signup(data: Signup, request: Request, response: Response, db: DB):
    throttle(request, db, "signup", 10)
    return start_session(db, create_owner(db, data.profile, data), response)


@router.post("/login")
def login(data: Login, request: Request, response: Response, db: DB):
    throttle(request, db, "login", 15)
    row = db.execute(
        text("SELECT id,password_hash FROM users WHERE login=:name"),
        {"name": data.login.lower()},
    ).first()
    try:
        passwords.verify(
            row.password_hash if row else DUMMY, data.password.get_secret_value()
        )
    except VerifyMismatchError:
        raise HTTPException(401, "Invalid credentials") from None
    if row is None:
        raise HTTPException(401, "Invalid credentials")
    return start_session(db, row.id, response)


@router.post("/logout", status_code=204)
def logout(actor: Browser, db: DB, response: Response):
    db.execute(
        text("UPDATE credentials SET revoked_at=now() WHERE id=:id"),
        {"id": actor.credential_id},
    )
    db.commit()
    response.delete_cookie(COOKIE, secure=True, httponly=True, samesite="lax")


def profile_row(db: Session, uid: UUID):
    return dict(
        db.execute(
            text("""
        SELECT city,address,lat,lng,diet,allergens,budget,revision,memory_enabled
        FROM profiles WHERE user_id=:uid
    """),
            {"uid": uid},
        )
        .mappings()
        .one()
    )


@router.get("/profile")
def get_profile(request: Request, actor: Browser, db: DB):
    return profile_row(db, actor.user_id) | {
        "csrf_token": csrf(request.cookies[COOKIE])
    }


@router.patch("/profile")
def edit_profile(changes: dict, actor: Browser, db: DB):
    db.execute(
        text("SELECT id FROM users WHERE id=:uid FOR UPDATE"), {"uid": actor.user_id}
    )
    prior = profile_row(db, actor.user_id)
    prior.pop("revision")
    point = {"address", "lat", "lng"}
    relocated = any(
        changes.get(key, prior[key]) != prior[key] for key in point | {"city"}
    )
    if relocated and not point <= changes.keys():
        raise HTTPException(422, "Supply the complete new delivery point")
    try:
        values = Profile.model_validate(prior | changes).model_dump()
    except ValidationError:
        raise HTTPException(422, "Invalid profile") from None
    if values != prior:
        db.execute(
            text("""
            UPDATE profiles SET city=:city,address=:address,lat=:lat,lng=:lng,diet=:diet,
                allergens=:allergens,budget=:budget,memory_enabled=:memory_enabled,
                revision=revision+1 WHERE user_id=:uid
        """),
            values | {"uid": actor.user_id},
        )
    result = profile_row(db, actor.user_id)
    db.commit()
    return result


@router.post("/me/tokens", status_code=201)
def assistant_token(request: Request, actor: Browser, db: DB):
    throttle(request, db, "assistant", 15)
    result = issue(db, actor.user_id, "assistant")
    db.commit()
    return result


@router.delete("/me/tokens/{key}", status_code=204)
def revoke(key: UUID, actor: Browser, db: DB):
    if not db.scalar(
        text("""
        UPDATE credentials SET revoked_at=now()
        WHERE id=:id AND user_id=:uid AND kind='assistant' RETURNING id
    """),
        {"id": key, "uid": actor.user_id},
    ):
        raise HTTPException(404, "Token not found")
    db.commit()
