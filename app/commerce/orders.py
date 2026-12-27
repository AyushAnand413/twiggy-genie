"""Order lifecycle on the database clock, independent of estimated travel time."""

from datetime import datetime

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.commerce.contracts import Cancel, OrderStatus, Track
from app.commerce.inventory import restore
from app.commerce.operations import Rejected, execute
from app.core.security import Principal

PREPARING_AT = 40
DELIVERED_AT = 100
_ORDER_QUERY = """SELECT id, placed_at, cancelled_at, snapshot->'cart' AS cart,
                         statement_timestamp() AS read_at
                  FROM orders WHERE id=:id AND user_id=:uid"""


def now(db: Session) -> datetime:
    # Transaction time can predate a wait on another writer.
    return db.scalar(text("SELECT clock_timestamp()"))


def _stage(seconds: float) -> str:
    if seconds < 20:
        return "PLACED"
    if seconds < PREPARING_AT:
        return "ACCEPTED"
    if seconds < 70:
        return "PREPARING"
    if seconds < DELIVERED_AT:
        return "OUT_FOR_DELIVERY"
    return "DELIVERED"


def recent_stages(db: Session, actor: Principal) -> dict[str, str]:
    """Project the same database-clock stages as track_order for browser notifications."""
    rows = db.execute(
        text("""SELECT id, cancelled_at,
        EXTRACT(EPOCH FROM statement_timestamp()-placed_at) AS elapsed
        FROM orders WHERE user_id=:uid ORDER BY placed_at DESC,id LIMIT 4"""),
        {"uid": actor.user_id},
    )
    return {
        str(row.id): "CANCELLED" if row.cancelled_at else _stage(row.elapsed)
        for row in rows
    }


def _owned(db, uid, order_id, *, lock=False):
    row = db.execute(
        text(_ORDER_QUERY + (" FOR UPDATE" if lock else "")),
        {"id": order_id, "uid": uid},
    ).one_or_none()
    if row is None:
        raise Rejected("NOT_FOUND")
    return row


def _status(row, instant: datetime) -> OrderStatus:
    elapsed = (instant - row.placed_at).total_seconds()
    return OrderStatus(
        **row.cart,
        order_id=row.id,
        placed_at=row.placed_at.isoformat(),
        status="CANCELLED" if row.cancelled_at else _stage(elapsed),
        can_cancel=row.cancelled_at is None and elapsed < PREPARING_AT,
    )


def track_order(db: Session, actor: Principal, command: Track) -> OrderStatus:
    row = _owned(db, actor.user_id, command.order_id)
    # A later clock read could cross the cutoff after a concurrent cancellation.
    return _status(row, row.read_at)


def _cancel_order(db, uid, command: Cancel) -> OrderStatus:
    row = _owned(db, uid, command.order_id, lock=True)
    instant = now(db)
    result = _status(row, instant)
    if row.cancelled_at:
        return result
    if not result.can_cancel:
        raise Rejected("TOO_LATE_TO_CANCEL")
    # execute() persists business rejections. Roll back even a completed stock
    # credit if a competing inventory writer kept us waiting past the cutoff.
    with db.begin_nested():
        restore(db, row.id)
        instant = now(db)
        if (instant - row.placed_at).total_seconds() >= PREPARING_AT:
            raise Rejected("TOO_LATE_TO_CANCEL")
        db.execute(
            text("UPDATE orders SET cancelled_at=:instant WHERE id=:id"),
            {"instant": instant, "id": row.id},
        )
    result.status = "CANCELLED"
    result.can_cancel = False
    return result


def cancel_order(db: Session, actor: Principal, command: Cancel) -> OrderStatus:
    return execute(db, actor, command, _cancel_order, OrderStatus)
