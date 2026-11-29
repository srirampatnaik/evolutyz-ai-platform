"""Generation-job recovery under Render-style deploys: overlapping instances, graceful shutdown, lazy sweeping, duplicate claims.
Everything is lease-based and billing-safe: an uncertain paid request is NEVER retried. Providers are scripted fakes."""
import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select, text

from app.blog.image_service import PROCESS_ID, sweep_interrupted
from app.blog.jobs.executor import JobExecutor
from app.blog.jobs.runner import InProcessJobRunner, expire_own_leases, get_job_runner, has_pending_work, recover_jobs
from app.core.config import settings
from app.database.session import AsyncSessionLocal
from app.main import app
from app.llm.client import get_llm_client
from app.llm.images import get_image_client
from app.models.blog import BlogDraft
from app.models.blog_job import BlogGenerationJob
from tests.test_blog_agent import BLOG, REQUEST, WRITER, FakeLLM, approved_constitution, default_outline, good_doc, use_llm  # noqa: F401
from tests.test_blog_jobs import PromptImages, _job, rich_article
from tests.test_blog_workflow import use_images  # noqa: F401

NOW = lambda: datetime.now(timezone.utc)  # noqa: E731


class SmartLLM(FakeLLM):
    def __init__(self, gate: asyncio.Event = None) -> None:
        super().__init__(outputs=[])
        self.gate = gate

    async def complete_json(self, system, user, *, max_tokens=None, schema=None):
        self.calls.append({"system": system, "user": user})
        if self.gate is not None and "Produce an outline" not in user:
            await self.gate.wait()
        return default_outline() if "Produce an outline" in user else rich_article()


def second_instance(pid="p-second") -> InProcessJobRunner:
    """A second runner with its own process id, sharing the database: what a newly started Render instance looks like."""
    ex = JobExecutor(AsyncSessionLocal, lambda: app.dependency_overrides.get(get_llm_client, get_llm_client)(),
                     lambda: app.dependency_overrides.get(get_image_client, get_image_client)(), pid)
    return InProcessJobRunner(ex, AsyncSessionLocal)


async def wait_for(predicate, timeout=5.0):
    end = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < end:
        if await predicate():
            return True
        await asyncio.sleep(0.02)
    return False


async def status_of(job_id):
    async with AsyncSessionLocal() as s:
        return (await s.execute(select(BlogGenerationJob.status).where(BlogGenerationJob.id == job_id))).scalar_one()


# ------------------------------------------------------------------------------------ overlapping deployments
async def test_a_new_instance_starting_does_not_kill_a_healthy_job_of_the_old_instance(async_client, use_llm, use_images):
    await approved_constitution(async_client)
    good_doc()
    gate = asyncio.Event()
    llm = use_llm(SmartLLM(gate))
    use_images(PromptImages())
    r = await async_client.post(f"{BLOG}/jobs", json={**REQUEST, "visual_mode": "TEXT_ONLY"}, headers=WRITER)
    job_id = r.json()["id"]
    import uuid
    jid = uuid.UUID(job_id)
    assert await wait_for(lambda: _is(jid, "RUNNING"))                         # the OLD instance is mid-job (heartbeat fresh)

    new = second_instance()
    await new.start()                                                          # the NEW instance starts: it must leave the job alone
    assert await status_of(jid) == "RUNNING"
    async with AsyncSessionLocal() as s:
        j = (await s.execute(select(BlogGenerationJob))).scalar_one()
        assert j.error_code is None and j.lease_owner == PROCESS_ID

    gate.set()
    await get_job_runner().wait_idle()
    assert await status_of(jid) == "SUCCEEDED"                                 # the old instance finished it normally
    assert len(llm.calls) == 2                                                 # and nothing was ever re-run
    await new.stop()


async def _is(jid, status):
    return (await status_of(jid)) == status


async def test_foreign_running_job_with_fresh_heartbeat_survives_start_and_sweep(db_session):
    db_session.add(_job(status="RUNNING", lease_owner="p-other", heartbeat_at=NOW() - timedelta(seconds=settings.BLOG_JOB_LEASE_SECONDS / 2)))
    await db_session.commit()
    for startup in (True, False):
        assert await recover_jobs(AsyncSessionLocal, PROCESS_ID, startup=startup) == []
        assert (await status_of_only()) == "RUNNING"


async def status_of_only():
    async with AsyncSessionLocal() as s:
        return (await s.execute(select(BlogGenerationJob.status))).scalar_one()


async def test_expired_lease_is_recovered_whoever_owns_it_and_never_retried(db_session):
    db_session.add(_job(status="RUNNING", lease_owner="p-other", heartbeat_at=NOW() - timedelta(seconds=settings.BLOG_JOB_LEASE_SECONDS + 5)))
    await db_session.commit()
    assert await recover_jobs(AsyncSessionLocal, PROCESS_ID, startup=False) == []
    async with AsyncSessionLocal() as s:
        j = (await s.execute(select(BlogGenerationJob))).scalar_one()
    assert j.status == "FAILED" and j.error_code == "INTERRUPTED_BEFORE_ARTICLE"
    assert "billed" in j.error_message                                         # the user is told a paid call may have happened


async def test_a_fresh_foreign_image_slot_is_left_alone_but_an_old_one_is_marked_uncertain(async_client, use_llm, use_images):
    await approved_constitution(async_client)
    good_doc()
    use_llm(SmartLLM())
    use_images(PromptImages())
    jid = (await async_client.post(f"{BLOG}/jobs", json={**REQUEST, "visual_mode": "HERO_ONLY"}, headers=WRITER)).json()["id"]
    await get_job_runner().wait_idle()

    async def set_slot(since):
        async with AsyncSessionLocal() as s:
            d = (await s.execute(select(BlogDraft))).scalar_one()
            d.image_suggestions = [{**d.image_suggestions[0], "state": "generating", "owner": "p-other", "generating_since": since.isoformat()}]
            await s.commit()

    await set_slot(NOW())
    assert await sweep_interrupted(AsyncSessionLocal, startup=True) == 0       # healthy other instance: untouched, even at start-up
    await set_slot(NOW() - timedelta(seconds=settings.IMAGE_TIMEOUT_SECONDS + 120))
    assert await sweep_interrupted(AsyncSessionLocal, startup=False) == 1
    async with AsyncSessionLocal() as s:
        slot = (await s.execute(select(BlogDraft))).scalar_one().image_suggestions[0]
    assert slot["state"] == "uncertain" and slot["error_code"] == "INTERRUPTED" and slot["uncertain"] is True and jid


# ------------------------------------------------------------------------------ duplicate generation prevention
async def test_two_instances_racing_for_the_same_queued_job_run_it_once(async_client, use_llm, use_images):
    await approved_constitution(async_client)
    good_doc()
    llm = use_llm(SmartLLM())
    use_images(PromptImages())
    async with AsyncSessionLocal() as s:
        job = _job(status="QUEUED", request_fingerprint="b" * 64, steps=[{"key": k, "status": "pending"} for k in ("retrieve", "outline", "write", "validate", "save")],
                   visual_mode="TEXT_ONLY", request={**REQUEST, "scope": "corporate", "visual_mode": "TEXT_ONLY"}, attempts=0, created_by="wanda")
        s.add(job)
        await s.commit()
        job_id = job.id
    a, b = get_job_runner().executor, second_instance("p-b").executor
    await asyncio.gather(a.run(job_id), b.run(job_id), a.run(job_id))
    assert len(llm.calls) == 2                                                 # ONE outline + ONE article, not two jobs' worth
    async with AsyncSessionLocal() as s:
        j = (await s.execute(select(BlogGenerationJob))).scalar_one()
        assert j.status == "SUCCEEDED" and j.attempts == 1
        assert len((await s.execute(select(BlogDraft))).scalars().all()) == 1


# -------------------------------------------------------------------------------------------- graceful shutdown
async def test_shutdown_hands_leases_back_so_the_successor_recovers_immediately(async_client, use_llm, use_images):
    await approved_constitution(async_client)
    good_doc()
    gate = asyncio.Event()                                                     # never released: the job is mid-call when SIGTERM arrives
    llm = use_llm(SmartLLM(gate))
    use_images(PromptImages())
    import uuid
    jid = uuid.UUID((await async_client.post(f"{BLOG}/jobs", json={**REQUEST, "visual_mode": "TEXT_ONLY"}, headers=WRITER)).json()["id"])
    assert await wait_for(lambda: _is(jid, "RUNNING"))
    runner = get_job_runner()
    await runner.stop()                                                        # lifespan shutdown
    async with AsyncSessionLocal() as s:
        j = (await s.execute(select(BlogGenerationJob))).scalar_one()
        assert j.status == "RUNNING" and j.heartbeat_at < NOW() - timedelta(seconds=settings.BLOG_JOB_LEASE_SECONDS)   # lease handed back
    calls = len(llm.calls)
    successor = second_instance("p-successor")
    assert await recover_jobs(AsyncSessionLocal, "p-successor", startup=True) == []
    async with AsyncSessionLocal() as s:
        j = (await s.execute(select(BlogGenerationJob))).scalar_one()
    assert j.status == "FAILED" and j.error_code == "INTERRUPTED_BEFORE_ARTICLE"    # honest, immediate, no waiting for the lease
    assert len(llm.calls) == calls                                              # and NOTHING was retried
    await successor.stop()


async def test_shutdown_mid_image_call_records_the_slot_as_uncertain_not_retried(async_client, use_llm, use_images):
    await approved_constitution(async_client)
    good_doc()
    use_llm(SmartLLM())
    use_images(PromptImages())
    jid = (await async_client.post(f"{BLOG}/jobs", json={**REQUEST, "visual_mode": "TEXT_ONLY"}, headers=WRITER)).json()["id"]
    await get_job_runner().wait_idle()
    did = (await async_client.get(f"{BLOG}/jobs/{jid}", headers=WRITER)).json()["draft_id"]
    await async_client.post(f"{BLOG}/drafts/{did}/images", json={"prompt": "a manual concept", "role": "hero"}, headers=WRITER)
    gate = asyncio.Event()
    imgs = use_images(PromptImages(gate=gate))
    request = asyncio.ensure_future(async_client.post(f"{BLOG}/drafts/{did}/images/0/generate", json={}, headers=WRITER))
    assert await wait_for(lambda: _nonempty(imgs))
    await get_job_runner().stop()                                              # SIGTERM while the paid call is in flight
    async with AsyncSessionLocal() as s:
        slot = (await s.execute(select(BlogDraft))).scalar_one().image_suggestions[0]
    assert slot["state"] == "uncertain" and slot["error_code"] == "INTERRUPTED"
    assert len(imgs.prompts) == 1                                               # never retried
    request.cancel()
    await asyncio.gather(request, return_exceptions=True)


async def _nonempty(imgs):
    return bool(imgs.prompts)


async def test_expire_own_leases_only_touches_this_process(db_session):
    db_session.add(_job(status="RUNNING", lease_owner=PROCESS_ID, heartbeat_at=NOW(), request_fingerprint="1" * 64))
    db_session.add(_job(status="RUNNING", lease_owner="p-other", heartbeat_at=NOW(), request_fingerprint="2" * 64))
    await db_session.commit()
    assert await expire_own_leases(AsyncSessionLocal, PROCESS_ID) == 1
    async with AsyncSessionLocal() as s:
        rows = {j.lease_owner: j.heartbeat_at for j in (await s.execute(select(BlogGenerationJob))).scalars()}
    assert rows[PROCESS_ID] < NOW() - timedelta(seconds=settings.BLOG_JOB_LEASE_SECONDS) and rows["p-other"] > NOW() - timedelta(seconds=5)


# -------------------------------------------------------------------------------------------------- lazy sweeper
async def test_the_sweeper_is_lazy_it_stops_when_idle_and_wakes_for_work(db_session, monkeypatch):
    queries = []
    runner = InProcessJobRunner(second_instance().executor, AsyncSessionLocal)

    async def no_wait(self):
        await asyncio.sleep(0)
    monkeypatch.setattr(InProcessJobRunner, "_pause", no_wait)
    from sqlalchemy import event
    from app.database.session import async_engine
    event.listen(async_engine.sync_engine, "before_cursor_execute", lambda *a, **k: queries.append(a[2]))

    assert not await has_pending_work(AsyncSessionLocal)
    runner._bind()
    runner.ensure_sweeper()
    await asyncio.wait_for(runner._sweeper, timeout=5)                         # nothing pending: one pass, then it ENDS by itself
    n_idle = len(queries)
    await asyncio.sleep(0.1)
    assert len(queries) == n_idle                                              # and an idle service makes no further queries

    db_session.add(_job(status="RUNNING", lease_owner="p-other", heartbeat_at=NOW(), request_fingerprint="3" * 64))
    await db_session.commit()
    assert await has_pending_work(AsyncSessionLocal)
    runner.ensure_sweeper()
    await asyncio.sleep(0.2)
    assert not runner._sweeper.done()                                          # work is pending: it keeps watching
    assert len(queries) > n_idle
    runner._sweeper.cancel()
    await asyncio.gather(runner._sweeper, return_exceptions=True)


async def test_the_sweeper_dispatches_a_queued_job_orphaned_by_a_dead_instance(async_client, use_llm, use_images, monkeypatch):
    await approved_constitution(async_client)
    good_doc()
    llm = use_llm(SmartLLM())
    use_images(PromptImages())
    async with AsyncSessionLocal() as s:
        job = _job(status="QUEUED", request_fingerprint="c" * 64, steps=[{"key": k, "status": "pending"} for k in ("retrieve", "outline", "write", "validate", "save")],
                   visual_mode="TEXT_ONLY", request={**REQUEST, "scope": "corporate", "visual_mode": "TEXT_ONLY"}, attempts=0, created_by="wanda")
        s.add(job)
        await s.commit()
        job_id = job.id

    async def no_wait(self):
        await asyncio.sleep(0)
    monkeypatch.setattr(InProcessJobRunner, "_pause", no_wait)
    runner = get_job_runner()
    runner._bind()
    runner.ensure_sweeper()
    assert await wait_for(lambda: _is(job_id, "SUCCEEDED"), timeout=10)
    assert len(llm.calls) == 2
    await runner.wait_idle()
