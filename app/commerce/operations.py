"""Serialize a customer's writes across REST, MCP and profile updates."""

import json

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.commerce.contracts import Cart, Review, Write
from app.core.security import Principal, digest


class Rejected(Exception):
    def __init__(
        self, code: str, cart: Cart | None = None, *, proposal=None, replayed=False
    ):
        self.code = code
        self.cart = cart
        self.proposal = proposal
        self.replayed = replayed

    def data(self):
        return {
            "code": self.code,
            "replayed": self.replayed,
            **({"proposal": self.proposal} if self.proposal else {}),
            "cart": self.cart.model_dump(mode="json") if self.cart else None,
        }


def retire(db, uid, state="stale"):
    db.execute(
        text("""UPDATE reviews SET state=:state,nonce=NULL
        WHERE user_id=:uid AND state='active'"""),
        {"uid": uid, "state": state},
    )


def execute(db: Session, actor: Principal, command: Write, operation, result_type):
    uid = actor.user_id
    db.execute(text("SELECT id FROM users WHERE id=:uid FOR UPDATE"), {"uid": uid})
    key = {"uid": uid, "op": operation.__name__, "key": command.request_id}
    fingerprint = digest(command.model_dump_json())
    if command.request_id:
        prior = db.execute(
            text("""SELECT fingerprint,outcome FROM requests
          WHERE user_id=:uid AND operation=:op AND request_id=:key"""),
            key,
        ).first()
        if prior:
            if prior.fingerprint != fingerprint:
                raise Rejected("REQUEST_CONFLICT")
            data = prior.outcome
            if "code" in data:
                if data["code"] == "CART_CHANGED":
                    # Keep the failed operation final, but let the caller reconcile
                    # against the current cart under this owner's write lock.
                    from app.commerce.cart import view_cart

                    cart = view_cart(db, actor)
                else:
                    cart = Cart(**data["cart"]) if data["cart"] else None
                if cart:
                    cart.replayed = True
                raise Rejected(
                    data["code"], cart, proposal=data.get("proposal"), replayed=True
                )
            if "review_digest" in data:
                reference = data.pop("review_digest")
                nonce = db.scalar(
                    text("""SELECT nonce FROM reviews WHERE user_id=:uid
                    AND digest=:reference AND state='active' AND expires_at>clock_timestamp()"""),
                    {"uid": uid, "reference": reference},
                )
                if not nonce:
                    raise Rejected("STALE_REVIEW")
                return Review(
                    **(
                        data
                        | {
                            "confirmation_id": digest(nonce + fingerprint),
                            "replayed": True,
                        }
                    )
                )
            return result_type.model_validate(data | {"replayed": True})

    def save(data):
        if command.request_id:
            db.execute(
                text("""INSERT INTO requests VALUES
              (:uid,:op,:key,:fingerprint,CAST(:data AS jsonb))"""),
                key | {"fingerprint": fingerprint, "data": json.dumps(data)},
            )
        db.commit()

    try:
        result = operation(db, uid, command)
    except Rejected as failure:
        # Business rejections may retire a review. Unexpected errors roll back.
        save(failure.data())
        raise
    data = result.model_dump(mode="json")
    if isinstance(result, Review):
        data["review_digest"] = digest(data.pop("confirmation_id"))
    save(data)
    return result
