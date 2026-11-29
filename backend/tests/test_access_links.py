"""Passwordless private access links: single use, expiring, revocable, scanner-safe, roles fixed by the administrator."""
import re
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text, update

from app.core.config import settings
from app.models.auth import AuthToken
from tests.test_auth_sessions import PW, admin_client, csrf_headers, make_admin, session_mode, sign_in  # noqa: F401


async def link_invite(client, h, email="lia@example.com", roles=("content_editor",), method="link"):
    r = await client.post("/api/v1/admin/invites", json={"email": email, "roles": list(roles), "method": method}, headers=h)
    assert r.status_code == 201, r.text
    return r.json(), re.search(r"#t=(.+)$", r.json()["link"]).group(1)


def fresh(client):
    return type(client)(transport=client._transport, base_url="http://testserver")


async def test_a_private_link_creates_a_passwordless_account_with_exactly_the_granted_roles(async_client, db_session):
    h = await admin_client(async_client, db_session)
    issued, token = await link_invite(async_client, h, roles=("content_editor",))
    assert issued["link"].startswith("http://testserver/access#t=")                       # fragment: never sent to a server or log
    stored = (await db_session.execute(text("select token_hash, purpose from auth_tokens where email='lia@example.com'"))).one()
    assert token not in stored[0] and stored[1] == "LINK_INVITE"
    lia = fresh(async_client)
    async with lia:
        pre = await lia.post("/api/v1/auth/links/preview", json={"token": token})
        assert pre.status_code == 200 and pre.json()["purpose"] == "LINK_INVITE" and pre.json()["email"] == "lia@example.com"
        r = await lia.post("/api/v1/auth/access/redeem", json={"token": token})
        assert r.status_code == 200, r.text
        assert r.json()["roles"] == ["content_editor"] and (await lia.get("/api/v1/auth/me")).status_code == 200
        assert (await lia.get("/api/v1/admin/users")).status_code == 403                  # an editor is not an administrator
        pw = (await db_session.execute(text("select password_hash from users where email='lia@example.com'"))).scalar_one()
        assert pw.startswith("!")                                                         # no password exists
        assert (await sign_in(lia, "lia@example.com", "anything-at-all-123")).status_code == 401     # cannot be guessed into


async def test_opening_or_previewing_the_link_never_consumes_it_so_scanners_are_harmless(async_client, db_session):
    h = await admin_client(async_client, db_session)
    _, token = await link_invite(async_client, h)
    scanner = fresh(async_client)
    async with scanner:
        for _ in range(5):                                                                # a scanner / link preview may hit it any number of times
            assert (await scanner.post("/api/v1/auth/links/preview", json={"token": token})).status_code == 200
        assert (await scanner.get("/access")).status_code in (200, 404)                    # GET of the page has no token to spend
    person = fresh(async_client)
    async with person:
        assert (await person.post("/api/v1/auth/access/redeem", json={"token": token})).status_code == 200      # the real person still can


async def test_a_link_is_single_use_expires_and_can_be_revoked(async_client, db_session):
    h = await admin_client(async_client, db_session)
    issued, token = await link_invite(async_client, h)
    a = fresh(async_client)
    async with a:
        assert (await a.post("/api/v1/auth/access/redeem", json={"token": token})).status_code == 200
    b = fresh(async_client)
    async with b:
        again = await b.post("/api/v1/auth/access/redeem", json={"token": token})
        assert again.status_code == 404 and again.json()["details"]["code"] == "LINK_INVALID"
    issued2, t2 = await link_invite(async_client, h, email="old@example.com")
    await db_session.execute(update(AuthToken).where(AuthToken.email == "old@example.com").values(expires_at=datetime.now(timezone.utc) - timedelta(minutes=1)))
    await db_session.commit()
    c = fresh(async_client)
    async with c:
        assert (await c.post("/api/v1/auth/access/redeem", json={"token": t2})).status_code == 404
    issued3, t3 = await link_invite(async_client, h, email="rev@example.com")
    assert (await async_client.delete(f"/api/v1/admin/invites/{issued3['invite']['id']}", headers=h)).status_code == 204
    d = fresh(async_client)
    async with d:
        assert (await d.post("/api/v1/auth/access/redeem", json={"token": t3})).status_code == 404


async def test_the_admin_creates_a_new_private_link_for_an_existing_person_and_older_links_stop_working(async_client, db_session):
    h = await admin_client(async_client, db_session)
    _, token = await link_invite(async_client, h)
    person = fresh(async_client)
    async with person:
        assert (await person.post("/api/v1/auth/access/redeem", json={"token": token})).status_code == 200
    uid = (await db_session.execute(text("select id from users where email='lia@example.com'"))).scalar_one()
    r1 = await async_client.post(f"/api/v1/admin/users/{uid}/access-link", headers=h)
    r2 = await async_client.post(f"/api/v1/admin/users/{uid}/access-link", headers=h)
    t1, t2 = (re.search(r"#t=(.+)$", r.json()["link"]).group(1) for r in (r1, r2))
    assert r1.status_code == 201 and r1.json()["link"].startswith("http://testserver/access#t=")
    back = fresh(async_client)
    async with back:
        assert (await back.post("/api/v1/auth/access/redeem", json={"token": t1})).status_code == 404       # superseded
        ok = await back.post("/api/v1/auth/access/redeem", json={"token": t2})
        assert ok.status_code == 200 and ok.json()["email"] == "lia@example.com" and ok.json()["roles"] == ["content_editor"]
    # a disabled account cannot be given a link, and an outstanding link stops working when it is disabled
    r3 = await async_client.post(f"/api/v1/admin/users/{uid}/access-link", headers=h)
    t3 = re.search(r"#t=(.+)$", r3.json()["link"]).group(1)
    assert (await async_client.patch(f"/api/v1/admin/users/{uid}", json={"is_active": False}, headers=h)).status_code == 200
    assert (await async_client.post(f"/api/v1/admin/users/{uid}/access-link", headers=h)).status_code == 409
    late = fresh(async_client)
    async with late:
        assert (await late.post("/api/v1/auth/access/redeem", json={"token": t3})).status_code == 404


async def test_the_password_method_still_exists_for_people_who_want_one(async_client, db_session):
    h = await admin_client(async_client, db_session)
    issued, token = await link_invite(async_client, h, email="pw@example.com", method="password")
    assert "/invite#t=" in issued["link"]
    p = fresh(async_client)
    async with p:
        assert (await p.post("/api/v1/auth/access/redeem", json={"token": token})).status_code == 404       # a password invite is not an access link
        assert (await p.post("/api/v1/auth/invites/accept", json={"token": token, "password": PW})).status_code == 201


async def test_roles_cannot_be_chosen_by_the_person_and_duplicates_conflict(async_client, db_session):
    h = await admin_client(async_client, db_session)
    _, token = await link_invite(async_client, h)
    p = fresh(async_client)
    async with p:
        assert (await p.post("/api/v1/auth/access/redeem", json={"token": token, "roles": ["admin"]})).status_code == 422
    dup = await async_client.post("/api/v1/admin/invites", json={"email": "lia@example.com", "roles": ["content_editor"]}, headers=h)
    assert dup.status_code == 409


async def test_feedback_notes_are_stored_for_administrators_only(async_client, db_session):
    h = await admin_client(async_client, db_session)
    _, token = await link_invite(async_client, h)
    lia = fresh(async_client)
    async with lia:
        me = (await lia.post("/api/v1/auth/access/redeem", json={"token": token})).json()
        r = await lia.post("/api/v1/auth/feedback", json={"message": "The tagline looks wrong.", "context": "Company identity", "page": "/brain"}, headers=csrf_headers(me))
        assert r.status_code == 201
        assert (await lia.post("/api/v1/auth/feedback", json={"message": "x"}, headers=csrf_headers(me))).status_code == 422
        assert (await lia.get("/api/v1/admin/feedback")).status_code == 403
    notes = (await async_client.get("/api/v1/admin/feedback", headers=h)).json()
    assert len(notes) == 1 and notes[0]["user_id"] == "lia@example.com" and notes[0]["context"] == "Company identity"
    assert (await async_client.post("/api/v1/auth/feedback", json={"message": "no session"})).status_code in (401, 403)


async def test_a_wrong_or_guessed_link_is_throttled_per_real_address(async_client, monkeypatch):
    monkeypatch.setattr(settings, "TRUSTED_XFF_INDEX", 1)
    codes = []
    for i in range(settings.TOKEN_MAX_ATTEMPTS_PER_IP + 3):
        r = await async_client.post("/api/v1/auth/access/redeem", json={"token": f"{i:02d}" + "q" * 30}, headers={"X-Forwarded-For": "203.0.113.50"})
        codes.append(r.status_code)
    assert codes[0] == 404 and codes[-1] == 429
