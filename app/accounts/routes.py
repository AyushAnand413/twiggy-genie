from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from app.accounts import service
from app.accounts.schemas import EvalProfile, Login, ProfileEdit, Signup, TokenResponse
from app.core.database import DB
from app.core.security import (
    COOKIE,
    LIFETIMES,
    Principal,
    authenticate,
    browser_user,
    csrf,
    throttle,
)

router = APIRouter(prefix="/api")
Browser = Annotated[Principal, Depends(browser_user)]


@router.post("/eval/token")
def evaluator(profile: EvalProfile, request: Request, db: DB) -> TokenResponse:
    throttle(request, db, "eval", 90)
    return service.issue_eval_token(profile, db)


def _session_response(response: Response, token: str):
    response.set_cookie(
        COOKIE,
        token,
        secure=True,
        httponly=True,
        samesite="lax",
        max_age=int(LIFETIMES["session"].total_seconds()),
    )
    return {"csrf_token": csrf(token)}


@router.post("/guest", status_code=201)
def guest(request: Request, response: Response, db: DB):
    if COOKIE in request.cookies:
        try:
            authenticate(db, request.cookies[COOKIE], browser=True)
        except HTTPException as exc:
            if exc.status_code != 401:
                raise
        else:
            raise HTTPException(409, "A session already exists")
    throttle(request, db, "guest", 15)
    return _session_response(response, service.guest(db))


@router.post("/signup", status_code=201)
def signup(data: Signup, request: Request, response: Response, db: DB):
    throttle(request, db, "signup", 10)
    try:
        token = service.signup(db, data)
    except service.LoginUnavailable:
        raise HTTPException(409, "Login unavailable") from None
    return _session_response(response, token)


@router.post("/login")
def login(data: Login, request: Request, response: Response, db: DB):
    throttle(request, db, "login", 15)
    try:
        token = service.login(db, data)
    except service.InvalidCredentials:
        raise HTTPException(401, "Invalid credentials") from None
    return _session_response(response, token)


@router.post("/logout", status_code=204)
def logout(actor: Browser, db: DB, response: Response):
    service.logout(db, actor)
    response.delete_cookie(COOKIE, secure=True, httponly=True, samesite="lax")


@router.get("/profile")
def get_profile(request: Request, actor: Browser, db: DB):
    return service.profile_row(db, actor.user_id) | {
        "csrf_token": csrf(request.cookies[COOKIE])
    }


@router.patch("/profile")
def edit_profile(changes: ProfileEdit, actor: Browser, db: DB):
    try:
        return service.edit_profile(changes, actor, db)
    except service.StaleProfile:
        raise HTTPException(409, "Profile changed. Refresh before saving.") from None
    except service.InvalidProfile as exc:
        raise HTTPException(422, str(exc)) from None


@router.post("/me/tokens", status_code=201)
def assistant_token(request: Request, actor: Browser, db: DB):
    throttle(request, db, "assistant", 15)
    return service.assistant_token(db, actor)


@router.delete("/me/tokens/{key}", status_code=204)
def revoke(key: UUID, actor: Browser, db: DB):
    try:
        service.revoke(key, actor, db)
    except service.TokenNotFound:
        raise HTTPException(404, "Token not found") from None
