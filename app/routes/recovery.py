import re
import secrets
from datetime import timedelta
from typing import Annotated

from email_validator import EmailNotValidError
from fastapi import APIRouter, BackgroundTasks, Depends, Form, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from app.core.auth import COOKIE_NAME, password_hasher, token_hash, validate_password
from app.core.config import Settings, get_settings
from app.core.rate_limit import FORGOT, RESET, charge
from app.core.templating import templates
from app.db.database import get_db
from app.db.models import LoginSession, User
from app.rate_limits import by_ip
from app.routes.auth import normalized_email, secure_cookie
from app.services.reset_email import RESET_LIFETIME, send_reset_email

router = APIRouter(prefix="/auth")
RESEND_DELAY = timedelta(minutes=1)


def page(request: Request, step: str, *, status=200, error="", token=""):
    return templates.TemplateResponse(
        request, "recovery.html", {"step": step, "error": error, "token": token},
        status_code=status,
    )


@router.get("/forgot-password")
def forgot_password(request: Request):
    return page(request, "request")


@router.post("/forgot-password", dependencies=[by_ip(FORGOT)])
def request_reset(
    request: Request,
    background: BackgroundTasks,
    email: Annotated[str, Form()] = "",
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    if not settings.smtp_host or not settings.smtp_from:
        return page(request, "request", status=503,
                    error="Password reset email is unavailable. Please contact the site administrator.")
    try:
        address = normalized_email(email)
    except EmailNotValidError:
        return page(request, "request", status=400, error="Enter a valid email address.")

    charge(request, FORGOT, "email", address)
    token = secrets.token_urlsafe(32)
    # One atomic update also enforces the cooldown across multiple workers.
    recipient = db.scalar(
        update(User)
        .where(
            User.email == address,
            User.password_hash.is_not(None),
            User.reset_requested_at.is_(None) | (User.reset_requested_at <= func.now() - RESEND_DELAY),
        )
        .values(reset_token_hash=token_hash(token), reset_requested_at=func.now())
        .returning(User.email)
    )
    db.commit()
    if recipient:
        background.add_task(send_reset_email, settings, recipient, token)
    return page(request, "sent")


@router.get("/reset-password")
def reset_password(request: Request):
    return page(request, "reset")


@router.post("/reset-password", dependencies=[by_ip(RESET)])
def change_password(
    request: Request,
    token: Annotated[str, Form()] = "",
    password: Annotated[str, Form()] = "",
    confirm_password: Annotated[str, Form()] = "",
    db: Session = Depends(get_db),
):
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        return page(request, "invalid", status=400)

    # Hold the row lock through password change, token consumption and logout.
    user = db.scalar(
        select(User).where(
            User.reset_token_hash == token_hash(token),
            User.reset_requested_at > func.now() - RESET_LIFETIME,
            User.password_hash.is_not(None),
        ).with_for_update()
    )
    if user is None:
        return page(request, "invalid", status=400)
    try:
        validate_password(password)
        if password != confirm_password:
            raise ValueError("Passwords do not match.")
    except ValueError as exc:
        return page(request, "reset", status=400, error=str(exc), token=token)

    user.password_hash = password_hasher.hash(password)
    user.reset_token_hash = None
    user.reset_requested_at = None
    db.execute(delete(LoginSession).where(LoginSession.user_id == user.id))
    db.commit()
    response = RedirectResponse(request.url_for("reset_complete"), status_code=303)
    response.delete_cookie(COOKIE_NAME, httponly=True, secure=secure_cookie(request))
    return response


@router.get("/reset-complete")
def reset_complete(request: Request):
    return page(request, "complete")
