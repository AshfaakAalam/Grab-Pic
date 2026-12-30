"""Owners can share an event for seven days. Joining requires explicit consent."""
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Path, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.auth import token_hash
from app.core.config import Settings, get_settings
from app.core.rate_limit import INVITE
from app.core.templating import templates
from app.db.database import get_db
from app.db.models import Event, EventInvite, EventMember, User
from app.dependencies import get_current_user, get_owned_event, optional_user
from app.rate_limits import by_user
from app.routes.auth import secure_cookie

router = APIRouter()
PENDING = "grabpic_invite"


def manage_page(request: Request, db: Session, event: Event, link: str | None = None):
    members = db.scalars(
        select(User).join(EventMember).where(EventMember.event_id == event.id).order_by(User.email)
    ).all()
    expires = db.scalar(select(EventInvite.expires_at).where(
        EventInvite.event_id == event.id, EventInvite.expires_at > func.now()
    ))
    return templates.TemplateResponse(request, "invite.html", {
        "event": event, "members": members, "link": link, "expires": expires,
    })


@router.get("/events/{event_id}/invite")
def manage_invites(request: Request, event: Event = Depends(get_owned_event), db: Session = Depends(get_db)):
    return manage_page(request, db, event)


def revoke_links(db: Session, event: Event):
    # Serialize rotation and revocation, including when no link exists yet.
    db.execute(select(Event.id).where(Event.id == event.id).with_for_update(key_share=True))
    db.execute(delete(EventInvite).where(EventInvite.event_id == event.id))


@router.post("/events/{event_id}/invite", dependencies=[by_user(INVITE)])
def issue_invite(
    request: Request,
    event: Event = Depends(get_owned_event),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    revoke_links(db, event)
    token = secrets.token_urlsafe(32)
    db.add(EventInvite(token_hash=token_hash(token), event_id=event.id,
                       expires_at=datetime.now(timezone.utc) + timedelta(days=7)))
    db.commit()
    # Keep the secret out of access logs. The join page exchanges it for a short-lived cookie.
    # Prefer the configured public origin when deployed behind a reverse proxy.
    base = settings.app_base_url
    invite_url = (f"{base}join" if base.host not in {"localhost", "127.0.0.1", "[::1]"}
                  else request.url_for("open_invite"))
    link = f"{invite_url}#{token}"
    return manage_page(request, db, event, link)


@router.post("/events/{event_id}/invite/revoke")
def revoke_invite(request: Request, event: Event = Depends(get_owned_event), db: Session = Depends(get_db)):
    revoke_links(db, event)
    db.commit()
    return RedirectResponse(request.url_for("manage_invites", event_id=event.id), status_code=303)


@router.post("/events/{event_id}/members/{member_id}/remove")
def remove_member(
    request: Request,
    member_id: Annotated[int, Path(gt=0, le=2_147_483_647)],
    event: Event = Depends(get_owned_event),
    db: Session = Depends(get_db),
):
    # Prevent immediate rejoining with the link that originally granted access.
    revoke_links(db, event)
    removed = db.execute(delete(EventMember).where(
        EventMember.event_id == event.id, EventMember.user_id == member_id
    ))
    if not removed.rowcount:
        db.rollback()
        raise HTTPException(404, "Member not found.")
    db.commit()
    return RedirectResponse(request.url_for("manage_invites", event_id=event.id), status_code=303)


def lookup(db: Session, token: str, *, lock=False) -> Event:
    if re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        stmt = select(Event).join(EventInvite).where(
            EventInvite.token_hash == token_hash(token), EventInvite.expires_at > func.now()
        )
        if lock:
            stmt = stmt.with_for_update(of=EventInvite)
        event = db.scalar(stmt)
        if event is not None:
            return event
    raise HTTPException(410, "This invitation is invalid or expired. Ask the owner for a new link.")


@router.get("/join")
def open_invite(request: Request):
    return templates.TemplateResponse(request, "join.html", {"opening": True})


@router.post("/join")
def prepare_invite(request: Request, token: Annotated[str, Form()] = "", db: Session = Depends(get_db)):
    lookup(db, token)
    response = RedirectResponse(request.url_for("confirm_invite"), status_code=303)
    response.set_cookie(PENDING, token, max_age=1800, httponly=True,
                        secure=secure_cookie(request), samesite="lax", path="/join")
    return response


@router.get("/join/confirm")
def confirm_invite(
    request: Request, user: User | None = Depends(optional_user), db: Session = Depends(get_db),
):
    token = request.cookies.get(PENDING, "")
    event = lookup(db, token)
    if user and (event.user_id == user.id or db.get(EventMember, (event.id, user.id))):
        return joined(request, event)
    return templates.TemplateResponse(request, "join.html", {"event": event})


def joined(request: Request, event: Event):
    response = RedirectResponse(request.url_for("upload_photo", event_id=event.id), status_code=303)
    response.delete_cookie(PENDING, path="/join")
    return response


@router.post("/join/confirm")
def accept_invite(
    request: Request,
    event_id: Annotated[int, Form()],
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    event = lookup(db, request.cookies.get(PENDING, ""), lock=True)
    if event.id != event_id:
        raise HTTPException(409, "Your invitation changed. Reopen the original link.")
    if event.user_id != user.id:
        db.execute(insert(EventMember).values(event_id=event.id, user_id=user.id).on_conflict_do_nothing())
    db.commit()
    return joined(request, event)
