"""Minimal administration: invitations, users, reset links, and Early Access evaluation authorizations. ADMIN role only."""
import uuid
from typing import List

from fastapi import APIRouter, Depends, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import service
from app.auth.web import client_ip, is_shared_address, public_link
from app.core.auth import Principal, Role, require_roles
from app.core.config import settings
from app.database.session import get_async_db
from app.schemas.auth import FeedbackRead, InviteCreate, InviteRead, LinkIssued, UserPatch, UserRead

router = APIRouter()
Admin = Depends(require_roles(Role.ADMIN))


@router.get("/roles")
async def roles(_: Principal = Admin):
    return {"roles": [{"role": r.value, "description": DESCRIPTIONS.get(r.value, "")} for r in Role]}


DESCRIPTIONS = {
    "admin": "Invite and manage users. Does NOT include review powers: grant those roles separately.",
    "content_editor": "Request blog drafts, edit them, add images.",
    "content_reviewer": "Review drafts written by someone else.",
    "knowledge_editor": "Create knowledge sources and upload documents.",
    "knowledge_reviewer": "Approve knowledge sources and documents.",
    "brand_editor": "Edit Brand Constitution drafts.",
    "brand_reviewer": "Approve Brand Constitutions.",
}


@router.get("/users", response_model=List[UserRead])
async def users(db: AsyncSession = Depends(get_async_db), _: Principal = Admin):
    return await service.list_users(db)


@router.patch("/users/{user_id}", response_model=UserRead)
async def patch_user(user_id: uuid.UUID, body: UserPatch, request: Request, db: AsyncSession = Depends(get_async_db), admin: Principal = Admin):
    return await service.update_user(db, admin, user_id, roles=body.roles, is_active=body.is_active, display_name=body.display_name,
                                     ip=client_ip(request))


@router.post("/users/{user_id}/revoke-sessions", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_sessions(user_id: uuid.UUID, request: Request, db: AsyncSession = Depends(get_async_db), admin: Principal = Admin):
    await service.revoke_user_sessions(db, user_id, "ADMIN_REVOKED")
    await service.audit(db, admin.user_id, "SESSIONS_REVOKED", str(user_id), {}, client_ip(request))
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/users/{user_id}/reset-link", response_model=LinkIssued, status_code=status.HTTP_201_CREATED)
async def reset_link(user_id: uuid.UUID, request: Request, db: AsyncSession = Depends(get_async_db), admin: Principal = Admin):
    tok, raw = await service.create_reset(db, admin, user_id, client_ip(request))
    return LinkIssued(invite=InviteRead.model_validate(tok), link=public_link(f"/reset#t={raw}"), expires_at=tok.expires_at)


@router.get("/invites", response_model=List[InviteRead])
async def invites(db: AsyncSession = Depends(get_async_db), _: Principal = Admin):
    return await service.list_open_invites(db)


@router.post("/invites", response_model=LinkIssued, status_code=status.HTTP_201_CREATED)
async def create_invite(body: InviteCreate, request: Request, db: AsyncSession = Depends(get_async_db), admin: Principal = Admin):
    if body.method == "password":
        tok, raw = await service.create_invite(db, admin, body.email, body.display_name, body.roles, client_ip(request))
        return LinkIssued(invite=InviteRead.model_validate(tok), link=public_link(f"/invite#t={raw}"), expires_at=tok.expires_at)
    tok, raw = await service.create_link_invite(db, admin, body.email, body.display_name, body.roles, client_ip(request))
    return LinkIssued(invite=InviteRead.model_validate(tok), link=public_link(f"/access#t={raw}"), expires_at=tok.expires_at)


@router.post("/users/{user_id}/access-link", response_model=LinkIssued, status_code=status.HTTP_201_CREATED)
async def access_link(user_id: uuid.UUID, request: Request, db: AsyncSession = Depends(get_async_db), admin: Principal = Admin):
    """A new private single-use link for an existing person whose session ended."""
    tok, raw = await service.create_access_link(db, admin, user_id, client_ip(request))
    return LinkIssued(invite=InviteRead.model_validate(tok), link=public_link(f"/access#t={raw}"), expires_at=tok.expires_at)


@router.get("/feedback", response_model=List[FeedbackRead])
async def feedback_list(db: AsyncSession = Depends(get_async_db), _: Principal = Admin):
    return await service.list_feedback(db)


@router.delete("/invites/{token_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_invite(token_id: uuid.UUID, db: AsyncSession = Depends(get_async_db), admin: Principal = Admin):
    await service.revoke_token(db, admin, token_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/client-info")
async def client_info(request: Request, _: Principal = Admin):
    """Diagnostic for configuring TRUSTED_XFF_INDEX after the first deploy: what the application sees for YOUR request.
    Nothing secret is returned (no cookies, no authorization headers)."""
    xff = [p.strip() for p in (request.headers.get("x-forwarded-for") or "").split(",") if p.strip()]
    return {"peer": request.client.host if request.client else None, "x_forwarded_for": xff, "trusted_xff_index": settings.TRUSTED_XFF_INDEX,
            "client_ip_used_for_rate_limits": client_ip(request), "shared_address": is_shared_address(client_ip(request)),
            "hint": "Set TRUSTED_XFF_INDEX to the position FROM THE RIGHT of your own public address in x_forwarded_for."}
