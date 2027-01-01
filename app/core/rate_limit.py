"""Shared Redis token buckets. All operations here are synchronous."""
import hashlib
import logging
from dataclasses import dataclass
from functools import lru_cache
from ipaddress import ip_address

from fastapi import HTTPException, Request
from redis import Redis, RedisError
from redis.backoff import NoBackoff
from redis.retry import Retry

from app.core.config import get_settings

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Rule:
    name: str
    capacity: int
    refill: int  # tokens added over the period, continuously
    period_seconds: int = 60


GLOBAL = Rule("global", 300, 300)
LOGIN = Rule("login", 5, 5)
REGISTER = Rule("register", 3, 3, 600)
FORGOT = Rule("forgot", 3, 3, 900)
RESET = Rule("reset", 5, 5, 600)
CREATE_EVENT = Rule("create_event", 5, 5)
UPLOAD = Rule("upload", 100, 60)
COMPLETE = Rule("complete", 100, 60)
SEARCH = Rule("search", 5, 5)
RESCAN = Rule("rescan", 1, 1, 300)
INVITE = Rule("invite", 5, 5)
DELETE = Rule("delete", 10, 10)
PHOTO = Rule("photo", 250, 250)
DEMO_UNLOCK = Rule("demo_unlock", 5, 5)

# Use Redis time across workers. One token equals period_ms credits, so even
# sub-token refills need no floating point storage. Expire at full refill.
_SCRIPT = """
redis.replicate_commands()
local capacity, refill, period, cost = unpack(ARGV)
local full = capacity * period
local needed = cost * period
local clock = redis.call('TIME')
local now = clock[1] * 1000 + math.floor(clock[2] / 1000)
local old = redis.call('HMGET', KEYS[1], 'credit', 'at')
local last = tonumber(old[2]) or now
now = math.max(now, last)
local credit = math.min(full, (tonumber(old[1]) or full) + (now - last) * refill)
if credit < needed then
    return math.ceil((needed - credit) / (refill * 1000))
end
credit = credit - needed
redis.call('HSET', KEYS[1], 'credit', credit, 'at', now)
redis.call('PEXPIRE', KEYS[1], math.ceil((full - credit) / refill))
return 0
"""


def client_ip(request: Request) -> str:
    # Uvicorn resolves forwarded addresses only for configured trusted peers.
    # Never read raw X-Forwarded-For or CF-Connecting-IP here.
    try:
        addr = ip_address(request.client.host)
    except (AttributeError, ValueError):
        return "unknown"
    return str(getattr(addr, "ipv4_mapped", None) or addr)


class Limiter:
    def __init__(self, client: Redis):
        self.consume = client.register_script(_SCRIPT)

    def check(self, rule: Rule, scope: str, subject: str | int, cost: int = 1):
        if not 1 <= cost <= rule.capacity:
            raise ValueError("Invalid token cost")
        digest = hashlib.sha256(str(subject).encode()).hexdigest()
        key = f"grabpic:rate:v1:{rule.name}:{scope}:{digest}"
        try:
            wait = self.consume(keys=[key], args=[
                rule.capacity, rule.refill, rule.period_seconds * 1000, cost,
            ])
        except RedisError as exc:
            # A configured limiter must never silently disappear during an outage.
            logger.warning("Rate limiter unavailable (%s)", type(exc).__name__)
            raise HTTPException(503, "Service temporarily unavailable. Please try again shortly.",
                                headers={"Retry-After": "5"}) from None
        if wait:
            raise HTTPException(429, "Too many requests. Please wait before trying again.",
                                headers={"Retry-After": str(wait)})


@lru_cache
def get_limiter() -> Limiter | None:
    url = get_settings().redis_url.get_secret_value().strip()
    if not url:
        logger.warning("REDIS_URL is unset. Request rate limits are disabled.")
        return None
    # A timed-out write may already have consumed tokens. Do not replay it.
    client = Redis.from_url(url, socket_connect_timeout=0.5, socket_timeout=0.5,
                            retry=Retry(NoBackoff(), 0), max_connections=64)
    return Limiter(client)


def charge(request: Request, rule: Rule, scope: str, subject: str | int, cost: int = 1):
    limiter = request.state.limiter
    if limiter is not None:
        limiter.check(rule, scope, subject, cost)
