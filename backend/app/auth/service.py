"""Accounts, invitations, password resets and sessions (invite-only: there is NO public registration path).

Security properties
* Tokens (invite, reset, session) are 256-bit random values; only their SHA-256 digest is stored.
* Roles are set by an ADMIN on the invitation; the invitee can never choose or change them.
* Invites and resets are single use, expire, and can be revoked; a reset revokes every session of the user.
* Sign-in is throttled per account and per address; failures answer with one generic message.
* The last active administrator can never be disabled or demoted.
"""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import passwords, ratelimit
from app.auth.web import ip_limit
from app.core.auth import Principal, Role
from app.core.config import settings
from app.core.exceptions import AuthenticationError, AuthorizationError, ConflictError, DomainValidationError, NotFoundError
from app.models.auth import AuthEvent, AuthToken, FeedbackNote, TokenPurpose, User, UserSession

_EMAIL = re.compile(r"^[a-z0-9._%+\-]{1,64}@[a-z0-9\-]+(\.[a-z0-9\-]+)+$")
LOGIN_FAILED = "The e-mail address or password is not correct."
# The workspace OWNER: manages access and can also write and review (a person cannot review their OWN draft: that safeguard is in the database).
OWNER_ROLES = sorted([Role.ADMIN.value, Role.CONTENT_EDITOR.value, Role.CONTENT_REVIEWER.value])
NO_PASSWORD = "!no-password"      # stored for passwordless accounts: never verifies (see passwords.verify_password)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def digest(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def new_token() -> str:
    return secrets.token_urlsafe(32)


def normalize_email(email: str) -> str:
    e = (email or "").strip().lower()
    if len(e) > 254 or not _EMAIL.match(e):
        raise DomainValidationError("Enter a valid e-mail address.", {"field": "email"})
    return e


def clean_roles(roles: Sequence[str]) -> List[str]:
    out: List[str] = []
    for r in roles:
        try:
            role = Role(str(r).strip().lower())
        except ValueError:
            raise DomainValidationError(f"Unknown role '{r}'.", {"field": "roles", "allowed": [x.value for x in Role]})
        if role.value not in out:
            out.append(role.value)
    return sorted(out)


def principal_for(user: User, session_id: Optional[uuid.UUID] = None) -> Principal:
    roles = frozenset(Role(r) for r in (user.roles or []) if r in {x.value for x in Role})
    return Principal(user_id=user.email, roles=roles, display_name=user.display_name, session_id=str(session_id) if session_id else None)


def csrf_token(session_id: uuid.UUID) -> str:
    """Derived (HMAC) rather than stored, so a page reload can fetch it again from /auth/me without a second secret in the DB."""
    key = (settings.SESSION_SECRET or "").encode()
    return hmac.new(key, f"csrf:{session_id}".encode(), hashlib.sha256).hexdigest()[:48]


def csrf_ok(session_id: uuid.UUID, presented: Optional[str]) -> bool:
    return bool(presented) and hmac.compare_digest(csrf_token(session_id), presented)


async def audit(db: AsyncSession, actor: Optional[str], action: str, target: Optional[str] = None,
                detail: Optional[Dict[str, Any]] = None, ip: Optional[str] = None) -> None:
    db.add(AuthEvent(id=uuid.uuid4(), actor=actor, action=action, target=target, detail=detail or {}, ip=ip))
    await db.flush()


# ------------------------------------------------------------------------------------------- invitations
async def create_invite(db: AsyncSession, actor: Principal, email: str, display_name: Optional[str], roles: Sequence[str],
                        ip: Optional[str] = None) -> Tuple[AuthToken, str]:
    email = normalize_email(email)
    role_list = clean_roles(roles)
    if not role_list:
        raise DomainValidationError("Give the new user at least one role.", {"field": "roles"})
    if (await db.execute(select(User.id).where(User.email == email))).first():
        raise ConflictError("An account with this e-mail address already exists.", {"email": email})
    raw = new_token()
    tok = AuthToken(id=uuid.uuid4(), purpose=TokenPurpose.INVITE.value, token_hash=digest(raw), email=email,
                    display_name=(display_name or "").strip()[:120] or None, roles=role_list, created_by=actor.user_id,
                    expires_at=_now() + timedelta(hours=settings.INVITE_TTL_HOURS))
    db.add(tok)
    try:
        await audit(db, actor.user_id, "INVITE_CREATED", email, {"roles": role_list}, ip)
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise ConflictError("An open invitation for this e-mail address already exists. Revoke it first to issue a new link.", {"email": email})
    return tok, raw


async def create_link_invite(db: AsyncSession, actor: Principal, email: str, display_name: Optional[str], roles: Sequence[str],
                             ip: Optional[str] = None) -> Tuple[AuthToken, str]:
    """A private, single-use access link for a NEW user: no password to create. Roles are fixed here by the administrator."""
    email = normalize_email(email)
    role_list = clean_roles(roles)
    if not role_list:
        raise DomainValidationError("Give the new user at least one role.", {"field": "roles"})
    if (await db.execute(select(User.id).where(User.email == email))).first():
        raise ConflictError("An account with this e-mail address already exists. Create a new access link for it instead.", {"email": email})
    raw = new_token()
    tok = AuthToken(id=uuid.uuid4(), purpose=TokenPurpose.LINK_INVITE.value, token_hash=digest(raw), email=email,
                    display_name=(display_name or "").strip()[:120] or None, roles=role_list, created_by=actor.user_id,
                    expires_at=_now() + timedelta(hours=settings.INVITE_TTL_HOURS))
    db.add(tok)
    try:
        await audit(db, actor.user_id, "ACCESS_INVITE_CREATED", email, {"roles": role_list}, ip)
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise ConflictError("An open invitation for this e-mail address already exists. Revoke it first to issue a new link.", {"email": email})
    return tok, raw


async def create_access_link(db: AsyncSession, actor: Principal, user_id: uuid.UUID, ip: Optional[str] = None) -> Tuple[AuthToken, str]:
    """A new private single-use link for an EXISTING user (their session ended). Older unused access links stop working."""
    user = (await db.execute(select(User).where(User.id == user_id))).scalar_one_or_none()
    if user is None:
        raise NotFoundError("User not found.")
    if not user.is_active:
        raise ConflictError("This account is disabled. Restore access first.")
    await db.execute(update(AuthToken).where(AuthToken.user_id == user.id, AuthToken.purpose == TokenPurpose.ACCESS.value,
                                             AuthToken.used_at.is_(None), AuthToken.revoked_at.is_(None))
                     .values(revoked_at=_now(), revoked_by=actor.user_id))
    raw = new_token()
    tok = AuthToken(id=uuid.uuid4(), purpose=TokenPurpose.ACCESS.value, token_hash=digest(raw), email=user.email, user_id=user.id,
                    created_by=actor.user_id, expires_at=_now() + timedelta(hours=settings.INVITE_TTL_HOURS))
    db.add(tok)
    await audit(db, actor.user_id, "ACCESS_LINK_CREATED", user.email, {}, ip)
    await db.commit()
    return tok, raw


async def preview_any_link(db: AsyncSession, raw: str, ip: str) -> AuthToken:
    """Is this link usable? NEVER consumes it, so mail scanners / link previews that open the page (even running scripts) cannot
    spend the token: only an explicit POST to redeem_access does."""
    await throttle_token_lookup(db, ip)
    stmt = select(AuthToken).where(AuthToken.token_hash == digest(raw or ""))
    tok = (await db.execute(stmt)).scalar_one_or_none()
    if tok is None or tok.used_at is not None or tok.revoked_at is not None or tok.expires_at <= _now():
        if ip_limit(1, ip) is not None:
            await ratelimit.record(db, "token_ip", ip)
        await db.commit()
        raise NotFoundError("This link is invalid, expired or already used. Ask your Evolutyz contact for a new one.", {"code": "LINK_INVALID"})
    return tok


async def redeem_access(db: AsyncSession, raw: str, ip: str, user_agent: Optional[str]) -> Tuple[User, UserSession, str]:
    """Spend a private link (LINK_INVITE creates the account, ACCESS reuses it) and start a session. Single use, enforced under a row lock."""
    await throttle_token_lookup(db, ip)
    tok = (await db.execute(select(AuthToken).where(AuthToken.token_hash == digest(raw or ""),
                                                    AuthToken.purpose.in_([TokenPurpose.LINK_INVITE.value, TokenPurpose.ACCESS.value])).with_for_update())).scalar_one_or_none()
    if tok is None or tok.used_at is not None or tok.revoked_at is not None or tok.expires_at <= _now():
        if ip_limit(1, ip) is not None:
            await ratelimit.record(db, "token_ip", ip)
        await db.commit()
        raise NotFoundError("This link is invalid, expired or already used. Ask your Evolutyz contact for a new one.", {"code": "LINK_INVALID"})
    if tok.purpose == TokenPurpose.LINK_INVITE.value:
        name = (tok.display_name or tok.email.split("@")[0]).strip()[:120]
        user = User(id=uuid.uuid4(), email=tok.email, display_name=name, password_hash=NO_PASSWORD, roles=list(tok.roles or []), is_active=True)
        db.add(user)
        try:
            await db.flush()
        except IntegrityError:
            await db.rollback()
            raise ConflictError("An account with this e-mail address already exists.")
        await audit(db, tok.email, "ACCESS_INVITE_ACCEPTED", tok.email, {"roles": user.roles, "invited_by": tok.created_by}, ip)
    else:
        user = (await db.execute(select(User).where(User.id == tok.user_id).with_for_update())).scalar_one()
        if not user.is_active:
            raise NotFoundError("This link is invalid, expired or already used. Ask your Evolutyz contact for a new one.", {"code": "LINK_INVALID"})
        await audit(db, user.email, "ACCESS_LINK_USED", user.email, {}, ip)
    tok.used_at = _now()
    raw_session = new_token()
    sess = UserSession(id=uuid.uuid4(), user_id=user.id, token_hash=digest(raw_session), created_ip=ip, user_agent=(user_agent or "")[:200] or None,
                       last_seen_at=_now(), expires_at=_now() + timedelta(hours=settings.SESSION_ABSOLUTE_HOURS))
    db.add(sess)
    user.last_login_at = _now()
    await db.commit()
    return user, sess, raw_session


async def add_feedback(db: AsyncSession, principal: Principal, message: str, context: Optional[str], page: Optional[str]) -> FeedbackNote:
    msg = (message or "").strip()
    if not 3 <= len(msg) <= 2000:
        raise DomainValidationError("Write between 3 and 2000 characters.", {"field": "message"})
    since = _now() - timedelta(days=1)
    n = int((await db.execute(select(func.count()).select_from(FeedbackNote).where(FeedbackNote.user_id == principal.user_id, FeedbackNote.created_at >= since))).scalar_one())
    if n >= 30:
        raise DomainValidationError("That is plenty of feedback for today. Thank you: the team will read it.", {"field": "message"})
    note = FeedbackNote(id=uuid.uuid4(), user_id=principal.user_id, context=(context or "")[:120] or None, page=(page or "")[:200] or None, message=msg)
    db.add(note)
    await db.commit()
    return note


async def list_feedback(db: AsyncSession, limit: int = 100) -> List[FeedbackNote]:
    return list((await db.execute(select(FeedbackNote).order_by(FeedbackNote.created_at.desc()).limit(limit))).scalars().all())


async def _open_token(db: AsyncSession, raw: str, purpose: TokenPurpose, *, lock: bool = False) -> AuthToken:
    stmt = select(AuthToken).where(AuthToken.token_hash == digest(raw or ""), AuthToken.purpose == purpose.value)
    tok = (await db.execute(stmt.with_for_update() if lock else stmt)).scalar_one_or_none()
    if tok is None or tok.used_at is not None or tok.revoked_at is not None or tok.expires_at <= _now():
        raise NotFoundError("This link is invalid, expired or already used. Ask an administrator for a new one.", {"code": "LINK_INVALID"})
    return tok


async def throttle_token_lookup(db: AsyncSession, ip: str) -> None:
    limit = ip_limit(settings.TOKEN_MAX_ATTEMPTS_PER_IP, ip)
    if limit is not None:
        await ratelimit.check(db, "token_ip", ip, limit, timedelta(minutes=settings.LOGIN_WINDOW_MINUTES))


async def preview_invite(db: AsyncSession, raw: str, ip: str, purpose: TokenPurpose = TokenPurpose.INVITE) -> AuthToken:
    await throttle_token_lookup(db, ip)
    try:
        return await _open_token(db, raw, purpose)
    except NotFoundError:
        if ip_limit(1, ip) is not None:
            await ratelimit.record(db, "token_ip", ip)
        await db.commit()
        raise


async def accept_invite(db: AsyncSession, raw: str, password: str, display_name: Optional[str], ip: str) -> User:
    await throttle_token_lookup(db, ip)
    try:
        tok = await _open_token(db, raw, TokenPurpose.INVITE, lock=True)
    except NotFoundError:
        if ip_limit(1, ip) is not None:
            await ratelimit.record(db, "token_ip", ip)
        await db.commit()
        raise
    passwords.validate_password(password, tok.email)
    name = (display_name or tok.display_name or tok.email.split("@")[0]).strip()[:120]
    email_, roles_, invited_by, tok_id = tok.email, list(tok.roles or []), tok.created_by, tok.id
    await db.rollback()                                       # release the token lock + connection: hashing is slow and memory-hard
    pw_hash = await passwords.hash_password(password)
    tok = (await db.execute(select(AuthToken).where(AuthToken.id == tok_id).with_for_update())).scalar_one()
    if tok.used_at is not None or tok.revoked_at is not None or tok.expires_at <= _now():
        raise NotFoundError("This link is invalid, expired or already used. Ask an administrator for a new one.", {"code": "LINK_INVALID"})
    user = User(id=uuid.uuid4(), email=tok.email, display_name=name, password_hash=pw_hash, roles=list(tok.roles or []),
                is_active=True, password_changed_at=_now())
    db.add(user)
    tok.used_at = _now()
    try:
        await db.flush()
    except IntegrityError:
        await db.rollback()
        raise ConflictError("An account with this e-mail address already exists.")
    await audit(db, tok.email, "INVITE_ACCEPTED", tok.email, {"roles": user.roles, "invited_by": tok.created_by}, ip)
    await db.commit()
    return user


async def revoke_token(db: AsyncSession, actor: Principal, token_id: uuid.UUID) -> AuthToken:
    tok = (await db.execute(select(AuthToken).where(AuthToken.id == token_id).with_for_update())).scalar_one_or_none()
    if tok is None:
        raise NotFoundError("Link not found.")
    if tok.used_at is not None or tok.revoked_at is not None:
        raise ConflictError("This link was already used or revoked.")
    tok.revoked_at, tok.revoked_by = _now(), actor.user_id
    await audit(db, actor.user_id, f"{tok.purpose}_REVOKED", tok.email)
    await db.commit()
    return tok


async def list_open_invites(db: AsyncSession) -> List[AuthToken]:
    return list((await db.execute(select(AuthToken).where(
        AuthToken.purpose.in_([TokenPurpose.INVITE.value, TokenPurpose.LINK_INVITE.value, TokenPurpose.ACCESS.value]), AuthToken.used_at.is_(None), AuthToken.revoked_at.is_(None),
        AuthToken.expires_at > _now()).order_by(AuthToken.created_at.desc()))).scalars().all())


# ---------------------------------------------------------------------------------------- password reset
async def create_reset(db: AsyncSession, actor: Principal, user_id: uuid.UUID, ip: Optional[str] = None) -> Tuple[AuthToken, str]:
    user = (await db.execute(select(User).where(User.id == user_id))).scalar_one_or_none()
    if user is None:
        raise NotFoundError("User not found.")
    await db.execute(update(AuthToken).where(AuthToken.user_id == user.id, AuthToken.purpose == TokenPurpose.RESET.value,
                                             AuthToken.used_at.is_(None), AuthToken.revoked_at.is_(None))
                     .values(revoked_at=_now(), revoked_by=actor.user_id))          # only the newest link works
    raw = new_token()
    tok = AuthToken(id=uuid.uuid4(), purpose=TokenPurpose.RESET.value, token_hash=digest(raw), email=user.email, user_id=user.id,
                    created_by=actor.user_id, expires_at=_now() + timedelta(hours=settings.RESET_TTL_HOURS))
    db.add(tok)
    await audit(db, actor.user_id, "RESET_LINK_CREATED", user.email, {}, ip)
    await db.commit()
    return tok, raw


async def reset_password(db: AsyncSession, raw: str, password: str, ip: str) -> User:
    await throttle_token_lookup(db, ip)
    try:
        tok = await _open_token(db, raw, TokenPurpose.RESET, lock=True)
    except NotFoundError:
        if ip_limit(1, ip) is not None:
            await ratelimit.record(db, "token_ip", ip)
        await db.commit()
        raise
    uid, uemail, tok_id = tok.user_id, None, tok.id
    uemail = (await db.execute(select(User.email).where(User.id == uid))).scalar_one()
    passwords.validate_password(password, uemail)
    await db.rollback()                                       # release locks + connection before the slow hash
    new_hash = await passwords.hash_password(password)
    tok = (await db.execute(select(AuthToken).where(AuthToken.id == tok_id).with_for_update())).scalar_one()
    if tok.used_at is not None or tok.revoked_at is not None or tok.expires_at <= _now():
        raise NotFoundError("This link is invalid, expired or already used. Ask an administrator for a new one.", {"code": "LINK_INVALID"})
    user = (await db.execute(select(User).where(User.id == uid).with_for_update())).scalar_one()
    user.password_hash = new_hash
    user.password_changed_at = _now()
    tok.used_at = _now()
    await revoke_user_sessions(db, user.id, "PASSWORD_RESET")
    await audit(db, user.email, "PASSWORD_RESET_DONE", user.email, {}, ip)
    await db.commit()
    return user


async def change_password(db: AsyncSession, user: User, current: str, new: str, keep_session: Optional[uuid.UUID], ip: str) -> None:
    await ratelimit.hit(db, "login_email", user.email, settings.LOGIN_MAX_FAILURES_PER_EMAIL, timedelta(minutes=settings.LOGIN_WINDOW_MINUTES))
    uid, uemail, stored = user.id, user.email, user.password_hash
    await db.commit()
    if not await passwords.verify_password(stored, current):
        raise AuthenticationError("The current password is not correct.")
    passwords.validate_password(new, uemail)
    new_hash = await passwords.hash_password(new)
    await ratelimit.clear(db, "login_email", uemail)
    user = (await db.execute(select(User).where(User.id == uid).with_for_update())).scalar_one()
    user.password_hash = new_hash
    user.password_changed_at = _now()
    await revoke_user_sessions(db, user.id, "PASSWORD_CHANGED", except_session=keep_session)
    await audit(db, user.email, "PASSWORD_CHANGED", user.email, {}, ip)
    await db.commit()


# ------------------------------------------------------------------------------------------------ sessions
async def login(db: AsyncSession, email: str, password: str, ip: str, user_agent: Optional[str]) -> Tuple[User, UserSession, str]:
    try:
        email = normalize_email(email)
    except DomainValidationError:
        raise AuthenticationError(LOGIN_FAILED)
    window = timedelta(minutes=settings.LOGIN_WINDOW_MINUTES)
    # Count the attempt BEFORE the slow check (atomically), so a parallel burst cannot all pass; commit releases the connection.
    await ratelimit.hit(db, "login_email", email, settings.LOGIN_MAX_FAILURES_PER_EMAIL, window)
    lim = ip_limit(settings.LOGIN_MAX_FAILURES_PER_IP, ip)
    if lim is not None:
        await ratelimit.hit(db, "login_ip", ip, lim, window)
    user = (await db.execute(select(User).where(User.email == email))).scalar_one_or_none()
    stored = user.password_hash if user else None
    active = bool(user and user.is_active)
    await db.commit()                                         # no connection is held while Argon2 runs
    ok = await passwords.verify_password(stored, password)
    if not ok or not active:
        await audit(db, None, "LOGIN_FAILED", email, {}, ip)
        await db.commit()
        raise AuthenticationError(LOGIN_FAILED)
    user = (await db.execute(select(User).where(User.email == email))).scalar_one()
    if passwords.needs_rehash(user.password_hash):
        user.password_hash = await passwords.hash_password(password)
    await ratelimit.clear(db, "login_email", email)
    await ratelimit.prune(db)                                  # keeps auth_rate_events small: old rows are removed on sign-in
    raw = new_token()
    sess = UserSession(id=uuid.uuid4(), user_id=user.id, token_hash=digest(raw), created_ip=ip, user_agent=(user_agent or "")[:200] or None,
                       last_seen_at=_now(), expires_at=_now() + timedelta(hours=settings.SESSION_ABSOLUTE_HOURS))
    db.add(sess)
    user.last_login_at = _now()
    await audit(db, email, "LOGIN_OK", email, {}, ip)
    await db.commit()
    return user, sess, raw


async def resolve_session(db: AsyncSession, raw: Optional[str]) -> Optional[Tuple[User, UserSession]]:
    """Valid, unexpired, unrevoked session of an ACTIVE user, else None. Idle time is refreshed at most every 5 minutes."""
    if not raw:
        return None
    sess = (await db.execute(select(UserSession).where(UserSession.token_hash == digest(raw)))).scalar_one_or_none()
    now = _now()
    if sess is None or sess.revoked_at is not None or sess.expires_at <= now:
        return None
    if sess.last_seen_at + timedelta(minutes=settings.SESSION_IDLE_MINUTES) <= now:
        return None
    user = (await db.execute(select(User).where(User.id == sess.user_id))).scalar_one_or_none()
    if user is None or not user.is_active:
        return None
    if now - sess.last_seen_at > timedelta(minutes=5):
        sess.last_seen_at = now
        await db.commit()
    return user, sess


async def revoke_user_sessions(db: AsyncSession, user_id: uuid.UUID, reason: str, except_session: Optional[uuid.UUID] = None) -> int:
    stmt = update(UserSession).where(UserSession.user_id == user_id, UserSession.revoked_at.is_(None)).values(revoked_at=_now(), revoked_reason=reason)
    if except_session is not None:
        stmt = stmt.where(UserSession.id != except_session)
    return int((await db.execute(stmt)).rowcount or 0)


async def logout(db: AsyncSession, session_id: uuid.UUID, email: str, ip: str) -> None:
    await db.execute(update(UserSession).where(UserSession.id == session_id, UserSession.revoked_at.is_(None))
                     .values(revoked_at=_now(), revoked_reason="LOGOUT"))
    await audit(db, email, "LOGOUT", email, {}, ip)
    await db.commit()


# ------------------------------------------------------------------------------------- user administration
async def _active_admin_count(db: AsyncSession) -> int:
    return int((await db.execute(select(func.count()).select_from(User).where(
        User.is_active.is_(True), User.roles.contains([Role.ADMIN.value])))).scalar_one())


async def update_user(db: AsyncSession, actor: Principal, user_id: uuid.UUID, *, roles: Optional[Sequence[str]] = None,
                      is_active: Optional[bool] = None, display_name: Optional[str] = None, ip: Optional[str] = None) -> User:
    # Lock every ACTIVE ADMIN row first (stable order) so two concurrent demotions cannot both pass the last-admin check.
    await db.execute(select(User.id).where(User.roles.contains([Role.ADMIN.value])).order_by(User.id).with_for_update())
    user = (await db.execute(select(User).where(User.id == user_id).with_for_update())).scalar_one_or_none()
    if user is None:
        raise NotFoundError("User not found.")
    was_admin_active = user.is_active and Role.ADMIN.value in (user.roles or [])
    if roles is not None and user.email == actor.user_id and sorted(clean_roles(roles)) != sorted(user.roles or []):
        raise ConflictError("You cannot change your own roles. Ask another administrator.", {"code": "SELF_ROLE_CHANGE"})
    new_roles = clean_roles(roles) if roles is not None else list(user.roles or [])
    new_active = user.is_active if is_active is None else bool(is_active)
    if was_admin_active and (Role.ADMIN.value not in new_roles or not new_active) and await _active_admin_count(db) <= 1:
        raise ConflictError("This is the last active administrator. Invite another administrator first.", {"code": "LAST_ADMIN"})
    changes: Dict[str, Any] = {}
    if roles is not None and new_roles != list(user.roles or []):
        changes["roles"] = {"from": list(user.roles or []), "to": new_roles}
        user.roles = new_roles
    if display_name is not None and display_name.strip() and display_name.strip() != user.display_name:
        user.display_name = display_name.strip()[:120]
        changes["display_name"] = True
    if is_active is not None and new_active != user.is_active:
        user.is_active = new_active
        user.disabled_at, user.disabled_by = (None, None) if new_active else (_now(), actor.user_id)
        changes["is_active"] = new_active
        if not new_active:
            await revoke_user_sessions(db, user.id, "USER_DISABLED")
    if "roles" in changes:
        await revoke_user_sessions(db, user.id, "ROLES_CHANGED")      # a role change takes effect at the next sign-in, never silently later
    if changes:
        await audit(db, actor.user_id, "USER_UPDATED", user.email, changes, ip)
    await db.commit()
    return user


async def list_users(db: AsyncSession) -> List[User]:
    return list((await db.execute(select(User).order_by(User.created_at))).scalars().all())


async def create_first_admin(db: AsyncSession, email: str, password: str, display_name: str, *, allow_additional: bool = False) -> User:
    """Bootstrap only (scripts/ and app.auth.bootstrap). Refuses when an active administrator already exists."""
    email = normalize_email(email)
    if not allow_additional and await _active_admin_count(db) > 0:
        raise ConflictError("An administrator already exists. Use the admin screen to invite more users.")
    passwords.validate_password(password, email)
    user = User(id=uuid.uuid4(), email=email, display_name=display_name.strip()[:120] or email, password_hash=await passwords.hash_password(password),
                roles=OWNER_ROLES, is_active=True, password_changed_at=_now())
    db.add(user)
    try:
        await audit(db, "bootstrap", "FIRST_ADMIN_CREATED", email)
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise ConflictError("An account with this e-mail address already exists.")
    return user
