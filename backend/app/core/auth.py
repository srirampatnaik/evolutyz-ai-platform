"""Authentication / authorization dependencies.

``get_current_principal`` is the single seam for identity:
  * development / testing (``settings.dev_auth_allowed``): the clearly isolated header identity in ``app.core.dev_auth``;
  * everywhere else (hosted Early Access): invite-only accounts with server-side cookie sessions (``app.auth``), CSRF-protected.
The development path can never be reached in hosted mode (the settings validator refuses to start with it enabled).
"""
from dataclasses import dataclass
from enum import Enum
from typing import Callable, FrozenSet, Optional

from fastapi import Depends, Request

from app.core.config import settings
from app.core.exceptions import AuthenticationError, AuthorizationError


class Role(str, Enum):
    ADMIN = "admin"                    # invite / manage users. Grants NO review powers: those roles are assigned separately
    BRAND_EDITOR = "brand_editor"      # create / edit / submit drafts, restore versions
    BRAND_REVIEWER = "brand_reviewer"  # approve / reject constitutions
    KNOWLEDGE_EDITOR = "knowledge_editor"      # create sources, upload documents, retry jobs
    KNOWLEDGE_REVIEWER = "knowledge_reviewer"  # approve / reject sources; sees RESTRICTED content
    CONTENT_EDITOR = "content_editor"      # request blog drafts, read drafts
    CONTENT_REVIEWER = "content_reviewer"  # approve / reject drafts (never the draft's requester)


@dataclass(frozen=True)
class Principal:
    user_id: str
    roles: FrozenSet[Role]
    display_name: Optional[str] = None
    session_id: Optional[str] = None
    visitor: bool = False                      # anonymous public-demo visitor (app/auth/demo.py): own drafts only
    ip: Optional[str] = None                   # visitors only: the network address their usage limits are counted against

    def has_role(self, role: Role) -> bool:
        return role in self.roles


def current_session(request: Request):
    """The authenticated UserSession row (session mode only), cached on the request by ``get_current_principal``."""
    return getattr(request.state, "auth_session", None)


async def get_current_principal(request: Request) -> Principal:
    if settings.dev_auth_allowed:
        from app.core.dev_auth import resolve_dev_principal  # isolated, dev-only

        principal = resolve_dev_principal(request)
        if principal is None:
            raise AuthenticationError(
                "Authentication required.",
                {"hint": "Development auth expects the X-Dev-User-Id and X-Dev-Roles headers."},
            )
        return principal
    return await _session_principal(request)


async def _session_principal(request: Request) -> Principal:
    from app.auth import demo, service
    from app.auth.web import SAFE_METHODS, CSRF_HEADER, cookie_name, enforce_origin
    from app.database.session import AsyncSessionLocal

    if not settings.SESSION_SECRET or len(settings.SESSION_SECRET) < 32:
        raise AuthenticationError("Sign-in is not configured on this server (SESSION_SECRET).")      # fail closed, never an empty HMAC key
    raw = request.cookies.get(cookie_name())
    found = None
    if raw:
        async with AsyncSessionLocal() as db:                   # own short session: never shared with the request's work
            found = await service.resolve_session(db, raw)
    if found is None:
        if demo.active():                                       # public demo: no (valid) account session => anonymous visitor
            visitor = demo.visitor_from(request)
            if visitor is not None:
                return visitor
        raise AuthenticationError("Your session has ended. Please sign in again." if raw else "Authentication required.")
    user, sess = found
    if request.method not in SAFE_METHODS:
        enforce_origin(request)
        if not service.csrf_ok(sess.id, request.headers.get(CSRF_HEADER)):
            from app.core.exceptions import CsrfError
            raise CsrfError("The security token is missing or out of date. Reload the page and try again.")
    request.state.auth_session = sess
    return service.principal_for(user, sess.id)


def require_roles(*allowed: Role) -> Callable[..., Principal]:
    """Dependency factory: caller must hold at least one of ``allowed``."""

    async def _dependency(principal: Principal = Depends(get_current_principal)) -> Principal:
        if not any(principal.has_role(r) for r in allowed):
            raise AuthorizationError(
                "Insufficient role for this operation.",
                {"required_any_of": [r.value for r in allowed], "user": principal.user_id},
            )
        return principal

    return _dependency
