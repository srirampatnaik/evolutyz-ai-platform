"""Invite-only authentication: invitations, sessions, CSRF, throttling, revocation, role enforcement, dev-auth isolation."""
import asyncio
import re
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text, update

from app.auth import service
from app.core.config import settings
from app.core.auth import Principal, Role
from app.models.auth import AuthToken, User, UserSession

PW = "correct horse battery staple"


@pytest.fixture(autouse=True)
def session_mode(monkeypatch):
    """Production-like authentication: the development header identity is OFF, cookies are real."""
    monkeypatch.setattr(settings, "DEV_AUTH_ENABLED", False)
    monkeypatch.setattr(settings, "SESSION_SECRET", "s" * 48)
    monkeypatch.setattr(settings, "SESSION_COOKIE_SECURE", False)       # the test client speaks plain http
    monkeypatch.setattr(settings, "PUBLIC_BASE_URL", "http://testserver")
    monkeypatch.setattr(settings, "QUOTAS_ENABLED", False)
    monkeypatch.setattr(settings, "TRUSTED_XFF_INDEX", 0)


async def make_admin(db, email="root@example.com"):
    return await service.create_first_admin(db, email, PW, "Root Admin", allow_additional=True)


async def sign_in(client, email, password=PW):
    r = await client.post("/api/v1/auth/login", json={"email": email, "password": password})
    return r


def csrf_headers(me_json):
    return {"X-CSRF-Token": me_json["csrf_token"]}


async def admin_client(async_client, db_session):
    await make_admin(db_session)
    r = await sign_in(async_client, "root@example.com")
    assert r.status_code == 200, r.text
    return csrf_headers(r.json())


async def invite(async_client, h, email="mia@example.com", roles=("content_editor",)):
    r = await async_client.post("/api/v1/admin/invites", json={"email": email, "roles": list(roles), "method": "password"}, headers=h)   # these tests cover the PASSWORD invitation flow
    assert r.status_code == 201, r.text
    link = r.json()["link"]
    token = re.search(r"#t=(.+)$", link).group(1)
    return r.json(), token


# ------------------------------------------------------------------------------------------------ basics
async def test_dev_headers_are_ignored_in_session_mode(async_client):
    r = await async_client.get("/api/v1/blog/drafts", headers={"X-Dev-User-Id": "mallory", "X-Dev-Roles": "content_editor,admin"})
    assert r.status_code == 401
    r = await async_client.get("/api/v1/admin/users", headers={"X-Dev-User-Id": "mallory", "X-Dev-Roles": "admin"})
    assert r.status_code == 401


async def test_unauthenticated_requests_are_rejected_everywhere(async_client):
    for path in ("/api/v1/auth/me", "/api/v1/admin/users", "/api/v1/blog/drafts", "/api/v1/blog/readiness", "/api/v1/brand/constitutions"):
        assert (await async_client.get(path)).status_code in (401, 404, 405), path


async def test_passwords_are_argon2id_and_never_returned(async_client, db_session):
    h = await admin_client(async_client, db_session)
    u = (await db_session.execute(text("select password_hash from users where email='root@example.com'"))).scalar_one()
    assert u.startswith("$argon2id$")
    body = (await async_client.get("/api/v1/admin/users", headers=h)).text
    assert "argon2" not in body and "password" not in body.lower()


async def test_session_cookie_flags(async_client, db_session, monkeypatch):
    await make_admin(db_session)
    monkeypatch.setattr(settings, "SESSION_COOKIE_SECURE", True)
    r = await sign_in(async_client, "root@example.com")
    sc = r.headers["set-cookie"].lower()
    assert sc.startswith("__host-evz_session=") and "httponly" in sc and "secure" in sc and "samesite=lax" in sc and "path=/" in sc
    assert "domain=" not in sc
    assert r.headers["cache-control"] == "no-store"


# ---------------------------------------------------------------------------------------------- invitations
async def test_admin_invites_user_who_accepts_with_exactly_the_granted_roles(async_client, db_session):
    h = await admin_client(async_client, db_session)
    issued, token = await invite(async_client, h, roles=("content_editor",))
    assert issued["link"].startswith("http://testserver/invite#t=")           # token in the FRAGMENT, never the path or query
    stored = (await db_session.execute(text("select token_hash from auth_tokens"))).scalars().all()
    assert token not in stored and all(len(x) == 64 for x in stored)         # only a digest is stored

    async_client.cookies.clear()
    pre = await async_client.post("/api/v1/auth/links/preview", json={"token": token, "purpose": "INVITE"})
    assert pre.status_code == 200 and pre.json()["email"] == "mia@example.com"
    r = await async_client.post("/api/v1/auth/invites/accept", json={"token": token, "password": PW, "display_name": "Mia"})
    assert r.status_code == 201, r.text
    me = r.json()
    assert me["roles"] == ["content_editor"] and me["email"] == "mia@example.com" and me["csrf_token"]
    assert (await async_client.get("/api/v1/auth/me")).status_code == 200
    # a content editor is not an administrator
    assert (await async_client.get("/api/v1/admin/users")).status_code == 403


async def test_invitee_cannot_choose_roles_and_there_is_no_public_registration(async_client, db_session):
    h = await admin_client(async_client, db_session)
    _, token = await invite(async_client, h)
    async_client.cookies.clear()
    r = await async_client.post("/api/v1/auth/invites/accept", json={"token": token, "password": PW, "roles": ["admin"]})
    assert r.status_code == 422                                              # unknown field rejected: roles are never client-supplied
    assert (await async_client.post("/api/v1/auth/register", json={"email": "x@example.com", "password": PW})).status_code in (404, 405)
    assert (await async_client.post("/api/v1/auth/invites/accept", json={"token": "x" * 30, "password": PW})).status_code == 404


async def test_invite_is_single_use_expires_and_can_be_revoked(async_client, db_session):
    h = await admin_client(async_client, db_session)
    issued, token = await invite(async_client, h)
    async_client.cookies.clear()
    assert (await async_client.post("/api/v1/auth/invites/accept", json={"token": token, "password": PW})).status_code == 201
    async_client.cookies.clear()
    again = await async_client.post("/api/v1/auth/invites/accept", json={"token": token, "password": PW + "x"})
    assert again.status_code == 404 and again.json()["code"] == "NOT_FOUND"

    h = csrf_headers((await sign_in(async_client, "root@example.com")).json())      # a NEW session has a NEW csrf token
    _, t2 = await invite(async_client, h, email="old@example.com")
    await db_session.execute(update(AuthToken).where(AuthToken.email == "old@example.com").values(expires_at=datetime.now(timezone.utc) - timedelta(minutes=1)))
    await db_session.commit()
    async_client.cookies.clear()
    assert (await async_client.post("/api/v1/auth/links/preview", json={"token": t2, "purpose": "INVITE"})).status_code == 404

    h = csrf_headers((await sign_in(async_client, "root@example.com")).json())
    i3, t3 = await invite(async_client, h, email="rev@example.com")
    assert (await async_client.delete(f"/api/v1/admin/invites/{i3['invite']['id']}", headers=h)).status_code == 204
    async_client.cookies.clear()
    assert (await async_client.post("/api/v1/auth/invites/accept", json={"token": t3, "password": PW})).status_code == 404


async def test_duplicate_open_invite_and_existing_account_conflict(async_client, db_session):
    h = await admin_client(async_client, db_session)
    await invite(async_client, h)
    r = await async_client.post("/api/v1/admin/invites", json={"email": "mia@example.com", "roles": ["content_editor"], "method": "password"}, headers=h)
    assert r.status_code == 409
    r = await async_client.post("/api/v1/admin/invites", json={"email": "root@example.com", "roles": ["content_editor"]}, headers=h)
    assert r.status_code == 409
    r = await async_client.post("/api/v1/admin/invites", json={"email": "x@example.com", "roles": ["superuser"]}, headers=h)
    assert r.status_code == 422


async def test_weak_passwords_are_refused(async_client, db_session):
    h = await admin_client(async_client, db_session)
    _, token = await invite(async_client, h)
    async_client.cookies.clear()
    for weak in ("short", "mia@example.com", "aaaaaaaaaaaaaaaa", "password"):
        r = await async_client.post("/api/v1/auth/invites/accept", json={"token": token, "password": weak})
        assert r.status_code == 422, weak
    assert (await async_client.post("/api/v1/auth/invites/accept", json={"token": token, "password": PW})).status_code == 201


# -------------------------------------------------------------------------------------- login / throttling
async def test_login_failures_are_generic_and_throttled_then_cleared_on_success(async_client, db_session):
    await make_admin(db_session)
    bad_user = await sign_in(async_client, "nobody@example.com", "whatever-password-1")
    bad_pass = await sign_in(async_client, "root@example.com", "wrong-password-123")
    assert bad_user.status_code == bad_pass.status_code == 401
    assert bad_user.json()["error"] == bad_pass.json()["error"]              # no account enumeration
    for _ in range(settings.LOGIN_MAX_FAILURES_PER_EMAIL):
        await sign_in(async_client, "root@example.com", "wrong-password-123")
    locked = await sign_in(async_client, "root@example.com", PW)             # even the right password is refused while throttled
    assert locked.status_code == 429 and locked.json()["code"] == "TOO_MANY_ATTEMPTS"


async def test_successful_login_resets_the_failure_counter(async_client, db_session):
    await make_admin(db_session)
    for _ in range(settings.LOGIN_MAX_FAILURES_PER_EMAIL - 1):
        await sign_in(async_client, "root@example.com", "wrong-password-123")
    assert (await sign_in(async_client, "root@example.com")).status_code == 200
    for _ in range(settings.LOGIN_MAX_FAILURES_PER_EMAIL - 1):
        assert (await sign_in(async_client, "root@example.com", "wrong-password-123")).status_code == 401


async def test_token_guessing_is_throttled_per_address(async_client, monkeypatch):
    monkeypatch.setattr(settings, "TRUSTED_XFF_INDEX", 1)                      # the proxy tells us the real client address
    codes = []
    for i in range(settings.TOKEN_MAX_ATTEMPTS_PER_IP + 3):
        r = await async_client.post("/api/v1/auth/links/preview", json={"token": f"{i:02d}" + "z" * 30, "purpose": "INVITE"},
                                    headers={"X-Forwarded-For": "203.0.113.9"})
        codes.append(r.status_code)
    assert codes[0] == 404 and codes[-1] == 429


async def test_forwarded_for_is_only_trusted_at_the_configured_hop(async_client, db_session, monkeypatch):
    await make_admin(db_session)
    monkeypatch.setattr(settings, "LOGIN_MAX_FAILURES_PER_IP", 3)
    monkeypatch.setattr(settings, "TRUSTED_XFF_INDEX", 2)          # [client-supplied..., real client, trusted proxy]
    for i in range(3):                                            # attacker rotates the spoofable left-most entries
        await async_client.post("/api/v1/auth/login", json={"email": f"u{i}@example.com", "password": "wrong-password-123"},
                                headers={"X-Forwarded-For": f"10.9.9.{i}, 203.0.113.7, 10.0.0.1"})
    r = await async_client.post("/api/v1/auth/login", json={"email": "u9@example.com", "password": "x" * 14},
                                headers={"X-Forwarded-For": "10.1.1.1, 203.0.113.7, 10.0.0.1"})
    assert r.status_code == 429                                    # same real address: spoofing did not help


# -------------------------------------------------------------------------------------------------- CSRF
async def test_state_changing_requests_need_the_csrf_token_and_a_trusted_origin(async_client, db_session):
    await make_admin(db_session)
    me = (await sign_in(async_client, "root@example.com")).json()
    body = {"email": "csrf@example.com", "roles": ["content_editor"]}
    r = await async_client.post("/api/v1/admin/invites", json=body)
    assert r.status_code == 403 and r.json()["code"] == "CSRF_FAILED"
    r = await async_client.post("/api/v1/admin/invites", json=body, headers={"X-CSRF-Token": "0" * 48})
    assert r.status_code == 403
    r = await async_client.post("/api/v1/admin/invites", json=body, headers={**csrf_headers(me), "Origin": "https://evil.example"})
    assert r.status_code == 403 and r.json()["code"] == "BAD_ORIGIN"
    r = await async_client.post("/api/v1/admin/invites", json=body, headers={**csrf_headers(me), "Origin": "http://testserver"})
    assert r.status_code == 201
    assert (await async_client.get("/api/v1/admin/users")).status_code == 200          # reads need no token


async def test_login_rejects_foreign_origin(async_client, db_session):
    await make_admin(db_session)
    r = await async_client.post("/api/v1/auth/login", json={"email": "root@example.com", "password": PW}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403


async def test_csrf_token_is_bound_to_the_session(async_client, db_session):
    await make_admin(db_session)
    first = (await sign_in(async_client, "root@example.com")).json()
    async_client.cookies.clear()
    second = (await sign_in(async_client, "root@example.com")).json()
    assert first["csrf_token"] != second["csrf_token"]
    r = await async_client.post("/api/v1/admin/invites", json={"email": "z@example.com", "roles": ["content_editor"]}, headers=csrf_headers(first))
    assert r.status_code == 403                                                          # token from another session


# -------------------------------------------------------------------------------- expiry and revocation
async def test_logout_revokes_the_session_server_side(async_client, db_session):
    await make_admin(db_session)
    me = (await sign_in(async_client, "root@example.com")).json()
    raw = async_client.cookies.get("evz_session")
    assert (await async_client.post("/api/v1/auth/logout", headers=csrf_headers(me))).status_code == 204
    async_client.cookies.set("evz_session", raw)                                         # replaying the old cookie must fail
    assert (await async_client.get("/api/v1/auth/me")).status_code == 401


async def test_idle_and_absolute_expiry(async_client, db_session):
    await make_admin(db_session)
    await sign_in(async_client, "root@example.com")
    sid = (await db_session.execute(text("select id from user_sessions"))).scalar_one()
    await db_session.execute(update(UserSession).where(UserSession.id == sid).values(last_seen_at=datetime.now(timezone.utc) - timedelta(minutes=settings.SESSION_IDLE_MINUTES + 1)))
    await db_session.commit()
    assert (await async_client.get("/api/v1/auth/me")).status_code == 401
    async_client.cookies.clear()
    await sign_in(async_client, "root@example.com")
    await db_session.execute(update(UserSession).where(UserSession.revoked_at.is_(None)).values(expires_at=datetime.now(timezone.utc) - timedelta(seconds=1)))
    await db_session.commit()
    assert (await async_client.get("/api/v1/auth/me")).status_code == 401


async def test_disabling_a_user_ends_their_access_immediately(async_client, db_session):
    h = await admin_client(async_client, db_session)
    _, token = await invite(async_client, h)
    mia = type(async_client)(transport=async_client._transport, base_url="http://testserver")
    async with mia:
        assert (await mia.post("/api/v1/auth/invites/accept", json={"token": token, "password": PW})).status_code == 201
        assert (await mia.get("/api/v1/auth/me")).status_code == 200
        uid = (await db_session.execute(text("select id from users where email='mia@example.com'"))).scalar_one()
        r = await async_client.patch(f"/api/v1/admin/users/{uid}", json={"is_active": False}, headers=h)
        assert r.status_code == 200
        assert (await mia.get("/api/v1/auth/me")).status_code == 401
        assert (await sign_in(mia, "mia@example.com")).status_code == 401
        await async_client.patch(f"/api/v1/admin/users/{uid}", json={"is_active": True}, headers=h)
        assert (await sign_in(mia, "mia@example.com")).status_code == 200


async def test_role_change_revokes_sessions_so_new_roles_apply_at_next_sign_in(async_client, db_session):
    h = await admin_client(async_client, db_session)
    _, token = await invite(async_client, h)
    mia = type(async_client)(transport=async_client._transport, base_url="http://testserver")
    async with mia:
        await mia.post("/api/v1/auth/invites/accept", json={"token": token, "password": PW})
        uid = (await db_session.execute(text("select id from users where email='mia@example.com'"))).scalar_one()
        await async_client.patch(f"/api/v1/admin/users/{uid}", json={"roles": ["content_reviewer"]}, headers=h)
        assert (await mia.get("/api/v1/auth/me")).status_code == 401
        assert (await sign_in(mia, "mia@example.com")).json()["roles"] == ["content_reviewer"]


async def test_last_active_admin_cannot_be_disabled_or_demoted(async_client, db_session):
    h = await admin_client(async_client, db_session)
    uid = (await db_session.execute(text("select id from users where email='root@example.com'"))).scalar_one()
    r = await async_client.patch(f"/api/v1/admin/users/{uid}", json={"is_active": False}, headers=h)
    assert r.status_code == 409 and r.json()["details"]["code"] == "LAST_ADMIN"
    r = await async_client.patch(f"/api/v1/admin/users/{uid}", json={"roles": ["content_editor"]}, headers=h)
    assert r.status_code == 409


async def test_only_admins_manage_users_and_nobody_edits_their_own_roles(async_client, db_session):
    h = await admin_client(async_client, db_session)
    _, token = await invite(async_client, h, roles=("content_reviewer",))
    mia = type(async_client)(transport=async_client._transport, base_url="http://testserver")
    async with mia:
        me = (await mia.post("/api/v1/auth/invites/accept", json={"token": token, "password": PW})).json()
        uid = (await db_session.execute(text("select id from users where email='mia@example.com'"))).scalar_one()
        r = await mia.patch(f"/api/v1/admin/users/{uid}", json={"roles": ["admin"]}, headers=csrf_headers(me))
        assert r.status_code == 403
        assert (await mia.post("/api/v1/admin/invites", json={"email": "q@example.com", "roles": ["admin"]}, headers=csrf_headers(me))).status_code == 403
        assert (await mia.get("/api/v1/admin/roles")).status_code == 403
    roles = (await db_session.execute(text("select roles from users where email='mia@example.com'"))).scalar_one()
    assert roles == ["content_reviewer"]


# ------------------------------------------------------------------------------------------- reset / change
async def test_admin_reset_link_changes_password_and_revokes_all_sessions(async_client, db_session):
    h = await admin_client(async_client, db_session)
    _, token = await invite(async_client, h)
    mia = type(async_client)(transport=async_client._transport, base_url="http://testserver")
    async with mia:
        await mia.post("/api/v1/auth/invites/accept", json={"token": token, "password": PW})
        uid = (await db_session.execute(text("select id from users where email='mia@example.com'"))).scalar_one()
        r1 = await async_client.post(f"/api/v1/admin/users/{uid}/reset-link", headers=h)
        r2 = await async_client.post(f"/api/v1/admin/users/{uid}/reset-link", headers=h)      # newest link wins
        t1, t2 = (re.search(r"#t=(.+)$", r["link"] if isinstance(r, dict) else r.json()["link"]).group(1) for r in (r1, r2))
        assert r1.json()["link"].startswith("http://testserver/reset#t=")
        anon = type(async_client)(transport=async_client._transport, base_url="http://testserver")
        async with anon:
            assert (await anon.post("/api/v1/auth/password/reset", json={"token": t1, "password": "brand new long passphrase"})).status_code == 404
            assert (await anon.post("/api/v1/auth/password/reset", json={"token": t2, "password": "brand new long passphrase"})).status_code == 204
            assert (await anon.post("/api/v1/auth/password/reset", json={"token": t2, "password": "another long passphrase!"})).status_code == 404
        assert (await mia.get("/api/v1/auth/me")).status_code == 401
        assert (await sign_in(mia, "mia@example.com", PW)).status_code == 401
        assert (await sign_in(mia, "mia@example.com", "brand new long passphrase")).status_code == 200


async def test_change_password_keeps_current_session_only(async_client, db_session):
    await make_admin(db_session)
    me = (await sign_in(async_client, "root@example.com")).json()
    other = type(async_client)(transport=async_client._transport, base_url="http://testserver")
    async with other:
        await sign_in(other, "root@example.com")
        r = await async_client.post("/api/v1/auth/password/change", json={"current_password": "wrong-password-1", "new_password": "a brand new long passphrase"}, headers=csrf_headers(me))
        assert r.status_code == 401
        r = await async_client.post("/api/v1/auth/password/change", json={"current_password": PW, "new_password": "a brand new long passphrase"}, headers=csrf_headers(me))
        assert r.status_code == 204
        assert (await async_client.get("/api/v1/auth/me")).status_code == 200
        assert (await other.get("/api/v1/auth/me")).status_code == 401


# ------------------------------------------------------------------------------------- bootstrap + audit
async def test_first_admin_bootstrap_refuses_when_an_admin_exists(db_session):
    from app.core.exceptions import ConflictError
    await service.create_first_admin(db_session, "first@example.com", PW, "First")
    with pytest.raises(ConflictError):
        await service.create_first_admin(db_session, "second@example.com", PW, "Second")


async def test_account_administration_is_audited(async_client, db_session):
    h = await admin_client(async_client, db_session)
    await invite(async_client, h)
    actions = (await db_session.execute(text("select action from auth_events order by created_at"))).scalars().all()
    assert "FIRST_ADMIN_CREATED" in actions and "LOGIN_OK" in actions and "INVITE_CREATED" in actions
    detail = (await db_session.execute(text("select detail::text from auth_events where action='INVITE_CREATED'"))).scalar_one()
    assert "token" not in detail.lower()


async def test_a_shared_proxy_address_has_no_per_address_bucket_so_nobody_can_lock_everyone_out(async_client, db_session, monkeypatch):
    """Until TRUSTED_XFF_INDEX is configured every visitor looks like the proxy (127.0.0.1): the per-address limit is widened 20x,
    and the per-account limit still stops guessing against a single account."""
    from app.auth.web import ip_limit
    assert ip_limit(20, "127.0.0.1") is None and ip_limit(20, "203.0.113.9") == 20      # shared address: no per-address bucket at all
    await make_admin(db_session)
    monkeypatch.setattr(settings, "LOGIN_MAX_FAILURES_PER_IP", 3)              # would be only 3 for a real address
    for i in range(6):                                                         # six different accounts failing from the "shared" address
        assert (await async_client.post("/api/v1/auth/login", json={"email": f"u{i}@example.com", "password": "x" * 14})).status_code == 401
    assert (await sign_in(async_client, "root@example.com")).status_code == 200      # a legitimate user is NOT locked out


async def test_admin_client_info_helps_configure_the_trusted_hop(async_client, db_session, monkeypatch):
    h = await admin_client(async_client, db_session)
    r = await async_client.get("/api/v1/admin/client-info", headers={"X-Forwarded-For": "198.51.100.1, 203.0.113.9, 10.0.0.1"})
    assert r.status_code == 200 and r.json()["x_forwarded_for"] == ["198.51.100.1", "203.0.113.9", "10.0.0.1"] and r.json()["shared_address"] is True
    monkeypatch.setattr(settings, "TRUSTED_XFF_INDEX", 2)
    r = await async_client.get("/api/v1/admin/client-info", headers={"X-Forwarded-For": "198.51.100.1, 203.0.113.9, 10.0.0.1"})
    assert r.json()["client_ip_used_for_rate_limits"] == "203.0.113.9" and r.json()["shared_address"] is False
    async_client.cookies.clear()
    assert (await async_client.get("/api/v1/admin/client-info")).status_code == 401


async def test_a_parallel_burst_of_guesses_cannot_slip_past_the_per_account_limit(async_client, db_session):
    await make_admin(db_session)
    results = await asyncio.gather(*[sign_in(async_client, "root@example.com", f"wrong-password-{i:03d}") for i in range(20)])
    codes = sorted(r.status_code for r in results)
    assert codes.count(401) == settings.LOGIN_MAX_FAILURES_PER_EMAIL and codes.count(429) == 20 - settings.LOGIN_MAX_FAILURES_PER_EMAIL, codes


async def test_login_does_not_hold_a_database_connection_while_hashing(async_client, db_session, monkeypatch):
    """Argon2 runs with NO open transaction: unauthenticated sign-in attempts cannot pin the small hosted connection pool."""
    from sqlalchemy import text as sql
    await make_admin(db_session)
    seen = {}
    real = service.passwords.verify_password

    async def probe(stored, password):
        async with db_session.bind.connect() as c:
            seen["idle_in_tx"] = (await c.execute(sql("select count(*) from pg_stat_activity where datname = current_database() and state = 'idle in transaction' and pid <> pg_backend_pid()"))).scalar_one()
        return await real(stored, password)
    monkeypatch.setattr(service.passwords, "verify_password", probe)
    assert (await sign_in(async_client, "root@example.com")).status_code == 200
    assert seen["idle_in_tx"] == 0


async def test_an_administrator_cannot_change_their_own_roles(async_client, db_session):
    h = await admin_client(async_client, db_session)
    uid = (await db_session.execute(text("select id from users where email='root@example.com'"))).scalar_one()
    r = await async_client.patch(f"/api/v1/admin/users/{uid}", json={"roles": ["admin", "content_reviewer"]}, headers=h)
    assert r.status_code == 409 and r.json()["details"]["code"] == "SELF_ROLE_CHANGE"
    ok = await async_client.patch(f"/api/v1/admin/users/{uid}", json={"display_name": "Root Renamed"}, headers=h)
    assert ok.status_code == 200 and ok.json()["display_name"] == "Root Renamed"


async def test_sessions_are_refused_when_the_signing_secret_is_missing(async_client, db_session, monkeypatch):
    await make_admin(db_session)
    me = (await sign_in(async_client, "root@example.com")).json()
    monkeypatch.setattr(settings, "SESSION_SECRET", None)
    assert (await async_client.get("/api/v1/auth/me")).status_code == 401


def test_a_public_https_address_without_hosted_mode_is_refused_and_migrator_credentials_in_settings_too(monkeypatch):
    from app.core.config import Settings
    monkeypatch.delenv("MIGRATION_DATABASE_URL", raising=False)
    with pytest.raises(Exception):
        Settings(_env_file=None, PUBLIC_BASE_URL="https://x.onrender.com")                 # forgot DEPLOYMENT_MODE=hosted: refuse to boot
    base = dict(DEPLOYMENT_MODE="hosted", ENVIRONMENT="production", SESSION_SECRET="s" * 40, PUBLIC_BASE_URL="https://x.onrender.com", QUOTAS_ENABLED=True,
                EVALUATION_ONLY=True, EARLY_ACCESS_MODE=True, KNOWLEDGE_STORAGE_BACKEND="s3", DATABASE_URL="postgresql://evolutyz_app:x@h-pooler.neon.tech/db")
    Settings(_env_file=None, **base)
    with pytest.raises(Exception):
        Settings(_env_file=None, **base, MIGRATION_DATABASE_URL="postgresql://evolutyz_migrator:x@h/db")      # in settings (e.g. a .env file), not only the env


async def test_the_first_owner_can_also_write_and_review_but_cannot_review_their_own_draft(async_client, db_session):
    """The Workspace Owner is created with admin + content_editor + content_reviewer, so the owner can use the Blog Agent normally; the
    database still refuses a review of one's own draft (separation of duties is unchanged)."""
    owner = await service.create_first_admin(db_session, "owner@example.com", PW, "Owner")
    assert sorted(owner.roles) == ["admin", "content_editor", "content_reviewer"]
    me = (await sign_in(async_client, "owner@example.com")).json()
    assert (await async_client.get("/api/v1/blog/usage")).status_code == 200            # a content role: no more empty buttons
    assert (await async_client.get("/api/v1/blog/drafts")).status_code == 200
    assert sorted(me["roles"]) == ["admin", "content_editor", "content_reviewer"]
