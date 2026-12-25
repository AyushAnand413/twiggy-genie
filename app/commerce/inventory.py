"""Only explicitly metered dishes have rows. Catalogue seeding creates none."""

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
