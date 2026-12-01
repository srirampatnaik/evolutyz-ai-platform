"""Temporary PUBLIC DEMO MODE (``PUBLIC_DEMO_MODE=true``): visitors without an account use the workspace as anonymous guests.

* Identity: a signed, HttpOnly cookie holding a random visitor id. Nothing is stored about a visitor, so no table or migration
  is needed. The id (``anon:<24 hex>``) can never collide with an account, whose id is an e-mail address.
* Rights: CONTENT_EDITOR only, and only over the visitor's OWN drafts and jobs. No review, administration or knowledge management.
* Abuse bounds: a visitor can discard the cookie, so paid work is also limited per network address and per day across ALL visitors
  (see ``app/quota``), in addition to the existing monthly budgets. Writes are throttled per address.
Signed-in accounts are unaffected: a valid account session always takes precedence. Switching the flag off restores sign-in.
"""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import time
from collections import deque
from contextlib import contextmanager
from datetime import timedelta
from typing import Deque, Dict, Iterator, Optional

from fastapi import Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import ratelimit
from app.auth.web import CSRF_HEADER, SAFE_METHODS, client_ip, enforce_origin, ip_limit
from app.core.auth import Principal, Role
from app.core.config import settings
from app.core.exceptions import CsrfError

PREFIX = "anon:"
_VID = re.compile(r"[0-9a-f]{24}")
_writes: Dict[str, Deque[float]] = {}          # address -> recent write times (one process serves the hosted app)
_active_calls = 0                              # visitors' synchronous paid calls running right now


def active() -> bool:
    return settings.PUBLIC_DEMO_MODE and not settings.dev_auth_allowed and len(settings.SESSION_SECRET or "") >= 32


def is_visitor_id(user_id: str) -> bool:
    return user_id.startswith(PREFIX)


def _mac(message: str) -> str:
    return hmac.new((settings.SESSION_SECRET or "").encode(), message.encode(), hashlib.sha256).hexdigest()


def cookie_name() -> str:
    return ("__Host-" if settings.SESSION_COOKIE_SECURE else "") + "evz_visitor"


def csrf_token(visitor_id: str) -> str:
    return _mac(f"csrf-visitor:{visitor_id}")[:48]


def _set_cookie(response: Response, vid: str) -> None:
    ttl = settings.DEMO_VISITOR_TTL_DAYS * 86400
    body = f"{vid}.{int(time.time()) + ttl}"
    response.set_cookie(cookie_name(), f"{body}.{_mac('visitor-cookie:' + body)}", max_age=ttl, httponly=True,
                        secure=settings.SESSION_COOKIE_SECURE, samesite="lax", path="/")


def _read_cookie(request: Request) -> Optional[str]:
    parts = (request.cookies.get(cookie_name()) or "").split(".")
    if len(parts) != 3 or not _VID.fullmatch(parts[0]) or not parts[1].isdigit():
        return None
    if not hmac.compare_digest(_mac(f"visitor-cookie:{parts[0]}.{parts[1]}").encode(), parts[2].encode()):
        return None
    return parts[0] if int(parts[1]) > time.time() else None


def _principal(request: Request, vid: str) -> Principal:
    ip = client_ip(request)
    return Principal(user_id=PREFIX + vid, roles=frozenset({Role.CONTENT_EDITOR}), display_name="Visitor", visitor=True,
                     ip=ip if ip_limit(1, ip) is not None else None)     # a shared (proxy) address is never used as a bucket


def _throttle_writes(ip: Optional[str]) -> None:
    if ip is None:
        return
    now = time.monotonic()
    if len(_writes) > 5000:                                               # bounded memory: forget idle addresses
        for key in [k for k, q in _writes.items() if not q or now - q[-1] > 60]:
            del _writes[key]
    q = _writes.setdefault(ip, deque())
    while q and now - q[0] > 60:
        q.popleft()
    if len(q) >= settings.DEMO_WRITES_PER_IP_PER_MINUTE:
        raise ratelimit.TooManyAttemptsError("Too many requests. Please wait a minute and try again.", {"retry_after_seconds": 60})
    q.append(now)


def visitor_from(request: Request) -> Optional[Principal]:
    """The visitor behind a request that carries no account session. State-changing requests need our Origin and the CSRF token."""
    vid = _read_cookie(request)
    if vid is None:
        return None
    principal = _principal(request, vid)
    if request.method not in SAFE_METHODS:
        enforce_origin(request)
        presented = (request.headers.get(CSRF_HEADER) or "").encode()
        if not hmac.compare_digest(csrf_token(principal.user_id).encode(), presented):
            raise CsrfError("The security token is missing or out of date. Reload the page and try again.")
        _throttle_writes(principal.ip)
    return principal


async def enter(db: AsyncSession, request: Request, response: Response, current: Optional[Principal]) -> Principal:
    """Called by ``/auth/me``: keep the visitor's identity (extending the cookie) or start a new one, limited per address."""
    if current is not None:
        _set_cookie(response, current.user_id[len(PREFIX):])
        return current
    vid = secrets.token_hex(12)
    principal = _principal(request, vid)
    if principal.ip is not None:
        await ratelimit.hit(db, "demo_new_ip", principal.ip, settings.DEMO_NEW_VISITORS_PER_IP_PER_HOUR, timedelta(hours=1))
        await ratelimit.prune(db)
        await db.commit()
    _set_cookie(response, vid)
    return principal


def acquire_call_slot(principal: Principal) -> bool:
    """Bound visitors' simultaneous rewrites / image calls. Returns True when a slot was taken (release it with ``release_call_slot``)."""
    global _active_calls
    if not principal.visitor:
        return False
    if _active_calls >= settings.DEMO_MAX_CONCURRENT_CALLS:
        raise ratelimit.TooManyAttemptsError("The demo is busy right now. Please try again in a minute.", {"retry_after_seconds": 60})
    _active_calls += 1
    return True


def release_call_slot(taken: bool) -> None:
    global _active_calls
    if taken:
        _active_calls -= 1


@contextmanager
def call_slot(principal: Principal) -> Iterator[None]:
    taken = acquire_call_slot(principal)
    try:
        yield
    finally:
        release_call_slot(taken)
