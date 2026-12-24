from uuid import UUID, uuid4

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.accounts.schemas import EvalProfile, Login, Profile, Signup, TokenResponse
from app.catalog.cities import POINTS
from app.core.security import Principal, issue

passwords = PasswordHasher()
DUMMY = passwords.hash(str(uuid4()))


class LoginUnavailable(Exception):
    """The normalized login is already registered."""


class InvalidCredentials(Exception):
    """Authentication failed without disclosing whether the login exists."""


class InvalidProfile(Exception):
    """A safe explanation of a rejected profile edit."""


class TokenNotFound(Exception):
    """No matching assistant token belongs to this user."""


def create_owner(db: Session, profile: EvalProfile, login: Login | None = None) -> UUID:
    uid = uuid4()
    hashed = passwords.hash(login.password.get_secret_value()) if login else None
    created = db.scalar(
        text("""
        INSERT INTO users (id,login,password_hash,kind) VALUES (:id,:login,:hash,:kind)
        ON CONFLICT (login) DO NOTHING RETURNING id
    """),
        {
            "id": uid,
            "login": login.login.lower() if login else None,
            "hash": hashed,
            "kind": "customer" if login else "eval",
        },
    )
    if not created:
        raise LoginUnavailable
    lat, lng = POINTS[profile.city]
    values = {
        "address": None,
        "lat": lat,
        "lng": lng,
        "memory_enabled": False,
    } | profile.model_dump()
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


def _start_session(db: Session, uid: UUID) -> str:
    token = issue(db, uid, "session")["token"]
    db.commit()
    return token


def signup(db: Session, data: Signup) -> str:
    return _start_session(db, create_owner(db, data.profile, data))


def login(db: Session, data: Login) -> str:
    row = db.execute(
        text("SELECT id,password_hash FROM users WHERE login=:name"),
        {"name": data.login.lower()},
    ).first()
    try:
        passwords.verify(
            row.password_hash if row else DUMMY, data.password.get_secret_value()
        )
    except VerifyMismatchError:
        raise InvalidCredentials from None
    if row is None:
        raise InvalidCredentials
    return _start_session(db, row.id)


def logout(db: Session, actor: Principal) -> None:
    db.execute(
        text("UPDATE credentials SET revoked_at=now() WHERE id=:id"),
        {"id": actor.credential_id},
    )
    db.commit()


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


def edit_profile(changes: dict, actor: Principal, db: Session):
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
        raise InvalidProfile("Supply the complete new delivery point")
    try:
        values = Profile.model_validate(prior | changes).model_dump()
    except ValidationError:
        raise InvalidProfile("Invalid profile") from None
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


def assistant_token(db: Session, actor: Principal) -> dict[str, str]:
    result = issue(db, actor.user_id, "assistant")
    db.commit()
    return result


def revoke(key: UUID, actor: Principal, db: Session) -> None:
    if not db.scalar(
        text("""
        UPDATE credentials SET revoked_at=now()
        WHERE id=:id AND user_id=:uid AND kind='assistant' RETURNING id
    """),
        {"id": key, "uid": actor.user_id},
    ):
        raise TokenNotFound
    db.commit()
