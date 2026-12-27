from dataclasses import dataclass
from datetime import timedelta
from hashlib import sha256
from secrets import compare_digest, token_urlsafe
from uuid import UUID, uuid4

from fastapi import HTTPException, Request
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.database import DB

COOKIE = "__Host-twiggy"
LIFETIMES = {
    "session": timedelta(hours=12),
    "assistant": timedelta(hours=1),
    "eval": timedelta(hours=2),
}


@dataclass(frozen=True)
class Principal:
    user_id: UUID
    credential_id: UUID
    kind: str


def digest(value: str) -> str:
    return sha256(value.encode()).hexdigest()


def issue(db: Session, owner: UUID, kind: str) -> dict[str, str]:
    token, key = token_urlsafe(32), uuid4()
    db.execute(
        text("""
        INSERT INTO credentials (id,user_id,kind,digest,expires_at)
        VALUES (:key,:owner,:kind,:digest,now()+:ttl)
    """),
        {
            "key": key,
            "owner": owner,
            "kind": kind,
            "digest": digest(token),
            "ttl": LIFETIMES[kind],
        },
    )
    return {"id": str(key), "token": token}


def authenticate(
    db: Session, token: str, *, browser: bool = False, mcp: bool = False
) -> Principal:
    if mcp and token.startswith("genie."):
        parent = db.execute(
            text("""SELECT c.user_id,c.id,'genie' FROM delegations d
           JOIN credentials c ON c.id=d.parent AND c.user_id=d.owner
           WHERE d.digest=:key AND d.expires>clock_timestamp()
           AND c.kind IN ('session','eval') AND c.revoked_at IS NULL
           AND c.expires_at>clock_timestamp()"""),
            {"key": digest(token)},
        ).first()
        if parent:
            return Principal(*parent)
        raise HTTPException(401, "Authentication required")
    row = (
        db.execute(
            text("""
        SELECT user_id, id, kind FROM credentials
        WHERE digest=:digest AND revoked_at IS NULL AND expires_at > now()
    """),
            {"digest": digest(token)},
        ).first()
        if token
        else None
    )
    if not row or (row.kind == "session") != browser:
        raise HTTPException(
            401,
            "Authentication required",
            headers={} if browser else {"WWW-Authenticate": "Bearer"},
        )
    return Principal(*row)


def bearer(request: Request) -> str:
    values = request.headers.getlist("authorization")
    if len(values) == 1:
        scheme, _, value = values[0].partition(" ")
        if scheme.lower() == "bearer":
            return value
    return ""


def csrf(token: str) -> str:
    return digest("csrf:" + token)


def browser_user(request: Request, db: DB) -> Principal:
    token = request.cookies.get(COOKIE, "")
    actor = authenticate(db, token, browser=True)
    if request.method not in {"GET", "HEAD"}:
        supplied = request.headers.get("x-csrf-token", "")
        if not compare_digest(supplied.encode(), csrf(token).encode()):
            raise HTTPException(403, "Invalid CSRF token")
    return actor


def throttle(
    request: Request, db: Session, action: str, limit: int, *, owner: UUID | None = None
) -> None:
    """Minute bucket by operation and owner or IP. Commit so failures count."""
    ip = request.client.host if request.client else "unknown"
    hits = db.scalar(
        text("""
        INSERT INTO request_limits AS r (bucket, starts_at, hits)
        VALUES (:bucket, date_trunc('minute',now()), 1)
        ON CONFLICT (bucket) DO UPDATE SET
            hits=CASE WHEN r.starts_at=excluded.starts_at THEN r.hits+1 ELSE 1 END,
            starts_at=excluded.starts_at RETURNING hits
    """),
        {"bucket": digest(action + ":" + (str(owner) if owner else ip))},
    )
    db.commit()
    if hits > limit:
        raise HTTPException(429, "Try again in a minute", headers={"Retry-After": "60"})
