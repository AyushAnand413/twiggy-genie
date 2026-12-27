from sqlalchemy import text
from sqlalchemy.orm import Session

from app.catalog.models import Dish
from app.commerce.policy import FoodRules
from app.core.security import Principal
from app.transport.contracts import MenuDish, MenuQuery, MenuResult


class MenuNotFound(Exception):
    pass


def get_menu(db: Session, actor: Principal, query: MenuQuery) -> MenuResult:
    header = db.execute(
        text("""
        SELECT r.name,r.is_open,p.diet,p.allergens,p.budget,r.city=p.city AS same_city
        FROM restaurants r CROSS JOIN profiles p
        WHERE r.id=:restaurant AND p.user_id=:owner
    """),
        {"restaurant": query.restaurant_id, "owner": actor.user_id},
    ).one_or_none()
    if not header:
        raise MenuNotFound
    rules = FoodRules(header.diet, frozenset(header.allergens), header.budget).narrow(
        exclusions=query.exclusions
    )
    rows = db.execute(
        text("""
        SELECT * FROM dishes WHERE restaurant_id=:id ORDER BY id
    """),
        {"id": query.restaurant_id},
    ).mappings()
    dishes = []
    for row in rows:
        dish = Dish.model_validate(dict(row))
        if query.veg_only and dish.veg_type != "veg":
            continue
        if query.max_price is not None and dish.price > query.max_price:
            continue
        if query.min_spice is not None and dish.spice_level < query.min_spice:
            continue
        reasons = rules.conflicts(
            dish, is_open=header.is_open, same_city=header.same_city
        )
        dishes.append(MenuDish(**row, eligible=not reasons, reasons=reasons))
    return MenuResult(
        restaurant_id=query.restaurant_id,
        name=header.name,
        is_open=header.is_open,
        dishes=dishes,
    )
