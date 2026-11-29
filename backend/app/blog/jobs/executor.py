"""The business workflow for ONE generation job. It knows nothing about scheduling (see runner.py), so a Celery task can
call ``JobExecutor.run(job_id)`` unchanged.

Order is fixed and every transition is persisted on the job row (that is what the UI shows):
  claim -> retrieve -> outline -> write -> validate -> SAVE THE ARTICLE -> images (bounded concurrency) -> final status.
The article is committed before any image is requested, so an image failure can never lose it. Cancellation and budgets are
checked between steps; an in-flight provider call is never aborted (its result is kept if it succeeds)."""
import asyncio
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.blog_writer import BlogWriterAgent
from app.blog import image_slots
from app.blog.image_service import PROCESS_ID, generate_slot
from app.core.auth import Principal, Role
from app.core.config import settings
from app.core.exceptions import EvolutyzBaseException
from app.core.logging import logger
from app.llm.client import LLMClient
from app.llm.images import ImageClient
from app.models.blog import BlogDraft
from app.models.blog_job import BlogGenerationJob, JobStatus
from app.schemas.blog import BlogDraftCreate

SessionFactory = Callable[[], AsyncSession]


class JobCancelled(Exception):
    pass


class JobBudgetExceeded(EvolutyzBaseException):
    status_code = 422
    code = "JOB_BUDGET_EXCEEDED"


def _now() -> datetime:
    return datetime.now(timezone.utc)


class JobExecutor:
    def __init__(self, session_factory: SessionFactory, llm_factory: Callable[[], LLMClient],
                 image_factory: Callable[[], ImageClient], process_id: str = PROCESS_ID) -> None:
        self.sf, self.llm_factory, self.image_factory, self.pid = session_factory, llm_factory, image_factory, process_id

    # ---------------------------------------------------------------- persistence helpers
    async def _claim(self, job_id: uuid.UUID) -> bool:
        async with self.sf() as s:
            res = await s.execute(update(BlogGenerationJob).where(
                BlogGenerationJob.id == job_id, BlogGenerationJob.status == JobStatus.QUEUED.value, BlogGenerationJob.cancel_requested.is_(False))
                .values(status=JobStatus.RUNNING.value, lease_owner=self.pid, heartbeat_at=_now(), started_at=_now(),
                        attempts=BlogGenerationJob.attempts + 1).returning(BlogGenerationJob.id))
            ok = res.first() is not None
            await s.commit()
            return ok

    async def _job(self, s: AsyncSession, job_id: uuid.UUID, lock: bool = False) -> BlogGenerationJob:
        stmt = select(BlogGenerationJob).where(BlogGenerationJob.id == job_id)
        return (await s.execute(stmt.with_for_update() if lock else stmt)).scalar_one()

    async def _set_step(self, job_id: uuid.UUID, key: str, status: str, error: Optional[str] = None) -> bool:
        """Returns True when cancellation has been requested (checked at every step boundary)."""
        async with self.sf() as s:
            job = await self._job(s, job_id, lock=True)
            steps = [dict(x) for x in job.steps]
            for st in steps:
                if st["key"] == key:
                    st["status"] = status
                    if status == "running":
                        st["started_at"] = _now().isoformat()
                    if status in ("done", "failed", "skipped"):
                        st["finished_at"] = _now().isoformat()
                    if error:
                        st["error_code"] = error
            job.steps, job.heartbeat_at = steps, _now()
            cancelled = job.cancel_requested
            await s.commit()
            return cancelled

    async def _finish(self, job_id: uuid.UUID, status: JobStatus, *, error_code: Optional[str] = None, message: Optional[str] = None,
                      draft_id: Optional[uuid.UUID] = None, usage: Optional[Dict[str, Any]] = None) -> None:
        async with self.sf() as s:
            job = await self._job(s, job_id, lock=True)
            job.status, job.finished_at = status.value, _now()
            job.error_code, job.error_message = error_code, (message or None)
            if draft_id:
                job.draft_id = draft_id
            if usage is not None:
                job.usage = usage
            job.steps = [{**st, "status": "skipped"} if st["status"] in ("pending", "running") and status in (JobStatus.CANCELLED, JobStatus.FAILED)
                         else st for st in job.steps]
            await s.commit()

    async def _heartbeat(self, job_id: uuid.UUID) -> None:
        while True:
            await asyncio.sleep(max(1.0, float(settings.BLOG_JOB_HEARTBEAT_SECONDS)))
            async with self.sf() as s:
                await s.execute(update(BlogGenerationJob).where(BlogGenerationJob.id == job_id, BlogGenerationJob.status == JobStatus.RUNNING.value)
                                .values(heartbeat_at=_now()))
                await s.commit()

    # ---------------------------------------------------------------- the workflow
    async def run(self, job_id: uuid.UUID) -> None:
        if not await self._claim(job_id):
            return                                               # already claimed / finished / cancelled: idempotent no-op
        hb = asyncio.create_task(self._heartbeat(job_id))
        try:
            await self._run(job_id)
        except asyncio.CancelledError:                           # process shutting down: leave the lease; recovery decides next start
            raise
        except Exception as exc:                                 # never leave a job RUNNING because of a bug
            logger.exception(f"[blog-job] {job_id} crashed: {exc.__class__.__name__}")
            await self._finish(job_id, JobStatus.FAILED, error_code="INTERNAL_ERROR", message="Something went wrong while writing. Nothing was published.")
        finally:
            hb.cancel()

    async def _run(self, job_id: uuid.UUID) -> None:
        async with self.sf() as s:
            job = await self._job(s, job_id)
            req, mode, owner = dict(job.request), job.visual_mode, job.created_by
        budget = image_slots.mode_budget(mode)
        try:
            llm = self.llm_factory()
        except EvolutyzBaseException as exc:
            await self._finish(job_id, JobStatus.FAILED, error_code=exc.code, message=exc.message)
            return

        def guard(model: Any) -> None:
            u = getattr(getattr(model, "usage", None), "to_dict", lambda: {})()
            if int(u.get("calls", 0)) > settings.BLOG_JOB_MAX_TEXT_CALLS or int(u.get("input_tokens", 0)) + int(u.get("output_tokens", 0)) > settings.BLOG_JOB_MAX_TOTAL_TOKENS:
                raise JobBudgetExceeded("This job reached its writing budget and was stopped.", {"usage": u})

        current = {"key": None}

        async def on_stage(key: str, status: str) -> None:
            current["key"] = key
            if await self._set_step(job_id, key, status) and status == "running":
                raise JobCancelled()

        draft: Optional[BlogDraft] = None
        usage: Dict[str, Any] = {}
        try:
            async with self.sf() as s:
                agent = BlogWriterAgent(s, llm, on_stage=on_stage, guard=guard)
                principal = Principal(user_id=owner, roles=frozenset({Role.CONTENT_EDITOR}))
                draft = await agent.create_draft(BlogDraftCreate(**{k: req[k] for k in ("topic", "audience", "brief", "scope")}), principal,
                                                 image_budget=budget, extra_meta={"job_id": str(job_id), "visual_mode": mode})
                usage = getattr(getattr(llm, "usage", None), "to_dict", lambda: {})()
                draft_id = draft.id
        except JobCancelled:
            await self._finish(job_id, JobStatus.CANCELLED, usage=getattr(getattr(llm, "usage", None), "to_dict", lambda: {})())
            return
        except EvolutyzBaseException as exc:
            if current["key"]:
                await self._set_step(job_id, current["key"], "failed", exc.code)
            await self._finish(job_id, JobStatus.FAILED, error_code=exc.code, message=exc.message,
                               usage=getattr(getattr(llm, "usage", None), "to_dict", lambda: {})())
            return

        # the article is saved: from here on nothing may undo it
        async with self.sf() as s:
            job = await self._job(s, job_id, lock=True)
            job.draft_id, job.usage = draft_id, usage
            await s.commit()
        if budget == 0:
            await self._finish(job_id, JobStatus.SUCCEEDED, draft_id=draft_id, usage=usage)
            return
        await self._images(job_id, draft_id, owner, budget, usage)

    async def _images(self, job_id: uuid.UUID, draft_id: uuid.UUID, owner: str, budget: int, usage: Dict[str, Any]) -> None:
        async with self.sf() as s:
            d = (await s.execute(select(BlogDraft).where(BlogDraft.id == draft_id))).scalar_one()
            slots = image_slots.upgrade_all(list(d.image_suggestions or []))
        planned = min(budget, len(slots))
        for k in range(planned, budget):                         # the model chose fewer images than the maximum: that is fine
            await self._set_step(job_id, f"image_{k + 1}", "skipped")
        failed: List[str] = []
        cancelled = {"v": False}
        try:
            images = self.image_factory()
        except EvolutyzBaseException as exc:
            for k in range(planned):
                await self._set_step(job_id, f"image_{k + 1}", "failed", exc.code)
            await self._finish(job_id, JobStatus.PARTIAL, error_code=exc.code, message=exc.message, draft_id=draft_id, usage=usage)
            return
        sem = asyncio.Semaphore(max(1, int(settings.BLOG_IMAGE_CONCURRENCY)))

        async def one(k: int) -> None:
            async with sem:
                if cancelled["v"] or await self._cancel_requested(job_id):
                    cancelled["v"] = True
                    await self._set_step(job_id, f"image_{k + 1}", "skipped")
                    return
                await self._set_step(job_id, f"image_{k + 1}", "running")
                try:
                    await generate_slot(draft_id, k, owner, None, images, self.sf)
                    await self._set_step(job_id, f"image_{k + 1}", "done")
                except asyncio.CancelledError:
                    raise
                except EvolutyzBaseException as exc:
                    failed.append(exc.code)
                    await self._set_step(job_id, f"image_{k + 1}", "failed", exc.code)
                except Exception:
                    failed.append("IMAGE_UNKNOWN_ERROR")
                    await self._set_step(job_id, f"image_{k + 1}", "failed", "IMAGE_UNKNOWN_ERROR")

        await asyncio.gather(*[one(k) for k in range(planned)])
        usage = {**usage, "images_requested": planned}
        if cancelled["v"]:
            await self._finish(job_id, JobStatus.CANCELLED, draft_id=draft_id, usage=usage)
        elif failed:
            await self._finish(job_id, JobStatus.PARTIAL, error_code=failed[0], message="The article was saved. Some images could not be created.",
                               draft_id=draft_id, usage=usage)
        else:
            await self._finish(job_id, JobStatus.SUCCEEDED, draft_id=draft_id, usage=usage)

    async def _cancel_requested(self, job_id: uuid.UUID) -> bool:
        async with self.sf() as s:
            return bool((await s.execute(select(BlogGenerationJob.cancel_requested).where(BlogGenerationJob.id == job_id))).scalar_one())
