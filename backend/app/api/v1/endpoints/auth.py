"""Sign-in, invitation acceptance, password reset and session endpoints (cookie sessions, invite-only)."""
from datetime import timedelta

from fastapi import APIRouter, Depends, Request, Response, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import demo, ratelimit, service
from app.auth.web import client_ip, clear_session_cookie, cookie_name, enforce_origin, set_session_cookie
from app.core.auth import Principal, current_session, get_current_principal
from app.core.config import settings
from app.core.exceptions import AuthenticationError, NotFoundError
from app.database.session import get_async_db
from app.models.auth import TokenPurpose, User
from app.schemas.auth import (AcceptInviteRequest, FeedbackCreate, ChangePasswordRequest, LinkPreview, LoginRequest, MeResponse,
                              RedeemRequest, ResetPasswordRequest, TokenRequest)

router = APIRouter()


def _me(user, sess) -> MeResponse:
    return MeResponse(user_id=user.email, email=user.email, display_name=user.display_name, roles=list(user.roles or []),
                      csrf_token=service.csrf_token(sess.id), early_access=settings.EARLY_ACCESS_MODE,
                      evaluation_only=settings.EVALUATION_ONLY)


@router.post("/login", response_model=MeResponse)
async def login(body: LoginRequest, request: Request, response: Response, db: AsyncSession = Depends(get_async_db)):
    enforce_origin(request)
    user, sess, raw = await service.login(db, body.email, body.password, client_ip(request), request.headers.get("user-agent"))
    set_session_cookie(response, raw)
    response.headers["Cache-Control"] = "no-store"
    return _me(user, sess)


@router.get("/me", response_model=MeResponse)
async def me(request: Request, response: Response, db: AsyncSession = Depends(get_async_db)):
    """Who am I? In the public demo this is also where an anonymous visitor's browser session starts."""
    try:
        principal = await get_current_principal(request)
    except AuthenticationError:
        if not demo.active():
            raise
        principal = None
    response.headers["Cache-Control"] = "no-store"
    if principal is None or principal.visitor:
        principal = await demo.enter(db, request, response, principal)
        return MeResponse(user_id=principal.user_id, email="", display_name="Visitor", roles=sorted(r.value for r in principal.roles),
                          csrf_token=demo.csrf_token(principal.user_id), early_access=settings.EARLY_ACCESS_MODE,
                          evaluation_only=settings.EVALUATION_ONLY, visitor=True)
    sess = current_session(request)
    if sess is None:
        raise AuthenticationError("Authentication required.")
    user = (await db.execute(select(User).where(User.email == principal.user_id))).scalar_one()
    return _me(user, sess)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(request: Request, response: Response, db: AsyncSession = Depends(get_async_db),
                 principal: Principal = Depends(get_current_principal)):
    sess = current_session(request)
    if sess is not None:
        await service.logout(db, sess.id, principal.user_id, client_ip(request))
    clear_session_cookie(response)
    response.status_code = status.HTTP_204_NO_CONTENT
    return response


@router.post("/links/preview", response_model=LinkPreview)
async def preview_link(body: TokenRequest, request: Request, db: AsyncSession = Depends(get_async_db)):
    """Is this invitation / reset link still usable? Throttled per address; the token travels in the BODY (never a URL)."""
    enforce_origin(request)
    tok = await service.preview_any_link(db, body.token, client_ip(request))
    if body.purpose and tok.purpose != body.purpose:
        raise NotFoundError("This link is invalid, expired or already used.", {"code": "LINK_INVALID"})
    return LinkPreview(email=tok.email, display_name=tok.display_name, purpose=tok.purpose, expires_at=tok.expires_at)


@router.post("/access/redeem", response_model=MeResponse)
async def redeem_access(body: RedeemRequest, request: Request, response: Response, db: AsyncSession = Depends(get_async_db)):
    """Spend a private access link and enter the workspace. Single use. Only this explicit POST consumes the link: opening the page
    (what an e-mail scanner or link preview does) does not."""
    enforce_origin(request)
    user, sess, raw = await service.redeem_access(db, body.token, client_ip(request), request.headers.get("user-agent"))
    set_session_cookie(response, raw)
    response.headers["Cache-Control"] = "no-store"
    return _me(user, sess)


@router.post("/feedback", status_code=status.HTTP_201_CREATED)
async def feedback(body: FeedbackCreate, db: AsyncSession = Depends(get_async_db), principal: Principal = Depends(get_current_principal)):
    """A short note from a reviewer ("this is not correct", "this is missing"). Stored for the administrators; nothing else happens."""
    if principal.visitor and principal.ip is not None:       # a visitor can discard the cookie, so also bound notes per address
        await ratelimit.hit(db, "demo_fb_ip", principal.ip, settings.DEMO_IP_FEEDBACK_PER_DAY, timedelta(days=1))
    note = await service.add_feedback(db, principal, body.message, body.context, body.page)
    return {"id": str(note.id)}


@router.post("/invites/accept", response_model=MeResponse, status_code=status.HTTP_201_CREATED)
async def accept_invite(body: AcceptInviteRequest, request: Request, response: Response, db: AsyncSession = Depends(get_async_db)):
    """Create the account behind a one-time invitation and sign in. Roles come from the invitation, never from the request."""
    enforce_origin(request)
    ip = client_ip(request)
    user = await service.accept_invite(db, body.token, body.password, body.display_name, ip)
    user, sess, raw = await service.login(db, user.email, body.password, ip, request.headers.get("user-agent"))
    set_session_cookie(response, raw)
    response.headers["Cache-Control"] = "no-store"
    return _me(user, sess)


@router.post("/password/reset", status_code=status.HTTP_204_NO_CONTENT)
async def reset_password(body: ResetPasswordRequest, request: Request, db: AsyncSession = Depends(get_async_db)):
    """Set a new password with an administrator-issued link. All existing sessions of the user are revoked."""
    enforce_origin(request)
    await service.reset_password(db, body.token, body.password, client_ip(request))
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/password/change", status_code=status.HTTP_204_NO_CONTENT)
async def change_password(body: ChangePasswordRequest, request: Request, db: AsyncSession = Depends(get_async_db),
                          principal: Principal = Depends(get_current_principal)):
    sess = current_session(request)
    if sess is None:
        raise AuthenticationError("Authentication required.")
    user = (await db.execute(select(User).where(User.email == principal.user_id))).scalar_one()
    await service.change_password(db, user, body.current_password, body.new_password, sess.id, client_ip(request))
    return Response(status_code=status.HTTP_204_NO_CONTENT)
