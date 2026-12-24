from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.orm import Session

from app.catalog.menu import MenuNotFound, get_menu
from app.catalog.models import RestaurantID
from app.db import session
from app.security import authenticate, bearer, browser_user
from app.transport.contracts import MenuFilters, MenuQuery, MenuResult

router = APIRouter()


@router.get("/api/restaurants/{restaurant_id}/menu")
def menu(
    restaurant_id: RestaurantID,
    filters: Annotated[MenuFilters, Query()],
    request: Request,
    db: Session = Depends(session),
) -> MenuResult:
    if "authorization" in request.headers:
        actor = authenticate(db, bearer(request))
    else:
        actor = browser_user(request, db)
    for key in request.query_params:
        if key != "exclusions" and len(request.query_params.getlist(key)) > 1:
            raise HTTPException(422, "Repeat only the exclusions parameter")
    query = MenuQuery(restaurant_id=restaurant_id, **filters.model_dump())
    try:
        return get_menu(db, actor, query)
    except MenuNotFound:
        raise HTTPException(404, "NOT_FOUND") from None
