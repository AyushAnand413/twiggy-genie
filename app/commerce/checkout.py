"""Review and place within the account transaction started by execute()."""

import json
from secrets import token_hex
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.commerce.cart import Draft
from app.commerce.contracts import Cart, Constraints, Order, Place, Preview, Review
from app.commerce.inventory import allocate
from app.commerce.operations import Rejected, execute, retire
from app.core.security import digest


def needs_second(total: int) -> bool:
    return total > 2000


def snapshot(draft: Draft, cart: Cart) -> dict:
    p = draft.profile
    return {
        "cart": cart.model_dump(mode="json"),
        "profile_revision": p["revision"],
        "destination": {key: p[key] for key in ("city", "address", "lat", "lng")},
        "diet": p["diet"],
        "allergens": sorted(p["allergens"]),
        "budget": p["budget"],
    }


def challenge(db, draft, cart, command, previous=None) -> Review:
    # Reconstruct keyed retries only while active. Never persist the raw ID.
    nonce = token_hex(32)
    token = digest(nonce + digest(command.model_dump_json()))
    stage = 2 if previous else 1
    expiry = db.scalar(
        text("""
        INSERT INTO reviews(digest,user_id,root_id,stage,expires_at,snapshot,nonce)
        VALUES (:digest,:uid,:root,:stage,COALESCE(:expiry,clock_timestamp()+interval '5 minutes'),
                CAST(:snapshot AS jsonb),:nonce) RETURNING expires_at
        """),
        {
            "digest": digest(token),
            "uid": draft.uid,
            "root": previous.root_id if previous else uuid4(),
            "stage": stage,
            "expiry": previous.expires_at if previous else None,
            "snapshot": json.dumps(snapshot(draft, cart)),
            "nonce": nonce if command.request_id else None,
        },
    )
    p = draft.profile
    destination = (
        p["city"] if not p["address"] else f"{p['city']}, ...{p['address'][-12:]}"
    )
    return Review(
        **cart.model_dump(),
        confirmation_id=token,
        stage=stage,
        expires_at=expiry.isoformat(),
        destination=destination,
        status="SECOND_CONFIRMATION_REQUIRED" if previous else "AWAITING_APPROVAL",
    )


def _preview_order(db: Session, uid, cmd: Preview):
    draft = Draft.load(db, uid)
    draft.check_version(db, cmd.expected_version)
    cart = draft.quote(db)
    retire(db, uid)
    if not cart.lines:
        raise Rejected("EMPTY_CART")
    if cart.conflicts:
        raise Rejected(cart.conflicts[0], cart)
    return challenge(db, draft, cart, cmd)


def preview_order(db, actor, cmd):
    return execute(db, actor, cmd, _preview_order, Review)


def record(db, draft, cart, review, tracked) -> Order:
    order_id = uuid4()
    placed = db.scalar(
        text("""INSERT INTO orders(id,user_id,root_id,total,snapshot)
        VALUES (:id,:uid,:root,:total,CAST(:snapshot AS jsonb)) RETURNING placed_at"""),
        {
            "id": order_id,
            "uid": draft.uid,
            "root": review.root_id,
            "total": cart.total,
            "snapshot": json.dumps(snapshot(draft, cart)),
        },
    )
    # The INSERT itself can wait for a lock beyond the approval deadline.
    if placed >= review.expires_at:
        raise Rejected("EXPIRED")
    db.execute(
        text("""INSERT INTO order_lines(order_id,dish_id,quantity,unit_price,tracked,snapshot)
        VALUES (:id,:dish,:qty,:price,:tracked,CAST(:snapshot AS jsonb))"""),
        [
            {
                "id": order_id,
                "dish": line.dish_id,
                "qty": line.quantity,
                "price": line.unit_price,
                "tracked": line.dish_id in tracked,
                "snapshot": line.model_dump_json(),
            }
            for line in cart.lines
        ],
    )
    draft.items.clear()
    draft.constraints = Constraints()
    draft.restaurant_id = None
    draft.version += 1
    draft.save(db)
    return Order(
        **cart.model_dump(), order_id=str(order_id), placed_at=placed.isoformat()
    )


def _place_order(db: Session, uid, cmd: Place):
    draft = Draft.load(db, uid)
    review = db.execute(
        text("""SELECT * FROM reviews WHERE user_id=:uid AND digest=:digest
         FOR UPDATE"""),
        {"uid": uid, "digest": digest(cmd.confirmation_id)},
    ).first()
    if not review:
        raise Rejected("INVALID_CONFIRMATION")
    if review.state != "active":
        raise Rejected("ALREADY_USED" if review.state == "used" else "STALE_REVIEW")
    try:
        cart = draft.quote(db)
        if cart.conflicts or snapshot(draft, cart) != review.snapshot:
            raise Rejected("STALE_REVIEW", cart)
        second = review.stage == 1 and needs_second(cart.total)
        # Check database time after waiting for locks. Include the inventory
        # savepoint so an expired purchase cannot leave a debit behind.
        with db.begin_nested():
            tracked = set() if second else allocate(db, cart)
            if db.scalar(
                text("SELECT clock_timestamp() >= :expiry"),
                {"expiry": review.expires_at},
            ):
                raise Rejected("EXPIRED")
            if not second:
                order = record(db, draft, cart, review, tracked)
    except Rejected:
        retire(db, uid)
        raise
    retire(db, uid, "used")
    if second:
        return challenge(db, draft, cart, cmd, review)
    return order


def place_order(db, actor, cmd):
    return execute(db, actor, cmd, _place_order, Order)
