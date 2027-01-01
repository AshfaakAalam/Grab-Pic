import secrets
from datetime import datetime, timezone
from typing import Annotated

from email_validator import EmailNotValidError, validate_email
from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.auth import (
    COOKIE_NAME,
    SESSION_LIFETIME,
    password_hasher,
    password_matches,
    token_hash,
    validate_password,
)
from app.core.config import get_settings
from app.core.rate_limit import LOGIN, REGISTER, charge
from app.core.templating import templates
from app.db.database import get_db
from app.db.models import LoginSession, User
from app.dependencies import optional_user
from app.rate_limits import by_ip

router = APIRouter(prefix="/auth")


def account_form(request: Request, registering: bool, error: str = "", status: int = 200):
    return templates.TemplateResponse(
        request, "account.html", {"registering": registering, "error": error},
        status_code=status,
    )


@router.get("/register")
def register_page(request: Request, user: User | None = Depends(optional_user)):
    if user:
        return RedirectResponse(request.url_for("my_events"), status_code=303)
    return account_form(request, True)


@router.get("/login")
def login_page(request: Request, user: User | None = Depends(optional_user)):
    if user:
        return RedirectResponse(request.url_for("my_events"), status_code=303)
    return account_form(request, False)


def secure_cookie(request: Request) -> bool:
    return request.url.scheme == "https" or get_settings().session_cookie_secure


def start_session(request: Request, db: Session, user_id: int):
    token = secrets.token_urlsafe(32)
    old_digest = token_hash(request.cookies.get(COOKIE_NAME, ""))
    db.execute(delete(LoginSession).where(
        (LoginSession.token_hash == old_digest) | (LoginSession.expires_at <= func.now())
    ))
    db.add(LoginSession(
        token_hash=token_hash(token),
        user_id=user_id,
        expires_at=datetime.now(timezone.utc) + SESSION_LIFETIME,
    ))
    db.commit()
    # Only return to our fixed confirmation page, never to an arbitrary URL.
    target = "my_events"
    if request.query_params.get("invite") == "1":
        target = "confirm_invite"
    elif request.query_params.get("create") == "1":
        target = "create_event"
    response = RedirectResponse(request.url_for(target), status_code=303)
    response.set_cookie(
        COOKIE_NAME, token, max_age=int(SESSION_LIFETIME.total_seconds()),
        httponly=True, secure=secure_cookie(request), samesite="lax",
    )
    return response


def normalized_email(value: str) -> str:
    return validate_email(value.strip(), check_deliverability=False).normalized.lower()


@router.post("/register", dependencies=[by_ip(REGISTER)])
def register(
    request: Request,
    email: Annotated[str, Form()] = "",
    password: Annotated[str, Form()] = "",
    db: Session = Depends(get_db),
):
    try:
        address = normalized_email(email)
    except EmailNotValidError:
        return account_form(request, True, "Enter a valid email address.", 400)
    try:
        validate_password(password)
    except ValueError as exc:
        return account_form(request, True, str(exc), 400)

    # An existing row, including a passwordless demo account, can never be claimed.
    user_id = db.scalar(
        insert(User)
        .values(email=address, password_hash=password_hasher.hash(password))
        .on_conflict_do_nothing(index_elements=[User.email])
        .returning(User.id)
    )
    if user_id is None:
        return account_form(request, True, "This address is unavailable. Try signing in.", 409)
    return start_session(request, db, user_id)


@router.post("/login", dependencies=[by_ip(LOGIN)])
def login(
    request: Request,
    email: Annotated[str, Form()] = "",
    password: Annotated[str, Form()] = "",
    db: Session = Depends(get_db),
):
    try:
        address = normalized_email(email)
    except EmailNotValidError:
        address = None
    if address:
        charge(request, LOGIN, "email", address)
    # Serialize login with password changes so an old password cannot issue
    # a session immediately after a reset has revoked existing sessions.
    user = db.scalar(select(User).where(User.email == address).with_for_update()) if address else None
    encoded = user.password_hash if user else None
    if len(password) > 128 or not password_matches(encoded, password) or user is None:
        return account_form(request, False, "Invalid email or password.", 401)
    if password_hasher.check_needs_rehash(encoded):
        user.password_hash = password_hasher.hash(password)
    return start_session(request, db, user.id)


@router.post("/logout")
def logout(request: Request, db: Session = Depends(get_db)):
    digest = token_hash(request.cookies.get(COOKIE_NAME, ""))
    db.execute(delete(LoginSession).where(LoginSession.token_hash == digest))
    db.commit()
    response = RedirectResponse(request.url_for("login_page"), status_code=303)
    response.delete_cookie(COOKIE_NAME, httponly=True, secure=secure_cookie(request))
    return response
