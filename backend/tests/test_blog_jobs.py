"""Blog generation jobs: automatic visuals as a persisted, idempotent, bounded workflow. Providers are scripted fakes;
no network, no key, no paid call."""
import asyncio
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app.blog import image_slots
from app.blog.image_service import PROCESS_ID, sweep_interrupted
from app.blog.jobs.runner import get_job_runner, recover_jobs
from app.core.config import settings
from app.database.session import AsyncSessionLocal
from app.llm.client import Usage, get_llm_client
from app.llm.images import ImageProviderError, ImageRejectedError, ImageTimeoutError, get_image_client
from app.main import app
from app.models.blog import BlogDraft
from app.models.blog_job import BlogGenerationJob
from tests.test_blog_agent import BLOG, JUDGE, REQUEST, WRITER, WRITER2, FakeLLM, approved_constitution, default_outline, good_doc, use_llm  # noqa: F401
from tests.test_blog_workflow import PNG, FakeImages, use_images  # noqa: F401

SECTIONS = ["Consolidated reporting", "Faster decisions", "Rolling it out"]


def rich_article(suggestions: List[Dict[str, Any]] = None, sections: List[str] = None, **over) -> Dict[str, Any]:
    sections = sections or SECTIONS
    art = {"title": "One dashboard for operations", "introduction": "Teams want clarity.",
           "sections": [{"heading": h, "body": f"{h} matters.", "claims": [{"text": f"Zorbex consolidates reporting ({h}).", "evidence": ["E1"]}]}
                        for h in sections],
           "conclusion": "Talk to us.",
           "image_suggestions": suggestions if suggestions is not None else [
               {"placement": "Article header", "alt_text": "dashboard", "prompt": "a clean dashboard", "role": "hero"},
               {"placement": "After first", "alt_text": "reports", "prompt": "reports merging into one view", "role": "section", "after_heading": SECTIONS[0]},
               {"placement": "After second", "alt_text": "decisions", "prompt": "a team deciding quickly", "role": "section", "after_heading": SECTIONS[1]}]}
    art.update(over)
    return art


class PromptImages:
    """Image client with per-prompt behaviour: pass, or raise a given provider error. Counts every call."""
    model = "fake/image"

    def __init__(self, fail: Dict[str, Exception] = None, gate: asyncio.Event = None) -> None:
        self.prompts: List[str] = []
        self.fail, self.gate = fail or {}, gate

    async def generate(self, prompt: str) -> bytes:
        self.prompts.append(prompt)
        if self.gate is not None:
            await self.gate.wait()
        for key, exc in self.fail.items():
            if key in prompt:
                raise exc
        return PNG


class BudgetLLM(FakeLLM):
    def __init__(self, calls: int, **kw) -> None:
        super().__init__(**kw)
        self.usage = Usage(calls=calls)


async def setup(client, use_llm, article=None, outline=None, **kw):
    await approved_constitution(client)
    good_doc()
    return use_llm(FakeLLM(article=article or rich_article(), outline=outline, **kw))


async def run_job(client, mode="FULL", headers=WRITER, key=None, **req):
    h = dict(headers)
    if key:
        h["Idempotency-Key"] = key
    r = await client.post(f"{BLOG}/jobs", json={**REQUEST, "visual_mode": mode, **req}, headers=h)
    return r


async def finish(client, job_id: str, headers=WRITER) -> Dict[str, Any]:
    await get_job_runner().wait_idle()
    r = await client.get(f"{BLOG}/jobs/{job_id}", headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


async def get_draft(client, draft_id: str) -> Dict[str, Any]:
    return (await client.get(f"{BLOG}/drafts/{draft_id}", headers=JUDGE)).json()


# ================================================================== visual modes
async def test_full_mode_writes_the_article_then_generates_hero_and_two_section_images_in_place(async_client: AsyncClient, use_llm, use_images):
    llm = await setup(async_client, use_llm)
    seen = {}

    class Probe(PromptImages):
        async def generate(self, prompt):
            async with AsyncSessionLocal() as s:             # the article must already be saved when the FIRST image is requested
                seen.setdefault("drafts_at_first_image", len((await s.execute(select(BlogDraft.id))).all()))
            return await super().generate(prompt)

    imgs = use_images(Probe())
    r = await run_job(async_client)
    assert r.status_code == 202, r.text
    assert r.json()["status"] in ("QUEUED", "RUNNING") and r.json()["max_images"] == 3
    job = await finish(async_client, r.json()["id"])
    assert job["status"] == "SUCCEEDED" and job["draft_id"] and job["error_code"] is None
    assert [s["status"] for s in job["steps"]] == ["done"] * 8                        # 5 writing stages + 3 images
    assert seen["drafts_at_first_image"] == 1 and len(imgs.prompts) == 3 and len(llm.calls) == 2
    d = await get_draft(async_client, job["draft_id"])
    slots = d["image_suggestions"]
    assert [(s["role"], s["after_heading"], s["state"]) for s in slots] == [
        ("hero", "", "ready"), ("section", SECTIONS[0], "ready"), ("section", SECTIONS[1], "ready")]
    assert all(s["placement_status"] == "ok" and s["asset"]["bytes"] == len(PNG) for s in slots)
    assert d["generation_meta"]["job_id"] == job["id"] and "AT MOST 3" in llm.calls[1]["user"]
    assert job["usage"]["images_requested"] == 3


async def test_hero_only_mode_makes_one_image_and_trims_extra_suggestions(async_client: AsyncClient, use_llm, use_images):
    llm = await setup(async_client, use_llm)
    imgs = use_images(PromptImages())
    job = await finish(async_client, (await run_job(async_client, "HERO_ONLY")).json()["id"])
    assert job["status"] == "SUCCEEDED" and len(imgs.prompts) == 1 and "AT MOST 1" in llm.calls[1]["user"]
    d = await get_draft(async_client, job["draft_id"])
    assert len(d["image_suggestions"]) == 1 and d["image_suggestions"][0]["role"] == "hero"
    assert [s["key"] for s in job["steps"]][-1] == "image_1"


async def test_text_only_mode_never_calls_the_image_provider_and_does_not_need_it(async_client: AsyncClient, use_llm):
    llm = await setup(async_client, use_llm)
    app.dependency_overrides[get_image_client] = lambda: (_ for _ in ()).throw(AssertionError("image client must not be built"))
    try:
        job = await finish(async_client, (await run_job(async_client, "TEXT_ONLY")).json()["id"])
    finally:
        app.dependency_overrides.pop(get_image_client, None)
    assert job["status"] == "SUCCEEDED" and job["max_images"] == 0 and "empty list" in llm.calls[1]["user"]
    assert (await get_draft(async_client, job["draft_id"]))["image_suggestions"] == []
    assert all(not s["key"].startswith("image_") for s in job["steps"])


async def test_three_images_is_a_hard_maximum_even_if_the_model_or_settings_ask_for_more(async_client: AsyncClient, use_llm, use_images, monkeypatch):
    monkeypatch.setattr(settings, "BLOG_MAX_IMAGES_PER_JOB", 10)
    many = [{"placement": f"p{i}", "alt_text": "a", "prompt": f"concept number {i}", "role": "hero" if i == 0 else "section",
             "after_heading": SECTIONS[i % 3]} for i in range(6)]
    await setup(async_client, use_llm, article=rich_article(many))
    imgs = use_images(PromptImages())
    job = await finish(async_client, (await run_job(async_client)).json()["id"])
    assert len(imgs.prompts) == 3 and job["max_images"] == 3
    d = await get_draft(async_client, job["draft_id"])
    assert len(d["image_suggestions"]) == 3
    # a fourth concept can be added but can never be GENERATED while three images exist
    add = await async_client.post(f"{BLOG}/drafts/{d['id']}/images", json={"prompt": "a fourth idea here", "role": "section"}, headers=WRITER)
    assert add.status_code == 201
    over = await async_client.post(f"{BLOG}/drafts/{d['id']}/images/3/generate", json={}, headers=WRITER)
    assert over.status_code == 409 and over.json()["code"] == "IMAGE_LIMIT_REACHED" and len(imgs.prompts) == 3


async def test_fewer_images_than_the_maximum_is_fine(async_client: AsyncClient, use_llm, use_images):
    await setup(async_client, use_llm, article=rich_article([{"prompt": "only a hero concept", "role": "hero", "alt_text": "x"}]))
    imgs = use_images(PromptImages())
    job = await finish(async_client, (await run_job(async_client)).json()["id"])
    assert job["status"] == "SUCCEEDED" and len(imgs.prompts) == 1
    assert [s["status"] for s in job["steps"]][-3:] == ["done", "skipped", "skipped"]


# ================================================================== failures: article is never lost
async def test_a_failed_image_keeps_the_article_and_the_other_images_and_only_that_image_is_retried(async_client: AsyncClient, use_llm, use_images):
    await setup(async_client, use_llm)
    imgs = use_images(PromptImages(fail={"reports merging": ImageRejectedError("declined")}))
    job = await finish(async_client, (await run_job(async_client)).json()["id"])
    assert job["status"] == "PARTIAL" and job["error_code"] == "IMAGE_REJECTED" and job["draft_id"]
    by_state = {i["index"]: i["state"] for i in job["images"]}
    assert by_state == {0: "ready", 1: "failed", 2: "ready"}
    d = await get_draft(async_client, job["draft_id"])
    assert d["body_markdown"].startswith("# One dashboard") and d["status"] == "DRAFT"
    keys_before = [s.get("asset", {}).get("key") for s in d["image_suggestions"]]
    calls_before = len(imgs.prompts)
    imgs.fail.clear()                                                                  # the user edits nothing, just retries that image
    r = await async_client.post(f"{BLOG}/drafts/{d['id']}/images/1/generate", json={}, headers=WRITER)
    assert r.status_code == 200 and len(imgs.prompts) == calls_before + 1
    after = r.json()["image_suggestions"]
    assert [s["state"] for s in after] == ["ready"] * 3 and after[0]["asset"]["key"] == keys_before[0] and after[2]["asset"]["key"] == keys_before[2]


async def test_a_timeout_is_recorded_as_uncertain_and_is_never_retried_automatically(async_client: AsyncClient, use_llm, use_images):
    await setup(async_client, use_llm)
    imgs = use_images(PromptImages(fail={"a team deciding": ImageTimeoutError("slow")}))
    job = await finish(async_client, (await run_job(async_client)).json()["id"])
    assert job["status"] == "PARTIAL" and {i["index"]: i["state"] for i in job["images"]}[2] == "uncertain"
    assert [i for i in job["images"] if i["index"] == 2][0]["uncertain"] is True
    assert sum("a team deciding" in p for p in imgs.prompts) == 1                      # exactly one (possibly billed) attempt
    await asyncio.sleep(0.05)
    await get_job_runner().wait_idle()
    assert sum("a team deciding" in p for p in imgs.prompts) == 1


async def test_a_provider_error_fails_that_image_only(async_client: AsyncClient, use_llm, use_images):
    await setup(async_client, use_llm)
    use_images(PromptImages(fail={"a clean dashboard": ImageProviderError("boom")}))
    job = await finish(async_client, (await run_job(async_client)).json()["id"])
    assert job["status"] == "PARTIAL" and job["error_code"] == "IMAGE_PROVIDER_ERROR"
    assert {i["index"]: i["state"] for i in job["images"]} == {0: "failed", 1: "ready", 2: "ready"}


async def test_writing_failure_fails_the_job_without_an_article_or_any_image_call(async_client: AsyncClient, use_llm, use_images):
    from app.core.exceptions import LLMTimeoutError
    await approved_constitution(async_client)
    good_doc()
    use_llm(FakeLLM(outputs=[LLMTimeoutError("too slow")]))
    imgs = use_images(PromptImages())
    job = await finish(async_client, (await run_job(async_client)).json()["id"])
    assert job["status"] == "FAILED" and job["error_code"] == "LLM_TIMEOUT" and job["draft_id"] is None and imgs.prompts == []
    assert (await async_client.get(f"{BLOG}/drafts", headers=JUDGE)).json() == []


async def test_job_budget_stops_a_job_that_makes_too_many_writing_calls(async_client: AsyncClient, use_llm, use_images):
    await approved_constitution(async_client)
    good_doc()
    use_llm(BudgetLLM(calls=99, article=rich_article()))
    imgs = use_images(PromptImages())
    job = await finish(async_client, (await run_job(async_client)).json()["id"])
    assert job["status"] == "FAILED" and job["error_code"] == "JOB_BUDGET_EXCEEDED" and imgs.prompts == []


# ================================================================== fail fast, before anything is spent
async def test_preflight_failures_create_no_job_and_spend_nothing(async_client: AsyncClient, use_llm, use_images):
    llm = use_llm(FakeLLM())
    good_doc()
    r = await run_job(async_client)                                                    # no approved constitution
    assert r.status_code == 404 and r.json()["code"] == "NO_APPROVED_CONSTITUTION"
    await approved_constitution(async_client)
    r = await run_job(async_client, topic="Quantum llama grooming", audience="Alpacas", brief="Nothing in the evidence matches this.")
    assert r.status_code == 422 and r.json()["code"] == "INSUFFICIENT_EVIDENCE"
    app.dependency_overrides[get_image_client] = lambda: (_ for _ in ()).throw(ImageProviderError("no key"))
    try:
        r = await run_job(async_client, "FULL")
        assert r.status_code == 502 or r.status_code == 503, r.text
        ok = await run_job(async_client, "TEXT_ONLY")                                  # text-only does not need the image provider
        assert ok.status_code == 202
    finally:
        app.dependency_overrides.pop(get_image_client, None)
    await get_job_runner().wait_idle()
    async with AsyncSessionLocal() as s:
        assert len((await s.execute(select(BlogGenerationJob.id))).all()) == 1
    assert len(llm.calls) == 2                                                         # only the one text-only job ran


async def test_only_editors_can_start_jobs(async_client: AsyncClient, use_llm):
    await setup(async_client, use_llm)
    assert (await run_job(async_client, headers=JUDGE)).status_code == 403
    assert (await async_client.post(f"{BLOG}/jobs", json={**REQUEST})).status_code == 401


# ================================================================== duplicates and idempotency
async def test_idempotency_key_replays_the_same_job_and_pays_once(async_client: AsyncClient, use_llm, use_images):
    llm = await setup(async_client, use_llm)
    imgs = use_images(PromptImages())
    a = await run_job(async_client, key="k-1")
    b = await run_job(async_client, key="k-1")
    assert a.status_code == 202 and b.status_code == 200 and a.json()["id"] == b.json()["id"] and b.json()["reused"] is True
    other = await run_job(async_client, key="k-1", topic="A completely different topic here")
    assert other.status_code == 409
    await finish(async_client, a.json()["id"])
    again = await run_job(async_client, key="k-1")                                     # replay after completion: same job, still no new spend
    assert again.json()["id"] == a.json()["id"] and len(llm.calls) == 2 and len(imgs.prompts) == 3


async def test_a_double_submit_without_a_key_returns_the_running_job(async_client: AsyncClient, use_llm, use_images):
    llm = await setup(async_client, use_llm)
    use_images(PromptImages())
    a, b = await asyncio.gather(run_job(async_client), run_job(async_client))
    ids = {a.json()["id"], b.json()["id"]}
    assert len(ids) == 1 and sorted([a.status_code, b.status_code]) == [200, 202]
    await finish(async_client, ids.pop())
    assert len(llm.calls) == 2


async def test_resubmitting_a_just_finished_request_points_to_the_existing_draft(async_client: AsyncClient, use_llm, use_images):
    await setup(async_client, use_llm)
    use_images(PromptImages())
    job = await finish(async_client, (await run_job(async_client)).json()["id"])
    r = await run_job(async_client)
    assert r.status_code == 409 and r.json()["code"] == "DUPLICATE_REQUEST" and r.json()["details"]["existing_draft_id"] == job["draft_id"]


async def test_two_different_users_can_run_the_same_request(async_client: AsyncClient, use_llm, use_images):
    await setup(async_client, use_llm, outputs=[default_outline(), rich_article(), default_outline(), rich_article()])
    use_images(PromptImages())
    a = await run_job(async_client)
    b = await run_job(async_client, headers=WRITER2)
    assert a.json()["id"] != b.json()["id"]
    await get_job_runner().wait_idle()


# ================================================================== ownership and cancellation
async def test_job_access_owner_or_reviewer_only_and_cancel_owner_only(async_client: AsyncClient, use_llm, use_images):
    await setup(async_client, use_llm)
    use_images(PromptImages())
    job = await finish(async_client, (await run_job(async_client)).json()["id"])
    assert (await async_client.get(f"{BLOG}/jobs/{job['id']}", headers=WRITER2)).status_code == 403
    assert (await async_client.get(f"{BLOG}/jobs/{job['id']}", headers=JUDGE)).status_code == 200
    assert (await async_client.post(f"{BLOG}/jobs/{job['id']}/cancel", headers=WRITER2)).status_code == 403
    assert (await async_client.post(f"{BLOG}/jobs/{job['id']}/cancel", headers=WRITER)).status_code == 409     # already finished
    assert [j["id"] for j in (await async_client.get(f"{BLOG}/jobs", headers=WRITER)).json()] == [job["id"]]
    assert (await async_client.get(f"{BLOG}/jobs", headers=WRITER2)).json() == []


async def test_cancel_during_writing_stops_before_the_article_and_before_any_image(async_client: AsyncClient, use_llm, use_images):
    await approved_constitution(async_client)
    good_doc()
    gate = asyncio.Event()

    class SlowLLM(FakeLLM):
        async def complete_json(self, *a, **k):
            await gate.wait()
            return await super().complete_json(*a, **k)

    use_llm(SlowLLM(article=rich_article()))
    imgs = use_images(PromptImages())
    jid = (await run_job(async_client)).json()["id"]
    for _ in range(100):                                                               # wait until the job is really running
        if (await async_client.get(f"{BLOG}/jobs/{jid}", headers=WRITER)).json()["status"] == "RUNNING":
            break
        await asyncio.sleep(0.02)
    c = await async_client.post(f"{BLOG}/jobs/{jid}/cancel", headers=WRITER)
    assert c.status_code == 200 and c.json()["cancel_requested"] is True
    gate.set()
    job = await finish(async_client, jid)
    assert job["status"] == "CANCELLED" and job["draft_id"] is None and imgs.prompts == []
    assert (await async_client.get(f"{BLOG}/drafts", headers=JUDGE)).json() == []


# ================================================================== refresh and reopening never spend
async def test_reading_jobs_and_drafts_never_triggers_generation(async_client: AsyncClient, use_llm, use_images):
    llm = await setup(async_client, use_llm, article=rich_article([{"prompt": "only a hero concept", "role": "hero", "alt_text": "x"}]))
    imgs = use_images(PromptImages(fail={"hero": ImageProviderError("x")}))
    job = await finish(async_client, (await run_job(async_client)).json()["id"])
    assert job["status"] == "PARTIAL"
    for _ in range(3):                                                                 # "page refresh" x3
        await async_client.get(f"{BLOG}/jobs/{job['id']}", headers=WRITER)
        await async_client.get(f"{BLOG}/drafts/{job['draft_id']}", headers=WRITER)
        await async_client.get(f"{BLOG}/jobs?active=true", headers=WRITER)
    await get_job_runner().wait_idle()
    assert len(imgs.prompts) == 1 and len(llm.calls) == 2


# ================================================================== concurrency on one slot
async def test_two_simultaneous_generate_clicks_pay_for_one_image(async_client: AsyncClient, use_llm, use_images):
    await setup(async_client, use_llm)
    use_images(PromptImages())
    job = await finish(async_client, (await run_job(async_client, "TEXT_ONLY")).json()["id"])
    did = job["draft_id"]
    await async_client.post(f"{BLOG}/drafts/{did}/images", json={"prompt": "a manual concept", "role": "hero"}, headers=WRITER)
    gate = asyncio.Event()
    imgs = use_images(PromptImages(gate=gate))
    first = asyncio.ensure_future(async_client.post(f"{BLOG}/drafts/{did}/images/0/generate", json={}, headers=WRITER))
    for _ in range(100):
        if imgs.prompts:
            break
        await asyncio.sleep(0.02)
    d = await get_draft(async_client, did)
    assert d["image_suggestions"][0]["state"] == "generating"                          # persisted BEFORE the provider answers
    second = await async_client.post(f"{BLOG}/drafts/{did}/images/0/generate", json={}, headers=WRITER)
    assert second.status_code == 409 and second.json()["code"] == "IMAGE_ALREADY_GENERATING"
    rewrite = await async_client.post(f"{BLOG}/drafts/{did}/regenerate", json={"feedback": "make it shorter please"}, headers=WRITER)
    assert rewrite.status_code == 409
    gate.set()
    assert (await first).status_code == 200 and len(imgs.prompts) == 1


# ================================================================== restart recovery (never a blind retry)
def _job(**kw) -> BlogGenerationJob:
    base = dict(created_by="wanda", scope_key="corporate", visual_mode="FULL", request=dict(REQUEST), request_fingerprint="f" * 64,
                steps=[{"key": "write", "status": "running"}, {"key": "image_1", "status": "pending"}], usage={}, attempts=1)
    base.update(kw)
    return BlogGenerationJob(**base)


async def test_recovery_after_restart_before_the_article_fails_without_retrying(db_session):
    old = datetime.now(timezone.utc) - timedelta(hours=1)
    db_session.add(_job(status="RUNNING", lease_owner="p-dead", heartbeat_at=old))
    await db_session.commit()
    queued = await recover_jobs(AsyncSessionLocal, PROCESS_ID, startup=True)
    assert queued == []
    async with AsyncSessionLocal() as s:
        j = (await s.execute(select(BlogGenerationJob))).scalar_one()
    assert j.status == "FAILED" and j.error_code == "INTERRUPTED_BEFORE_ARTICLE" and j.finished_at is not None
    assert j.steps[0]["status"] == "failed"


async def test_recovery_after_restart_with_a_saved_article_keeps_it_and_marks_in_flight_images_uncertain(async_client: AsyncClient, use_llm, use_images, db_session):
    await setup(async_client, use_llm)
    use_images(PromptImages())
    job = await finish(async_client, (await run_job(async_client)).json()["id"])
    did = job["draft_id"]
    async with AsyncSessionLocal() as s:                                               # simulate a crash: job RUNNING, one image mid-call
        j = (await s.execute(select(BlogGenerationJob))).scalar_one()
        d = (await s.execute(select(BlogDraft))).scalar_one()
        slots = list(d.image_suggestions)
        slots[1] = {**slots[1], "state": "generating", "owner": "p-dead", "generating_since": datetime.now(timezone.utc).isoformat()}
        slots[1].pop("asset", None)
        d.image_suggestions = slots
        j.status, j.lease_owner, j.draft_id, j.finished_at = "RUNNING", "p-dead", None, None
        j.heartbeat_at = datetime.now(timezone.utc) - timedelta(hours=1)
        await s.commit()
    await recover_jobs(AsyncSessionLocal, PROCESS_ID, startup=True)
    out = await finish(async_client, job["id"])
    assert out["status"] == "PARTIAL" and out["error_code"] == "INTERRUPTED" and out["draft_id"] == did
    assert {i["index"]: i["state"] for i in out["images"]}[1] == "uncertain"
    imgs = use_images(PromptImages())
    await get_job_runner().wait_idle()
    assert imgs.prompts == []                                                          # recovery never calls the provider


async def test_recovery_redispatches_only_jobs_that_never_started(db_session):
    db_session.add(_job(status="QUEUED", request_fingerprint="a" * 64, steps=[]))
    await db_session.commit()
    ids = await recover_jobs(AsyncSessionLocal, PROCESS_ID, startup=True)
    assert len(ids) == 1


async def test_a_live_job_with_a_fresh_heartbeat_is_not_touched_by_the_periodic_sweep(db_session):
    db_session.add(_job(status="RUNNING", lease_owner="p-other", heartbeat_at=datetime.now(timezone.utc)))
    await db_session.commit()
    await recover_jobs(AsyncSessionLocal, PROCESS_ID, startup=False)
    async with AsyncSessionLocal() as s:
        assert (await s.execute(select(BlogGenerationJob))).scalar_one().status == "RUNNING"


async def test_interrupted_image_calls_are_swept_to_uncertain_not_retried(async_client: AsyncClient, use_llm, use_images):
    await setup(async_client, use_llm)
    imgs = use_images(PromptImages())
    job = await finish(async_client, (await run_job(async_client, "HERO_ONLY")).json()["id"])
    async with AsyncSessionLocal() as s:
        d = (await s.execute(select(BlogDraft))).scalar_one()
        d.image_suggestions = [{**d.image_suggestions[0], "state": "generating", "owner": "p-dead", "generating_since": datetime.now(timezone.utc).isoformat()}]
        await s.commit()
    # lease semantics: a FRESH slot of a process that is still heartbeating is left alone; once that owner is known to be dead it is swept
    assert await sweep_interrupted(AsyncSessionLocal, startup=True) == 0
    assert await sweep_interrupted(AsyncSessionLocal, dead_owners={"p-dead"}) == 1
    d = await get_draft(async_client, job["draft_id"])
    assert d["image_suggestions"][0]["state"] == "uncertain" and d["image_suggestions"][0]["error_code"] == "INTERRUPTED"
    assert len(imgs.prompts) == 1


# ================================================================== governance is unchanged
async def test_review_rules_still_apply_to_job_drafts(async_client: AsyncClient, use_llm, use_images):
    await setup(async_client, use_llm)
    use_images(PromptImages())
    job = await finish(async_client, (await run_job(async_client)).json()["id"])
    did = job["draft_id"]
    own = await async_client.post(f"{BLOG}/drafts/{did}/review", json={"decision": "APPROVE", "comment": "fine"}, headers={**WRITER, "X-Dev-Roles": "content_editor,content_reviewer"})
    assert own.status_code == 403 and own.json()["code"] == "SEPARATION_OF_DUTIES"
    ok = await async_client.post(f"{BLOG}/drafts/{did}/review", json={"decision": "APPROVE", "comment": "good"}, headers=JUDGE)
    assert ok.status_code == 200 and ok.json()["status"] == "APPROVED"
    late = await async_client.post(f"{BLOG}/drafts/{did}/images/0/generate", json={}, headers=WRITER)
    assert late.status_code == 409                                                     # approved drafts cannot be given images
