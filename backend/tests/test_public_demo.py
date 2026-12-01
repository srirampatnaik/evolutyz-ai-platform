"""Temporary public demo mode: anonymous visitors work without signing in, see only their own content, cannot reach anything
administrative, and cannot escape the usage limits by discarding cookies. Fake writing / image models only."""
import uuid

import pytest
from fastapi.routing import APIRoute
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from app.auth import demo
from app.blog.jobs.runner import get_job_runner
from app.core.config import Settings, settings
from app.llm.client import get_llm_client
from app.llm.images import get_image_client
from app.main import app
from tests.test_auth_sessions import PW, make_admin, sign_in
from tests.test_blog_agent import BLOG, REQUEST, FakeLLM, approved_constitution, default_article, good_doc, use_llm  # noqa: F401
from tests.test_blog_workflow import FakeImages, use_images  # noqa: F401

IP_A, IP_B = "203.0.113.10", "203.0.113.20"
JOB = {**REQUEST, "visual_mode": "TEXT_ONLY"}


@pytest.fixture(autouse=True)
def demo_mode(monkeypatch):
    for key, value in {"DEV_AUTH_ENABLED": False, "PUBLIC_DEMO_MODE": True, "SESSION_SECRET": "s" * 48, "SESSION_COOKIE_SECURE": False,
                       "PUBLIC_BASE_URL": "http://testserver", "QUOTAS_ENABLED": False, "TRUSTED_XFF_INDEX": 1}.items():
        monkeypatch.setattr(settings, key, value)
    demo._writes.clear()


class Visitor:
    """One browser: its own cookie jar and network address."""

    def __init__(self, ip: str = IP_A):
        self.client = AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver", headers={"X-Forwarded-For": ip})
        self.me = None

    async def enter(self):
        r = await self.client.get("/api/v1/auth/me")
        assert r.status_code == 200, r.text
        self.me = r.json()
        self.client.headers["X-CSRF-Token"] = self.me["csrf_token"]
        return self


@pytest.fixture
async def visitors():
    made = []

    async def new(ip: str = IP_A) -> Visitor:
        v = await Visitor(ip).enter()
        made.append(v)
        return v

    yield new
    for v in made:
        await v.client.aclose()


async def seed_knowledge(monkeypatch):
    """An approved constitution + document in the corporate scope, written through the development identity, then back to demo mode."""
    monkeypatch.setattr(settings, "DEV_AUTH_ENABLED", True)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as c:
        await approved_constitution(c)
    good_doc()
    monkeypatch.setattr(settings, "DEV_AUTH_ENABLED", False)


async def write_article(v: Visitor, topic: str = None) -> str:
    r = await v.client.post(f"{BLOG}/jobs", json={**JOB, "topic": topic or f"Testing topic {uuid.uuid4().hex[:6]}"})
    assert r.status_code == 202, r.text
    await get_job_runner().wait_idle()
    job = (await v.client.get(f"{BLOG}/jobs/{r.json()['id']}")).json()
    assert job["draft_id"], job
    added = await v.client.post(f"{BLOG}/drafts/{job['draft_id']}/images", json={"role": "hero", "prompt": "A plain header", "alt_text": "Header"})
    assert added.status_code == 201, added.text                      # visitors can add visuals to their own article
    return job["draft_id"]


# ------------------------------------------------------------------------------------------------ entering
async def test_anyone_enters_without_signing_in_as_a_content_editor_only(visitors, db_session):
    v = await visitors()
    assert v.me["visitor"] is True and v.me["roles"] == ["content_editor"] and v.me["user_id"].startswith("anon:") and v.me["email"] == ""
    again = (await v.client.get("/api/v1/auth/me")).json()
    assert again["user_id"] == v.me["user_id"]                                     # the browser keeps its identity
    other = await visitors()
    assert other.me["user_id"] != v.me["user_id"]
    assert (await db_session.execute(text("select count(*) from users"))).scalar_one() == 0      # nothing stored about visitors


async def test_cookie_is_http_only_secure_and_cannot_be_forged(monkeypatch):
    monkeypatch.setattr(settings, "SESSION_COOKIE_SECURE", True)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://testserver") as c:
        r = await c.get("/api/v1/auth/me")
        sc = r.headers["set-cookie"].lower()
        assert sc.startswith("__host-evz_visitor=") and "httponly" in sc and "secure" in sc and "samesite=lax" in sc and "domain=" not in sc
        assert r.headers["cache-control"] == "no-store"
    vid, exp, sig = r.cookies["__Host-evz_visitor"].split(".")
    for forged in (f"{'0' * 24}.{exp}.{sig}", f"{vid}.{int(exp) + 1}.{sig}", f"{vid}.1.{demo._mac(f'visitor-cookie:{vid}.1')}", "junk"):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="https://testserver") as c:
            got = await c.get(f"{BLOG}/drafts", headers={"Cookie": f"__Host-evz_visitor={forged}"})
            assert got.status_code == 401, forged


async def test_without_a_visitor_cookie_nothing_but_me_is_available():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as c:
        for path in (f"{BLOG}/drafts", f"{BLOG}/readiness", "/api/v1/admin/users", "/api/v1/evaluation/overview"):
            assert (await c.get(path)).status_code == 401, path
        assert (await c.post(f"{BLOG}/jobs", json=JOB)).status_code == 401


async def test_visitor_writes_need_the_csrf_token_and_our_origin(visitors):
    v = await visitors()
    body = {"message": "This looks useful."}
    bad = await v.client.post("/api/v1/auth/feedback", json=body, headers={"X-CSRF-Token": "wrong"})
    assert bad.status_code == 403 and bad.json()["code"] == "CSRF_FAILED"
    evil = await v.client.post("/api/v1/auth/feedback", json=body, headers={"Origin": "https://evil.example"})
    assert evil.status_code == 403 and evil.json()["code"] == "BAD_ORIGIN"
    assert (await v.client.post("/api/v1/auth/feedback", json=body)).status_code == 201


# ------------------------------------------------------------------------------------------------ protection
async def test_every_route_outside_the_demo_surface_refuses_a_visitor(visitors, use_llm):  # noqa: F811
    """Walks the application's real route table, so a route added later is covered (and has to be allowed on purpose)."""
    allowed = {"/health", "/", "/api/v1/auth/me", "/api/v1/auth/login", "/api/v1/auth/logout", "/api/v1/auth/feedback",
               "/api/v1/auth/links/preview", "/api/v1/auth/access/redeem", "/api/v1/auth/invites/accept", "/api/v1/auth/password/reset",
               "/api/v1/auth/password/change",                           # checked separately below (needs an account session)
               "/api/v1/evaluation/overview", "/api/v1/health"}      # /api/v1/health gets an admin guard in hosted mode
    use_llm(FakeLLM())
    v = await visitors()
    checked = 0
    for route in [r for r in app.routes if isinstance(r, APIRoute)]:
        if route.path in allowed or (route.path.startswith(BLOG) and not route.path.endswith("/review")):
            continue
        path = route.path
        for name in route.param_convertors:
            path = path.replace("{%s}" % name, "corporate" if name == "scope" else str(uuid.uuid4()))
        for method in route.methods:
            r = await v.client.request(method, path, json={})
            assert r.status_code in (401, 403), f"{method} {route.path} -> {r.status_code} {r.text}"
            checked += 1
    assert checked > 40
    assert (await v.client.post("/api/v1/auth/password/change", json={"current_password": "x", "new_password": PW})).status_code == 401
    assert (await v.client.post(f"{BLOG}/drafts", json=REQUEST)).status_code == 403          # direct (unqueued) generation


# ------------------------------------------------------------------------------------------------ isolation
async def test_visitors_only_see_and_change_their_own_content(visitors, monkeypatch, use_llm, use_images):  # noqa: F811
    await seed_knowledge(monkeypatch)
    llm = use_llm(FakeLLM())
    images = use_images(FakeImages())
    alice, bob = await visitors(IP_A), await visitors(IP_B)
    did = await write_article(alice)
    url = f"{BLOG}/drafts/{did}"
    job_id = (await alice.client.get(f"{BLOG}/jobs")).json()[0]["id"]

    # the owner of the draft: edit, rewrite, visuals, export
    assert (await alice.client.put(url, json={"title": "My own title"})).status_code == 200
    assert (await alice.client.post(f"{url}/images/0/generate", json={"prompt": "A plain blue chart"})).status_code == 200
    assert (await alice.client.get(f"{url}/images/0")).status_code == 200
    llm = use_llm(FakeLLM(outputs=[default_article(title="Shorter and sharper")]))
    assert (await alice.client.post(f"{url}/regenerate", json={"feedback": "Make it shorter please."})).status_code == 200
    for fmt in ("markdown", "html", "zip"):
        assert (await alice.client.get(f"{url}/export?format={fmt}")).status_code == 200
    assert [d["id"] for d in (await alice.client.get(f"{BLOG}/drafts")).json()] == [did]

    calls, prompts = len(llm.calls), len(images.prompts)
    before = (await alice.client.get(url)).json()
    # another visitor: the draft does not exist for them, in any form
    assert (await bob.client.get(f"{BLOG}/drafts")).json() == [] and (await bob.client.get(f"{BLOG}/jobs")).json() == []
    attempts = [("GET", url, None), ("GET", f"{url}/export?format=zip", None), ("GET", f"{url}/images/0", None),
                ("PUT", url, {"title": "Taken over"}), ("POST", f"{url}/regenerate", {"feedback": "Replace everything."}),
                ("POST", f"{url}/images/0/generate", {"prompt": "Something else entirely"}),
                ("PATCH", f"{url}/images/0", {"alt_text": "changed"}), ("DELETE", f"{url}/images/0", None),
                ("POST", f"{url}/images", {"role": "section", "prompt": "Another picture", "alt_text": "x"}),
                ("GET", f"{BLOG}/jobs/{job_id}", None), ("POST", f"{BLOG}/jobs/{job_id}/cancel", None)]
    for method, path, body in attempts:
        r = await bob.client.request(method, path, json=body)
        assert r.status_code == 404, f"{method} {path} -> {r.status_code} {r.text}"
    assert (await alice.client.get(url)).json() == before
    assert len(llm.calls) == calls and len(images.prompts) == prompts                 # refused attempts spend nothing


async def test_the_owner_still_signs_in_and_sees_everything(visitors, monkeypatch, db_session, use_llm):  # noqa: F811
    await seed_knowledge(monkeypatch)
    use_llm(FakeLLM())
    v = await visitors()
    did = await write_article(v)
    await make_admin(db_session)
    owner = await visitors(IP_B)
    r = await sign_in(owner.client, "root@example.com")                     # signs in from a browser that was a visitor
    assert r.status_code == 200
    owner.client.headers["X-CSRF-Token"] = r.json()["csrf_token"]
    me = (await owner.client.get("/api/v1/auth/me")).json()
    assert me["visitor"] is False and "admin" in me["roles"]
    assert (await owner.client.get("/api/v1/admin/users")).status_code == 200
    assert [d["id"] for d in (await owner.client.get(f"{BLOG}/drafts")).json()] == [did]
    assert (await owner.client.post("/api/v1/auth/logout")).status_code == 204
    assert (await owner.client.get("/api/v1/admin/users")).status_code == 403          # signed out: back to an anonymous visitor
    assert (await owner.client.get("/api/v1/auth/me")).json()["visitor"] is True


async def test_switching_demo_mode_off_restores_sign_in(visitors, monkeypatch):
    v = await visitors()
    monkeypatch.setattr(settings, "PUBLIC_DEMO_MODE", False)
    for path in ("/api/v1/auth/me", f"{BLOG}/drafts"):
        assert (await v.client.get(path)).status_code == 401, path


# ------------------------------------------------------------------------------------------------ abuse limits
def limits(monkeypatch, **overrides):
    base = {"QUOTAS_ENABLED": True, "QUOTA_USER_JOBS_PER_DAY": 50, "QUOTA_GLOBAL_JOBS_PER_MONTH": 100}
    for key, value in {**base, **overrides}.items():
        monkeypatch.setattr(settings, key, value)


async def start(v: Visitor):
    r = await v.client.post(f"{BLOG}/jobs", json={**JOB, "topic": f"Testing topic {uuid.uuid4().hex[:6]}"})
    await get_job_runner().wait_idle()
    return r


@pytest.mark.parametrize("override,scope", [({"DEMO_IP_JOBS_PER_DAY": 2}, "network"), ({"DEMO_GLOBAL_JOBS_PER_DAY": 2}, "demo"),
                                            ({"QUOTA_GLOBAL_JOBS_PER_MONTH": 2}, "global")])
async def test_discarding_the_cookie_does_not_reset_the_limits(visitors, monkeypatch, use_llm, override, scope):  # noqa: F811
    await seed_knowledge(monkeypatch)
    llm = use_llm(FakeLLM())
    limits(monkeypatch, **override)
    for _ in range(2):
        assert (await start(await visitors(IP_A))).status_code == 202
    calls = len(llm.calls)
    refused = await start(await visitors(IP_A))                                 # a brand-new visitor from the same network
    assert refused.status_code == 429 and refused.json()["details"]["scope"] == scope, refused.text
    assert len(llm.calls) == calls
    elsewhere = await start(await visitors(IP_B))
    assert elsewhere.status_code == (202 if scope == "network" else 429)


async def test_visitor_daily_budgets_do_not_restrict_accounts(visitors, monkeypatch, db_session, use_llm):  # noqa: F811
    await seed_knowledge(monkeypatch)
    use_llm(FakeLLM())
    limits(monkeypatch, DEMO_GLOBAL_JOBS_PER_DAY=0)
    assert (await start(await visitors())).status_code == 429
    await make_admin(db_session)
    owner = await visitors(IP_B)
    owner.client.headers["X-CSRF-Token"] = (await sign_in(owner.client, "root@example.com")).json()["csrf_token"]
    assert (await start(owner)).status_code == 202


async def test_rewrite_and_image_limits_and_concurrency(visitors, monkeypatch, use_llm, use_images):  # noqa: F811
    await seed_knowledge(monkeypatch)
    use_llm(FakeLLM())
    images = use_images(FakeImages())
    v = await visitors()
    url = f"{BLOG}/drafts/{await write_article(v)}"
    limits(monkeypatch, DEMO_IP_REWRITES_PER_DAY=0, DEMO_GLOBAL_IMAGE_CALLS_PER_DAY=0)
    r = await v.client.post(f"{url}/regenerate", json={"feedback": "Make it shorter please."})
    assert r.status_code == 429 and r.json()["details"]["scope"] == "network"
    r = await v.client.post(f"{url}/images/0/generate", json={"prompt": "A plain blue chart"})
    assert r.status_code == 429 and r.json()["details"]["scope"] == "demo"
    limits(monkeypatch, DEMO_IP_REWRITES_PER_DAY=5, DEMO_GLOBAL_IMAGE_CALLS_PER_DAY=5, DEMO_MAX_CONCURRENT_CALLS=0)
    for path, body in (("regenerate", {"feedback": "Make it shorter please."}), ("images/0/generate", {"prompt": "A plain blue chart"})):
        r = await v.client.post(f"{url}/{path}", json=body)
        assert r.status_code == 429 and r.json()["code"] == "TOO_MANY_ATTEMPTS", r.text
    assert images.prompts == [] and demo._active_calls == 0
    monkeypatch.setattr(settings, "DEMO_MAX_CONCURRENT_CALLS", 1)
    for _ in range(2):                                                    # the slot is released after every call
        assert (await v.client.post(f"{url}/images/0/generate", json={"prompt": "A plain blue chart"})).status_code == 200
    assert demo._active_calls == 0


async def test_new_visitors_writes_and_feedback_are_limited_per_address(visitors, monkeypatch):
    monkeypatch.setattr(settings, "DEMO_NEW_VISITORS_PER_IP_PER_HOUR", 2)
    first, _ = await visitors(), await visitors()
    third = Visitor()
    assert (await third.client.get("/api/v1/auth/me")).status_code == 429
    await third.client.aclose()
    assert (await first.client.get("/api/v1/auth/me")).status_code == 200          # existing visitors are unaffected
    other = await visitors(IP_B)

    monkeypatch.setattr(settings, "DEMO_IP_FEEDBACK_PER_DAY", 2)
    codes = [(await first.client.post("/api/v1/auth/feedback", json={"message": "A note."})).status_code for _ in range(3)]
    assert codes == [201, 201, 429]
    monkeypatch.setattr(settings, "DEMO_WRITES_PER_IP_PER_MINUTE", 1)
    demo._writes.clear()
    codes = [(await other.client.post("/api/v1/auth/feedback", json={"message": "A note."})).status_code for _ in range(2)]
    assert codes == [201, 429]


def test_demo_mode_refuses_to_start_without_its_safeguards():
    assert Settings.model_fields["PUBLIC_DEMO_MODE"].default is False
    ok = {"PUBLIC_DEMO_MODE": True, "QUOTAS_ENABLED": True, "EVALUATION_ONLY": True, "SESSION_SECRET": "s" * 48, "_env_file": None}
    assert Settings(**ok).PUBLIC_DEMO_MODE
    for broken in ({"QUOTAS_ENABLED": False}, {"EVALUATION_ONLY": False}, {"SESSION_SECRET": "short"}):
        with pytest.raises(ValueError, match="PUBLIC_DEMO_MODE"):
            Settings(**{**ok, **broken})
