"""Authentication / authorization dependencies.

``get_current_principal`` is the single seam where a production identity provider (OIDC/JWT)
will plug in. Until then, only the clearly isolated development implementation in
``app.core.dev_auth`` is available, and only in development/testing environments.
"""
from dataclasses import dataclass
from enum import Enum
from typing import Callable, FrozenSet

from fastapi import Depends, Request

from app.core.config import settings
from app.core.exceptions import AuthenticationError, AuthorizationError


class Role(str, Enum):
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

    def has_role(self, role: Role) -> bool:
        return role in self.roles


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
    raise AuthenticationError(
        "No production authentication provider is configured.",
        {"environment": settings.ENVIRONMENT, "dev_auth": "disabled"},
    )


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
