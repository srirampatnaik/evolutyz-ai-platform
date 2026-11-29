"""Usage protection: atomic reservations, per-user and global limits, every paid operation counted, refunds only when nothing
was spent. Providers are scripted fakes; no network, no key, no paid call."""
import asyncio
from typing import Any, Dict

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select, text

from app.blog.jobs.runner import get_job_runner
from app.core.config import settings
from app.core.exceptions import EvolutyzBaseException
from app.database.session import AsyncSessionLocal
from app.models.usage import UsageEvent
from tests.test_blog_agent import BLOG, JUDGE, REQUEST, WRITER, WRITER2, FakeLLM, approved_constitution, default_outline, good_doc, use_llm  # noqa: F401
from tests.test_blog_jobs import PromptImages, rich_article
from tests.test_blog_workflow import PNG, FakeImages, use_images  # noqa: F401


class SmartLLM(FakeLLM):
    """Answers any number of calls, in any order (concurrent jobs interleave): outline prompt -> outline, otherwise the article."""

    def __init__(self, article: Dict[str, Any] = None) -> None:
        super().__init__(outputs=[])
        self.article = article or rich_article()

    async def complete_json(self, system, user, *, max_tokens=None, schema=None):
        self.calls.append({"system": system, "user": user})
        return default_outline() if "Produce an outline" in user else self.article


@pytest.fixture(autouse=True)
def quotas_on(monkeypatch):
    monkeypatch.setattr(settings, "QUOTAS_ENABLED", True)
    for name, value in dict(QUOTA_USER_JOBS_PER_DAY=2, QUOTA_USER_REWRITES_PER_DAY=1, QUOTA_USER_IMAGE_RETRIES_PER_DAY=1,
                            QUOTA_GLOBAL_JOBS_PER_MONTH=50, QUOTA_GLOBAL_REWRITES_PER_MONTH=50, QUOTA_GLOBAL_IMAGE_CALLS_PER_MONTH=100,
                            QUOTA_MAX_ACTIVE_JOBS_PER_USER=-1, QUOTA_MAX_ACTIVE_JOBS_GLOBAL=-1, QUOTA_EXEMPT_ADMINS=False).items():
        monkeypatch.setattr(settings, name, value)


async def start(client, use_llm, headers=WRITER, mode="TEXT_ONLY", topic="Zorbex analytics platform", llm=None):
    return await client.post(f"{BLOG}/jobs", json={**REQUEST, "topic": topic, "visual_mode": mode}, headers=headers)


async def prep(client, use_llm):
    await approved_constitution(client)
    good_doc()
    return use_llm(SmartLLM())


async def events(kind=None):
    async with AsyncSessionLocal() as s:
        stmt = select(UsageEvent)
        if kind:
            stmt = stmt.where(UsageEvent.kind == kind)
        return list((await s.execute(stmt)).scalars().all())


async def used_units(kind: str) -> int:
    async with AsyncSessionLocal() as s:
        return int((await s.execute(select(func.coalesce(func.sum(UsageEvent.units), 0)).where(UsageEvent.kind == kind, UsageEvent.released_at.is_(None)))).scalar_one())


# ------------------------------------------------------------------------------------------ per-user daily limit
async def test_third_job_of_the_day_is_refused_before_anything_is_spent(async_client: AsyncClient, use_llm):
    llm = await prep(async_client, use_llm)
    for n in (1, 2):
        r = await start(async_client, use_llm, topic=f"Zorbex analytics platform {n}")
        assert r.status_code == 202, r.text
        await get_job_runner().wait_idle()
    calls_before = len(llm.calls)
    r = await start(async_client, use_llm, topic="Zorbex analytics platform 3")
    assert r.status_code == 429 and r.json()["code"] == "QUOTA_EXCEEDED"
    d = r.json()["details"]
    assert d["scope"] == "user" and d["kind"] == "JOB" and d["limit"] == 2 and d["used"] == 2 and d["resets_at"]
    assert "Retry-After" in r.headers and int(r.headers["Retry-After"]) >= 1
    assert "2 article generation" in r.json()["error"]
    assert len(llm.calls) == calls_before                                       # the refusal made no provider call
    assert len(await events("JOB")) == 2                                        # and recorded nothing


async def test_other_users_have_their_own_daily_allowance(async_client: AsyncClient, use_llm):
    await prep(async_client, use_llm)
    for n in (1, 2):
        assert (await start(async_client, use_llm, topic=f"Zorbex analytics platform {n}")).status_code == 202
        await get_job_runner().wait_idle()
    assert (await start(async_client, use_llm, topic="Zorbex analytics platform 3")).status_code == 429
    assert (await start(async_client, use_llm, headers=WRITER2)).status_code == 202


async def test_concurrent_requests_cannot_slip_past_the_limit(async_client: AsyncClient, use_llm):
    """Atomicity: 8 simultaneous requests from one user against a limit of 2 -> exactly 2 are accepted."""
    llm = await prep(async_client, use_llm)
    results = await asyncio.gather(*[start(async_client, use_llm, topic=f"Zorbex analytics platform {n}") for n in range(8)])
    codes = sorted(r.status_code for r in results)
    assert codes == [202, 202] + [429] * 6, codes
    await get_job_runner().wait_idle()
    assert len(await events("JOB")) == 2 and len(llm.calls) == 4              # 2 jobs x (outline + article)


async def test_concurrent_requests_cannot_slip_past_the_global_budget(async_client: AsyncClient, use_llm, monkeypatch):
    monkeypatch.setattr(settings, "QUOTA_GLOBAL_JOBS_PER_MONTH", 3)
    monkeypatch.setattr(settings, "QUOTA_USER_JOBS_PER_DAY", 10)
    await prep(async_client, use_llm)
    users = [{"X-Dev-User-Id": f"user{n}", "X-Dev-Roles": "content_editor"} for n in range(6)]
    results = await asyncio.gather(*[start(async_client, use_llm, headers=h) for h in users])
    assert sorted(r.status_code for r in results) == [202, 202, 202, 429, 429, 429]
    assert all(r.json()["details"]["scope"] == "global" for r in results if r.status_code == 429)
    await get_job_runner().wait_idle()


# --------------------------------------------------------------------------------------- active-job bounds
async def test_one_active_job_per_user_and_a_bounded_global_queue(async_client: AsyncClient, use_llm, use_images, monkeypatch):
    monkeypatch.setattr(settings, "QUOTA_MAX_ACTIVE_JOBS_PER_USER", 1)
    monkeypatch.setattr(settings, "QUOTA_MAX_ACTIVE_JOBS_GLOBAL", 2)
    monkeypatch.setattr(settings, "QUOTA_USER_JOBS_PER_DAY", 10)
    await prep(async_client, use_llm)
    gate = asyncio.Event()
    use_images(PromptImages(gate=gate))
    first = await start(async_client, use_llm, mode="HERO_ONLY", topic="Zorbex analytics platform A")
    assert first.status_code == 202
    second = await start(async_client, use_llm, topic="Zorbex analytics platform B")
    assert second.status_code == 429 and second.json()["details"]["scope"] == "active"
    other = await start(async_client, use_llm, headers=WRITER2, mode="HERO_ONLY")
    assert other.status_code == 202
    third = await start(async_client, use_llm, headers={"X-Dev-User-Id": "zed", "X-Dev-Roles": "content_editor"})
    assert third.status_code == 429 and "queue is full" in third.json()["error"]
    gate.set()
    await get_job_runner().wait_idle()


# ---------------------------------------------------------------------------------- every paid operation counts
async def test_job_images_are_reserved_with_the_job_and_counted_globally(async_client: AsyncClient, use_llm, use_images):
    await prep(async_client, use_llm)
    use_images(PromptImages())
    assert (await start(async_client, use_llm, mode="FULL")).status_code == 202
    await get_job_runner().wait_idle()
    assert await used_units("JOB") == 1 and await used_units("IMAGE_JOB") == 3


async def test_manual_image_generation_is_limited_and_a_refusal_never_calls_the_provider(async_client: AsyncClient, use_llm, use_images):
    await prep(async_client, use_llm)
    use_images(PromptImages())
    jid = (await start(async_client, use_llm)).json()["id"]
    await get_job_runner().wait_idle()
    did = (await async_client.get(f"{BLOG}/jobs/{jid}", headers=WRITER)).json()["draft_id"]
    for p in ("first concept", "second concept"):
        assert (await async_client.post(f"{BLOG}/drafts/{did}/images", json={"prompt": p, "role": "section", "after_heading": "Consolidated reporting"}, headers=WRITER)).status_code == 201
    imgs = use_images(PromptImages())
    ok = await async_client.post(f"{BLOG}/drafts/{did}/images/0/generate", json={}, headers=WRITER)
    assert ok.status_code == 200
    refused = await async_client.post(f"{BLOG}/drafts/{did}/images/1/generate", json={}, headers=WRITER)
    assert refused.status_code == 429 and refused.json()["details"]["kind"] == "IMAGE_RETRY"
    assert len(imgs.prompts) == 1                                               # provider untouched by the refused request
    d = (await async_client.get(f"{BLOG}/drafts/{did}", headers=WRITER)).json()
    assert d["image_suggestions"][1]["state"] == "none"                         # slot untouched: phase A rolled back with the refusal
    assert await used_units("IMAGE_RETRY") == 1


async def test_a_request_refused_for_another_reason_does_not_consume_quota(async_client: AsyncClient, use_llm, use_images):
    await prep(async_client, use_llm)
    use_images(PromptImages())
    jid = (await start(async_client, use_llm)).json()["id"]
    await get_job_runner().wait_idle()
    did = (await async_client.get(f"{BLOG}/jobs/{jid}", headers=WRITER)).json()["draft_id"]
    r = await async_client.post(f"{BLOG}/drafts/{did}/images/9/generate", json={}, headers=WRITER)      # no such slot
    assert r.status_code == 404 and await used_units("IMAGE_RETRY") == 0


async def test_rewrites_are_limited_separately_from_jobs(async_client: AsyncClient, use_llm):
    llm = await prep(async_client, use_llm)
    jid = (await start(async_client, use_llm)).json()["id"]
    await get_job_runner().wait_idle()
    did = (await async_client.get(f"{BLOG}/jobs/{jid}", headers=WRITER)).json()["draft_id"]
    ok = await async_client.post(f"{BLOG}/drafts/{did}/regenerate", json={"feedback": "make it shorter please"}, headers=WRITER)
    assert ok.status_code == 200, ok.text
    calls = len(llm.calls)
    refused = await async_client.post(f"{BLOG}/drafts/{did}/regenerate", json={"feedback": "and friendlier please"}, headers=WRITER)
    assert refused.status_code == 429 and refused.json()["details"]["kind"] == "REWRITE"
    assert len(llm.calls) == calls
    assert await used_units("REWRITE") == 1 and await used_units("JOB") == 1


async def test_a_failed_rewrite_is_still_counted_because_the_provider_may_have_billed(async_client: AsyncClient, use_llm):
    class Boom(SmartLLM):
        async def complete_json(self, system, user, **kw):
            if "PREVIOUS DRAFT" in user:
                raise EvolutyzBaseException("provider failed after being called")
            return await super().complete_json(system, user, **kw)

    await approved_constitution(async_client)
    good_doc()
    use_llm(Boom())
    jid = (await start(async_client, use_llm)).json()["id"]
    await get_job_runner().wait_idle()
    did = (await async_client.get(f"{BLOG}/jobs/{jid}", headers=WRITER)).json()["draft_id"]
    r = await async_client.post(f"{BLOG}/drafts/{did}/regenerate", json={"feedback": "make it shorter please"}, headers=WRITER)
    assert r.status_code == 400
    assert await used_units("REWRITE") == 1                                      # not refunded


# ---------------------------------------------------------------------------------------------- refunds
async def test_only_a_job_cancelled_before_it_started_is_refunded(async_client: AsyncClient, use_llm, monkeypatch):
    await prep(async_client, use_llm)
    # A job that never starts: hold the runner by saturating its semaphore with a job gated on its first call.
    monkeypatch.setattr(settings, "BLOG_JOB_CONCURRENCY", 1)
    runner = get_job_runner()
    runner._loop = None                                                          # rebind the semaphore with the new concurrency
    gate = asyncio.Event()

    class Slow(SmartLLM):
        async def complete_json(self, system, user, **kw):
            await gate.wait()
            return await super().complete_json(system, user, **kw)

    use_llm(Slow())
    first = (await start(async_client, use_llm, topic="Zorbex analytics platform one")).json()
    second = (await start(async_client, use_llm, topic="Zorbex analytics platform two")).json()
    assert len(await events("JOB")) == 2
    cancelled = await async_client.post(f"{BLOG}/jobs/{second['id']}/cancel", headers=WRITER)
    assert cancelled.status_code == 200 and cancelled.json()["status"] == "CANCELLED"
    assert await used_units("JOB") == 1                                          # refunded: it never reached a provider
    gate.set()
    await runner.wait_idle()
    assert await used_units("JOB") == 1 and first["id"]


async def test_failed_jobs_are_not_refunded(async_client: AsyncClient, use_llm):
    await approved_constitution(async_client)
    good_doc()
    use_llm(FakeLLM(outputs=[RuntimeError("boom")]))
    jid = (await start(async_client, use_llm)).json()["id"]
    await get_job_runner().wait_idle()
    assert (await async_client.get(f"{BLOG}/jobs/{jid}", headers=WRITER)).json()["status"] == "FAILED"
    assert await used_units("JOB") == 1


# --------------------------------------------------------------------------------------------- misc rules
async def test_quotas_off_means_nothing_is_recorded_or_limited(async_client: AsyncClient, use_llm, monkeypatch):
    monkeypatch.setattr(settings, "QUOTAS_ENABLED", False)
    await prep(async_client, use_llm)
    for n in range(4):
        assert (await start(async_client, use_llm, topic=f"Zorbex analytics platform {n}")).status_code == 202
        await get_job_runner().wait_idle()
    assert await events() == []


async def test_unlimited_and_zero_limits(async_client: AsyncClient, use_llm, monkeypatch):
    await prep(async_client, use_llm)
    monkeypatch.setattr(settings, "QUOTA_USER_JOBS_PER_DAY", -1)
    for n in range(3):
        assert (await start(async_client, use_llm, topic=f"Zorbex analytics platform {n}")).status_code == 202
        await get_job_runner().wait_idle()
    monkeypatch.setattr(settings, "QUOTA_USER_JOBS_PER_DAY", 0)
    r = await start(async_client, use_llm, topic="Zorbex analytics platform zero")
    assert r.status_code == 429 and r.json()["details"]["limit"] == 0


async def test_a_replayed_idempotent_request_does_not_reserve_twice(async_client: AsyncClient, use_llm):
    await prep(async_client, use_llm)
    h = {**WRITER, "Idempotency-Key": "abc-123"}
    a = await async_client.post(f"{BLOG}/jobs", json={**REQUEST, "visual_mode": "TEXT_ONLY"}, headers=h)
    b = await async_client.post(f"{BLOG}/jobs", json={**REQUEST, "visual_mode": "TEXT_ONLY"}, headers=h)
    assert a.status_code == 202 and b.status_code == 200 and a.json()["id"] == b.json()["id"]
    await get_job_runner().wait_idle()
    assert len(await events("JOB")) == 1


async def test_usage_endpoint_reports_remaining_without_prices(async_client: AsyncClient, use_llm):
    await prep(async_client, use_llm)
    assert (await start(async_client, use_llm)).status_code == 202
    await get_job_runner().wait_idle()
    u = (await async_client.get(f"{BLOG}/usage", headers=WRITER)).json()
    assert u["enabled"] is True and u["user_daily"]["jobs"] == {**u["user_daily"]["jobs"], "limit": 2, "used": 1, "remaining": 1}
    assert u["global_monthly"]["jobs"]["used"] == 1 and u["max_images_per_article"] == 3
    assert "usd" not in str(u).lower() and "price" not in str(u).lower()


def test_hosted_mode_cannot_disable_quotas_or_run_with_dev_auth(monkeypatch):
    from app.core.config import Settings
    base = dict(DEPLOYMENT_MODE="hosted", ENVIRONMENT="production", SESSION_SECRET="s" * 40, PUBLIC_BASE_URL="https://x.onrender.com",
                QUOTAS_ENABLED=True, EVALUATION_ONLY=True, EARLY_ACCESS_MODE=True, KNOWLEDGE_STORAGE_BACKEND="s3",
                DATABASE_URL="postgresql://evolutyz_app:x@h-pooler.neon.tech/db")
    monkeypatch.delenv("MIGRATION_DATABASE_URL", raising=False)
    Settings(_env_file=None, **base)                                              # the good configuration is accepted
    for bad in (dict(QUOTAS_ENABLED=False), dict(DEV_AUTH_ENABLED=True), dict(SESSION_COOKIE_SECURE=False), dict(SESSION_SECRET="short"),
                dict(PUBLIC_BASE_URL="http://x"), dict(EVALUATION_ONLY=False), dict(KNOWLEDGE_STORAGE_BACKEND="local"), dict(ENVIRONMENT="development"),
                dict(DB_SSL_VERIFY=False), dict(DATABASE_URL=None)):
        with pytest.raises(Exception):
            Settings(_env_file=None, **{**base, **bad})
    monkeypatch.setenv("MIGRATION_DATABASE_URL", "postgresql://evolutyz_migrator:x@h/db")
    with pytest.raises(Exception):
        Settings(_env_file=None, **base)                                          # owner / migrator credentials may never reach the host


def test_hosted_mode_mounts_no_brand_or_knowledge_management_api(monkeypatch):
    """The hosted service exposes neither the Brand Constitution nor the knowledge-management endpoints (administered offline)."""
    import importlib
    import app.api.v1.router as router_mod
    paths_local = {r.path for r in router_mod.api_router.routes}
    assert any(p.startswith("/brand") for p in paths_local) and any(p.startswith("/knowledge") for p in paths_local)
    monkeypatch.setattr(settings, "DEPLOYMENT_MODE", "hosted")
    try:
        reloaded = importlib.reload(router_mod)
        paths_hosted = {r.path for r in reloaded.api_router.routes}
        assert not any(p.startswith("/brand") or p.startswith("/knowledge") for p in paths_hosted)
        assert any(p.startswith("/auth") for p in paths_hosted) and any(p.startswith("/blog") for p in paths_hosted)
    finally:
        monkeypatch.setattr(settings, "DEPLOYMENT_MODE", "local")
        importlib.reload(router_mod)
