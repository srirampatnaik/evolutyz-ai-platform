"""DEVELOPMENT-ONLY authentication.

Identifies the caller from plain request headers. This is NOT secure and exists only so the
brand approval workflow can be exercised before a real identity provider is integrated.

It is honoured only when ``settings.dev_auth_allowed`` is true: DEV_AUTH_ENABLED=true must be set
explicitly AND ENVIRONMENT must be ``development`` or ``testing`` (the default is production). In any other environment ``app.core.auth`` refuses requests until a production
identity provider replaces this module.

Headers:
    X-Dev-User-Id: stable user identifier, e.g. "alice"
    X-Dev-Roles:   comma-separated roles, e.g. "brand_editor" or "brand_editor,brand_reviewer"
"""
from typing import Optional

from fastapi import Request

from app.core.auth import Principal, Role

DEV_USER_HEADER = "X-Dev-User-Id"
DEV_ROLES_HEADER = "X-Dev-Roles"


def resolve_dev_principal(request: Request) -> Optional[Principal]:
    user_id = (request.headers.get(DEV_USER_HEADER) or "").strip()
    if not user_id:
        return None
    roles = set()
    for raw in (request.headers.get(DEV_ROLES_HEADER) or "").split(","):
        raw = raw.strip().lower()
        if raw:
            try:
                roles.add(Role(raw))
            except ValueError:
                continue  # unknown roles grant nothing
    return Principal(user_id=user_id, roles=frozenset(roles))
