"""FastAPI admission checks for protected routes."""
from threading import BoundedSemaphore

from fastapi import Depends, HTTPException, Request

from app.core.config import get_settings
from app.core.rate_limit import RESCAN, Rule, charge, client_ip
from app.db.models import Event, User
from app.dependencies import get_current_user, get_owned_event


def by_ip(rule: Rule):
    def check(request: Request):
        charge(request, rule, "ip", client_ip(request))
    return Depends(check)


def by_user(rule: Rule):
    def check(request: Request, user: User = Depends(get_current_user)):
        charge(request, rule, "user", user.id)
    return Depends(check)


def limit_rescan(request: Request, event: Event = Depends(get_owned_event)):
    # Check ownership first so another user cannot exhaust this event's quota.
    charge(request, RESCAN, "event", event.id)


# Face search runs in worker threads. Avoid an unbounded queue behind the
# model's inference lock. This concurrency limit applies per server process.
_search_slots = BoundedSemaphore(get_settings().face_search_concurrency)


def search_slot():
    if not _search_slots.acquire(blocking=False):
        raise HTTPException(503, "Face search is busy. Please try again shortly.",
                            headers={"Retry-After": "2"})
    try:
        yield
    finally:
        _search_slots.release()
