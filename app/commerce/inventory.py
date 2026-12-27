"""Only explicitly metered dishes have rows. Catalogue seeding creates none."""

from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.commerce.contracts import Cart
from app.commerce.operations import Rejected


def allocate(db: Session, cart: Cart) -> set[str]:
    quantities = {line.dish_id: line.quantity for line in cart.lines}
    # Lock in ID order before the batch debit. A failed condition on a tracked
    # dish must never be mistaken for an unmetered dish.
    tracked = set(
        db.scalars(
            text("""SELECT dish_id FROM inventory WHERE dish_id=ANY(:ids)
        ORDER BY dish_id FOR UPDATE"""),
            {"ids": list(quantities)},
        )
    )
    if tracked:
        changed = db.scalars(
            text("""
            UPDATE inventory i SET remaining=i.remaining-q.qty
            FROM unnest(CAST(:ids AS text[]), CAST(:qty AS int[])) AS q(id,qty)
            WHERE i.dish_id=q.id AND i.remaining>=q.qty
            RETURNING i.dish_id
            """),
            {"ids": list(tracked), "qty": [quantities[d] for d in tracked]},
        )
        if set(changed) != tracked:
            raise Rejected("OUT_OF_STOCK")
    return tracked


def restore(db: Session, order_id: UUID) -> None:
    """Return only debited portions while the caller holds the order lock."""
    ids = db.scalars(
        text("""
        SELECT dish_id FROM order_lines
        WHERE order_id=:id AND tracked ORDER BY dish_id
    """),
        {"id": order_id},
    ).all()
    if not ids:
        return
    # Follow checkout's lock order and verify every row before making any change.
    locked = db.scalars(
        text("""
        SELECT dish_id FROM inventory WHERE dish_id=ANY(:ids)
        ORDER BY dish_id FOR UPDATE
    """),
        {"ids": ids},
    ).all()
    if locked != ids:
        raise Rejected("INVENTORY_UNAVAILABLE")
    db.execute(
        text("""
        UPDATE inventory i SET remaining=i.remaining+l.quantity
        FROM order_lines l WHERE l.order_id=:id AND l.tracked AND i.dish_id=l.dish_id
    """),
        {"id": order_id},
    )
