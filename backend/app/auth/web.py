"""HTTP-level helpers: client address, cookie handling and the Origin check that complements the CSRF token."""
from __future__ import annotations

from typing import Optional, Set
from urllib.parse import urlsplit

from fastapi import Request, Response

from app.core.config import settings
from app.core.exceptions import BadOriginError

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
CSRF_HEADER = "X-CSRF-Token"


def client_ip(request: Request) -> str:
    """The caller's address. Behind trusted proxies (Render's load balancer, then the Next.js rewrite) the real address is
    the Nth entry from the END of X-Forwarded-For (TRUSTED_XFF_INDEX; 0 = ignore the header and use the socket peer).
    Entries before it are client-supplied and are never trusted."""
    n = settings.TRUSTED_XFF_INDEX
    if n > 0:
        parts = [p.strip() for p in (request.headers.get("x-forwarded-for") or "").split(",") if p.strip()]
        if len(parts) >= n:
            return parts[-n][:64]
    return (request.client.host if request.client else "unknown")[:64]


_SHARED = {"127.0.0.1", "::1", "localhost", "unknown", "testclient"}


def is_shared_address(ip: str) -> bool:
    """True when the address is the reverse proxy itself (loopback) or unknown: every visitor would share one rate-limit bucket."""
    return ip in _SHARED


def ip_limit(base: int, ip: str):
    """Per-address limits only make sense with a real client address. When all visitors appear as one shared address (the proxy,
    until TRUSTED_XFF_INDEX is configured) NO per-address bucket is used at all: otherwise one attacker could lock everyone out.
    The per-account limit, the 256-bit tokens and the serialised Argon2 work still bound abuse."""
    return None if is_shared_address(ip) else base


def _origin_of(url: str) -> Optional[str]:
    p = urlsplit(url)
    return f"{p.scheme}://{p.netloc}".lower() if p.scheme and p.netloc else None


def allowed_origins() -> Set[str]:
    """Hosted: exactly the public origin. Local: also the configured development origins."""
    out = set() if settings.is_hosted else {o for o in (_origin_of(u) for u in settings.BACKEND_CORS_ORIGINS) if o}
    if settings.PUBLIC_BASE_URL:
        o = _origin_of(settings.PUBLIC_BASE_URL)
        if o:
            out.add(o)
    return out


def enforce_origin(request: Request) -> None:
    """For state-changing requests: when the browser sends an Origin (it always does for cross-site POSTs), it must be ours."""
    if request.method in SAFE_METHODS:
        return
    origin = request.headers.get("origin")
    if origin is None:
        return
    if origin.lower() not in allowed_origins():
        raise BadOriginError("This request came from an untrusted origin.")


def cookie_name() -> str:
    return ("__Host-" if settings.SESSION_COOKIE_SECURE else "") + "evz_session"


def set_session_cookie(response: Response, raw: str) -> None:
    response.set_cookie(cookie_name(), raw, max_age=settings.SESSION_ABSOLUTE_HOURS * 3600, httponly=True,
                        secure=settings.SESSION_COOKIE_SECURE, samesite="lax", path="/")


def clear_session_cookie(response: Response) -> None:
    response.delete_cookie(cookie_name(), path="/", secure=settings.SESSION_COOKIE_SECURE, httponly=True, samesite="lax")


def public_link(path_fragment: str) -> str:
    base = (settings.PUBLIC_BASE_URL or "").rstrip("/")
    return f"{base}{path_fragment}"
