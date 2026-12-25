from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request

from app.catalog.menu import MenuNotFound, get_menu
from app.catalog.models import RestaurantID
from app.catalog.paging import StaleCursor
from app.catalog.search import search
from app.commerce.cart import edit_cart, view_cart
from app.commerce.checkout import place_order, preview_order
from app.commerce.contracts import Cart, CartEdit, Order, Place, Preview, Review
from app.core.database import DB
from app.core.security import Principal, authenticate, bearer, browser_user
from app.transport.contracts import (
    MenuFilters,
    MenuQuery,
    MenuResult,
    SearchFilters,
    SearchQuery,
    SearchResult,
)

router = APIRouter()


def reader(request: Request, db: DB) -> Principal:
    if "authorization" in request.headers:
        actor = authenticate(db, bearer(request))
    else:
        actor = browser_user(request, db)
    for key in request.query_params:
        if key != "exclusions" and len(request.query_params.getlist(key)) > 1:
            raise HTTPException(422, "Repeat only the exclusions parameter")
    return actor


@router.get("/api/restaurants")
def restaurants(
    filters: Annotated[SearchFilters, Query()], request: Request, db: DB
) -> SearchResult:
    try:
        return search(db, reader(request, db), SearchQuery(**filters.model_dump()))
    except StaleCursor:
        raise HTTPException(
            409, "STALE_CURSOR. Restart the search without cursor."
        ) from None


@router.get("/api/restaurants/{restaurant_id}/menu")
def menu(
    restaurant_id: RestaurantID,
    filters: Annotated[MenuFilters, Query()],
    request: Request,
    db: DB,
) -> MenuResult:
    actor = reader(request, db)
    query = MenuQuery(restaurant_id=restaurant_id, **filters.model_dump())
    try:
        return get_menu(db, actor, query)
    except MenuNotFound:
        raise HTTPException(404, "NOT_FOUND") from None


@router.get("/api/cart")
def cart_view(request: Request, db: DB) -> Cart:
    return view_cart(db, reader(request, db))


@router.post("/api/cart")
def cart_edit(command: CartEdit, request: Request, db: DB) -> Cart:
    return edit_cart(db, reader(request, db), command)


@router.post("/api/orders/preview")
def review(command: Preview, request: Request, db: DB) -> Review:
    return preview_order(db, reader(request, db), command)


@router.post("/api/orders")
def place(command: Place, request: Request, db: DB) -> Order | Review:
    return place_order(db, reader(request, db), command)
