"""Construct the complete proposed draft in memory before writing any line."""

import json
from dataclasses import dataclass
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.accounts.service import profile_row
from app.catalog.eta import eta_minutes
from app.catalog.models import Dish
from app.commerce.contracts import Cart, CartEdit, Constraints, Line, Preferences
from app.commerce.operations import Rejected, execute, retire
from app.commerce.policy import MAX_QUANTITY, FoodRules
from app.core.security import digest


@dataclass
class Draft:
    uid: UUID
    version: int
    restaurant_id: str | None
    constraints: Constraints
    items: dict[str, tuple[int, Preferences]]
    profile: dict
    switch_quote: dict | None

    @classmethod
    def load(cls, db: Session, uid: UUID, *, reading=False):
        lock = "FOR SHARE" if reading else "FOR UPDATE"
        header = db.execute(
            text(f"SELECT * FROM carts WHERE user_id=:uid {lock}"), {"uid": uid}
        ).one()
        lines = db.execute(
            text("SELECT * FROM cart_lines WHERE user_id=:uid ORDER BY dish_id"),
            {"uid": uid},
        )
        items = {
            row.dish_id: (row.quantity, Preferences(**row.preferences)) for row in lines
        }
        return cls(
            uid,
            header.version,
            header.restaurant_id,
            Constraints(**header.constraints),
            items,
            profile_row(db, uid),
            header.switch_quote,
        )

    def quote(self, db: Session) -> Cart:
        p = self.profile
        c = self.constraints
        cart = Cart(
            version=self.version,
            restaurant_id=self.restaurant_id,
            lines=[],
            total=0,
            eta_minutes=None,
            constraints=c,
            conflicts=[],
        )
        if not self.items:
            return cart
        restaurant = db.execute(
            text("""SELECT city,is_open,lat,lng FROM restaurants
            WHERE id=:rid FOR SHARE"""),
            {"rid": self.restaurant_id},
        ).one()
        rows = db.execute(
            text("""SELECT * FROM dishes WHERE id=ANY(:ids)
            ORDER BY id FOR SHARE"""),
            {"ids": list(self.items)},
        ).mappings()
        dishes = [Dish(**row) for row in rows]
        if len(dishes) != len(self.items):
            raise Rejected("NOT_FOUND")
        # Preserve a readable draft for recovery, but never approve a mixed cart.
        if any(d.restaurant_id != self.restaurant_id for d in dishes):
            cart.conflicts.append("RESTAURANT_CHANGED")
        rules = FoodRules(p["diet"], frozenset(p["allergens"]), p["budget"]).narrow(
            exclusions=c.exclusions, max_price=c.max_price, veg_only=c.veg_only
        )
        cart.total = sum(d.price * self.items[d.id][0] for d in dishes)
        cart.eta_minutes = eta_minutes(
            (restaurant.lat, restaurant.lng),
            (p["lat"], p["lng"]),
            [d.prep_minutes for d in dishes],
        )
        for dish in dishes:
            qty, prefs = self.items[dish.id]
            subtotal = qty * dish.price
            cart.lines.append(
                Line(
                    dish_id=dish.id,
                    name=dish.name,
                    quantity=qty,
                    unit_price=dish.price,
                    subtotal=subtotal,
                    allergens=dish.allergens,
                    veg_type=dish.veg_type,
                    jain_friendly=dish.jain_friendly,
                    spice_level=dish.spice_level,
                    preferences=prefs,
                )
            )
            cart.conflicts.extend(
                rules.conflicts(
                    dish,
                    is_open=restaurant.is_open,
                    same_city=restaurant.city == p["city"],
                    quantity=qty,
                    other_total=cart.total - subtotal,
                    **prefs.model_dump(),
                )
            )
        if c.max_eta_minutes and cart.eta_minutes > c.max_eta_minutes:
            cart.conflicts.append("ETA_EXCEEDED")
        cart.conflicts = list(dict.fromkeys(cart.conflicts))
        return cart

    def check_version(self, db, expected):
        if expected is not None and expected != self.version:
            raise Rejected("CART_CHANGED", self.quote(db))

    def change(self, db: Session, cmd: CartEdit) -> Cart | None:
        removed = None
        if (
            cmd.operation != "add" or cmd.switch_restaurant
        ) and cmd.expected_version is None:
            raise Rejected("VERSION_REQUIRED", self.quote(db))
        self.check_version(db, cmd.expected_version)
        target = cmd.dish_id
        if cmd.operation == "remove":
            if target not in self.items:
                raise Rejected("LINE_NOT_FOUND")
            del self.items[target]
            rid = self.restaurant_id
        else:
            rid = db.scalar(
                text("SELECT restaurant_id FROM dishes WHERE id=:id"), {"id": target}
            )
            if not rid:
                raise Rejected("NOT_FOUND")
            if self.restaurant_id and rid != self.restaurant_id:
                if cmd.operation not in {"add", "switch"}:
                    raise Rejected("INVALID_SWITCH")
                removed = self.quote(db)
                self.items.clear()
            elif cmd.switch_restaurant or cmd.operation == "switch":
                raise Rejected("INVALID_SWITCH")
            if (
                cmd.operation in {"set", "replace"}
                and (cmd.old_dish_id or target) not in self.items
            ):
                raise Rejected("LINE_NOT_FOUND")
            if cmd.old_dish_id:
                if target in self.items:
                    raise Rejected("DUPLICATE_LINE")
                del self.items[cmd.old_dish_id]
            old, prefs = self.items.get(target, (0, Preferences()))
            quantity = cmd.quantity + (old if cmd.operation == "add" else 0)
            if quantity > MAX_QUANTITY:
                raise Rejected("QUANTITY_LIMIT")
            if (
                cmd.operation == "add"
                and target in self.items
                and cmd.preferences
                and cmd.preferences != prefs
            ):
                raise Rejected("PREFERENCE_CONFLICT")
            self.items[target] = (quantity, cmd.preferences or prefs)
        self.constraints = (
            self.constraints.narrow(cmd.constraints) if self.items else Constraints()
        )
        self.restaurant_id = rid if self.items else None
        self.version += 1
        return removed

    def check_switch(
        self, db: Session, cmd: CartEdit, removed: Cart, replacement: Cart
    ):
        # Bind consent to both sides of the edit. The cart row is already locked.
        fingerprint = digest(
            json.dumps(
                [
                    removed.model_dump(),
                    replacement.model_dump(),
                    self.profile["revision"],
                ],
                sort_keys=True,
            )
        )
        prior = self.switch_quote
        changed = prior is not None and prior["fingerprint"] != fingerprint
        if prior is None or changed:
            quote = {
                "fingerprint": fingerprint,
                "id": uuid4().hex,
                "require_id": changed or cmd.switch_restaurant,
            }
            db.execute(
                text("""UPDATE carts SET switch_quote=CAST(:quote AS jsonb)
                    WHERE user_id=:uid"""),
                {"uid": self.uid, "quote": json.dumps(quote)},
            )
        else:
            quote = prior
            # An older client can approve the first unambiguous proposal for
            # this revision. After a re-quote only an exact ID is safe.
            if cmd.switch_restaurant and (
                cmd.proposal_id == quote["id"]
                or (not cmd.proposal_id and not quote["require_id"])
            ):
                return
        stale = cmd.switch_restaurant and (changed or cmd.proposal_id is not None)
        raise Rejected(
            "SWITCH_CHANGED" if stale else "SWITCH_REQUIRED",
            removed,
            proposal={
                "proposal_id": quote["id"],
                "expected_version": removed.version,
                "replacement": replacement.model_dump(mode="json"),
            },
        )

    def save(self, db: Session):
        db.execute(
            text("""UPDATE carts SET version=:version,restaurant_id=:rid,switch_quote=NULL,
            constraints=CAST(:constraints AS jsonb) WHERE user_id=:uid"""),
            {
                "version": self.version,
                "rid": self.restaurant_id,
                "uid": self.uid,
                "constraints": self.constraints.model_dump_json(),
            },
        )
        db.execute(text("DELETE FROM cart_lines WHERE user_id=:uid"), {"uid": self.uid})
        if self.items:
            db.execute(
                text(
                    """INSERT INTO cart_lines VALUES (:uid,:dish,:qty,CAST(:prefs AS jsonb))"""
                ),
                [
                    {"uid": self.uid, "dish": d, "qty": q, "prefs": p.model_dump_json()}
                    for d, (q, p) in self.items.items()
                ],
            )


def _edit_cart(db, uid, cmd):
    draft = Draft.load(db, uid)
    removed = draft.change(db, cmd)
    cart = draft.quote(db)
    # A profile change or closure may block multiple lines. Let the owner
    # discard them one at a time. Preview still rejects any remaining conflict.
    removing_only = cmd.operation == "remove" and cmd.constraints == Constraints()
    if cart.conflicts and not removing_only:
        raise Rejected(cart.conflicts[0])
    if removed:
        draft.check_switch(db, cmd, removed, cart)
    retire(db, uid)
    draft.save(db)
    return cart


def edit_cart(db, actor, command):
    return execute(db, actor, command, _edit_cart, Cart)


def view_cart(db, actor, query=None):
    return Draft.load(db, actor.user_id, reading=True).quote(db)
