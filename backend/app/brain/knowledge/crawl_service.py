"""Crawl management: start crawls, inspect jobs/pages/conflicts, re-ingest pages (API side, async).

The crawl itself runs in the Celery worker (app.brain.crawler.engine). Here we only validate that a
crawl is PERMITTED, create the job, and enqueue it.
"""
import uuid
from datetime import datetime, timezone
from typing import List, Optional
from urllib.parse import urlsplit

from fastapi.concurrency import run_in_threadpool
from sqlalchemy import and_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import Principal
from app.core.config import settings
from app.core.exceptions import ConflictError, CrawlNotPermittedError, DomainValidationError, NotFoundError
from app.core.logging import logger
from app.brain.crawler import recovery
from app.brain.crawler.queue import enqueue_crawl_job, enqueue_page_reingest
from app.brain.crawler.url_policy import (
    UrlNotAllowed, exclusion_reason, is_restricted_domain, same_site, validate_url_syntax,
)
from app.brain.knowledge.service import KnowledgeService
from app.models.crawl import ClaimConflict, CrawlJob, CrawlJobStatus, WebPage, WebPageRevision
from app.models.knowledge import ApprovalStatus, CrawlPolicy, CrawlStatus, KnowledgeSource
from app.schemas.knowledge import CrawlConfig, CrawlRequest


def _now() -> datetime:
    return datetime.now(timezone.utc)


class CrawlService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.knowledge = KnowledgeService(session)

    # ------------------------------------------------------------------ permission + options
    @staticmethod
    def _assert_crawlable(src: KnowledgeSource) -> None:
        if not src.source_url or not src.domain:
            raise CrawlNotPermittedError("This source has no URL to crawl.", {"code": "NO_URL", "id": str(src.id)})
        if src.crawl_policy != CrawlPolicy.AUTO.value or is_restricted_domain(src.domain):
            raise CrawlNotPermittedError(
                "This source is approved-access-only (login-walled platform) and is never fetched automatically.",
                {"code": "APPROVED_ACCESS_ONLY", "domain": src.domain})
        if src.approval_status != ApprovalStatus.APPROVED.value:
            raise CrawlNotPermittedError(
                "Only domains approved through the source registry can be crawled; approve the source first.",
                {"code": "SOURCE_NOT_APPROVED", "approval_status": src.approval_status})

    @staticmethod
    def resolve_options(src: KnowledgeSource, req: Optional[CrawlRequest]) -> dict:
        base = CrawlConfig(**(src.crawl_config or {})).model_dump(mode="json")
        if req is not None:
            for key in ("seed_urls", "max_depth", "max_pages", "allowed_paths", "excluded_paths"):
                value = getattr(req, key)
                if value is not None:
                    base[key] = value
        base["max_depth"] = min(base["max_depth"], settings.CRAWL_HARD_MAX_DEPTH)
        base["max_pages"] = min(base["max_pages"], settings.CRAWL_HARD_MAX_PAGES)
        base["max_duration_seconds"] = settings.CRAWL_MAX_DURATION_SECONDS
        if not base["seed_urls"]:
            base["seed_urls"] = [src.source_url]
        offenders = []
        for url in base["seed_urls"] + base["feed_urls"]:
            try:
                validate_url_syntax(url)
                if not same_site(url, src.domain):
                    offenders.append(url)
            except UrlNotAllowed:
                offenders.append(url)
        if offenders:
            raise DomainValidationError(
                "Seed URLs must be public http(s) URLs on the source's own approved domain.",
                {"domain": src.domain, "rejected": offenders[:5]})
        # Same rule the engine applies: custom excluded_paths restrict seeds too (built-in heuristics do not).
        excluded = [{"url": u, "reason": r} for u in base["seed_urls"]
                    if (r := exclusion_reason(u, base["excluded_paths"], base["allowed_paths"], is_seed=True))]
        if excluded:
            raise DomainValidationError(
                "Some seed URLs match the source's excluded_paths; remove them or change the exclusions.",
                {"excluded_seeds": excluded[:5]})
        return base

    # ------------------------------------------------------------------ crawl jobs
    async def start_crawl(self, source_id: uuid.UUID, p: Principal, req: Optional[CrawlRequest] = None) -> CrawlJob:
        src = await self.knowledge.get_source(source_id, p)
        self._assert_crawlable(src)
        options = self.resolve_options(src, req)
        active = (await self.session.execute(select(CrawlJob).where(
            CrawlJob.source_id == src.id, CrawlJob.status.in_(list(recovery.ACTIVE))))).scalar_one_or_none()
        if active is not None:
            # A healthy active crawl blocks a new one. A STALE one (dead worker / lost message) is abandoned
            # atomically first, so the source is never locked out; the new job then takes its place.
            abandoned = (await self.session.execute(recovery.fail_statement(
                active.id, recovery.stale_clause(), "STALE_ABANDONED",
                "Abandoned: the job had no heartbeat; replaced by a new crawl.",
                recovery.make_event("ABANDONED_STALE", p.user_id, replaced_by="new crawl request")))).first()
            if abandoned is None:
                raise ConflictError("A crawl is already queued or running for this source.",
                                    {"code": "CRAWL_ALREADY_ACTIVE", "job_id": str(active.id)})
            logger.warning(f"[crawler] abandoned stale crawl job {active.id} for source {src.id}")
        job = CrawlJob(source_id=src.id, status=CrawlJobStatus.QUEUED.value, options=options, stats={},
                       created_by=p.user_id, max_attempts=settings.CRAWL_MAX_ATTEMPTS, events=[])
        self.session.add(job)
        src.crawl_status = CrawlStatus.QUEUED.value
        try:
            await self.session.commit()
        except IntegrityError:   # lost a race against another request
            await self.session.rollback()
            raise ConflictError("A crawl is already queued or running for this source.",
                                {"code": "CRAWL_ALREADY_ACTIVE"})
        try:
            job.celery_task_id = await run_in_threadpool(enqueue_crawl_job, job.id)
        except Exception as exc:
            logger.error(f"[crawler] could not enqueue crawl job {job.id}: {exc.__class__.__name__}")
            job.status, job.error_code, job.finished_at = CrawlJobStatus.FAILED.value, "QUEUE_UNAVAILABLE", _now()
            job.last_error = "The task queue is unavailable; retry the crawl job once it is back."
            job.events = [recovery.make_event("QUEUE_UNAVAILABLE", "system", reason=job.last_error)]
            src.crawl_status, src.crawl_error = CrawlStatus.FAILED.value, job.last_error
        await self.session.commit()
        await self.session.refresh(job)
        return job

    async def retry_crawl_job(self, job_id: uuid.UUID, p: Principal) -> CrawlJob:
        """Re-queue a FAILED or STALE crawl job (atomic). Healthy, running or finished jobs are refused.

        Eligibility, the attempt cap and the state change are ONE conditional UPDATE, so concurrent retries
        and the background sweeper cannot double-queue a job; the partial unique index keeps it to one active
        crawl per source. Retried crawls are idempotent: unchanged pages are skipped, pages upsert by URL and
        documents dedupe by content hash."""
        job = await self.get_crawl_job(job_id, p)
        src = await self.knowledge.get_source(job.source_id, p)
        self._assert_crawlable(src)   # permissions are re-checked: approval / approved-access-only still apply
        source_id, retry_id = src.id, job.id   # plain values: ORM objects are expired by a rollback
        require = and_(CrawlJob.status == CrawlJobStatus.FAILED.value) | recovery.stale_clause()
        event = recovery.make_event("RETRIED", p.user_id, previous_status=job.status, previous_error=job.error_code,
                                    attempt=job.attempts)
        try:
            row = (await self.session.execute(recovery.requeue_statement(job.id, require, event))).first()
            if row is not None:
                await self.session.execute(recovery.set_source_status(src.id, CrawlStatus.QUEUED))
            await self.session.commit()
        except IntegrityError:   # another crawl for this source is already active
            await self.session.rollback()
            raise ConflictError("Another crawl is already queued or running for this source.",
                                {"code": "CRAWL_ALREADY_ACTIVE", "source_id": str(source_id)})
        if row is None:
            await self.session.refresh(job)
            if job.status in recovery.ACTIVE and recovery.job_is_stale(job) and job.attempts >= job.max_attempts:
                # stale AND out of attempts: fail it for good (same as the sweeper) instead of calling it "healthy"
                await self.session.execute(recovery.fail_statement(
                    job.id, recovery.stale_clause(), "MAX_ATTEMPTS_EXCEEDED",
                    "The job went stale and has used all of its attempts.",
                    recovery.make_event("MAX_ATTEMPTS_EXCEEDED", p.user_id, reason="retry refused: attempts exhausted")))
                await self.session.execute(recovery.set_source_status(
                    src.id, CrawlStatus.FAILED, "Crawl abandoned after repeated stale attempts."))
                await self.session.commit()
                raise ConflictError("The maximum number of crawl attempts has been reached.",
                                    {"code": "CRAWL_RETRY_LIMIT", "attempts": job.attempts, "max_attempts": job.max_attempts})
            if job.status in recovery.ACTIVE:
                raise ConflictError("This crawl job is healthy (it has a recent heartbeat); it cannot be retried.",
                                    {"code": "CRAWL_JOB_ACTIVE", "status": job.status,
                                     "heartbeat_at": job.heartbeat_at.isoformat() if job.heartbeat_at else None})
            if job.status == CrawlJobStatus.FAILED.value and job.attempts >= job.max_attempts:
                raise ConflictError("The maximum number of crawl attempts has been reached.",
                                    {"code": "CRAWL_RETRY_LIMIT", "attempts": job.attempts, "max_attempts": job.max_attempts})
            raise ConflictError(f"A crawl job in status {job.status} cannot be retried; start a new crawl instead.",
                                {"code": "JOB_NOT_RETRYABLE", "status": job.status})
        try:
            task_id = await run_in_threadpool(enqueue_crawl_job, job.id)
            await self.session.execute(update(CrawlJob).where(
                CrawlJob.id == job.id, CrawlJob.status == CrawlJobStatus.QUEUED.value).values(celery_task_id=task_id))
        except Exception as exc:
            logger.error(f"[crawler] could not enqueue retried crawl job {job.id}: {exc.__class__.__name__}")
            msg = "The task queue is unavailable; retry the crawl job once it is back."
            await self.session.execute(recovery.fail_statement(
                job.id, CrawlJob.status == CrawlJobStatus.QUEUED.value, "QUEUE_UNAVAILABLE", msg,
                recovery.make_event("QUEUE_UNAVAILABLE", "system", reason=msg)))
            await self.session.execute(recovery.set_source_status(src.id, CrawlStatus.FAILED, msg))
        await self.session.commit()
        await self.session.refresh(job)
        return job

    async def get_crawl_job(self, job_id: uuid.UUID, p: Principal) -> CrawlJob:
        job = await self.session.get(CrawlJob, job_id)
        if job is None:
            raise NotFoundError("Crawl job not found.", {"id": str(job_id)})
        await self.knowledge.get_source(job.source_id, p)   # visibility / classification
        return job

    # ------------------------------------------------------------------ pages
    async def list_pages(self, source_id: uuid.UUID, p: Principal, status: Optional[str] = None,
                         limit: int = 50, offset: int = 0) -> List[WebPage]:
        await self.knowledge.get_source(source_id, p)
        stmt = select(WebPage).where(WebPage.source_id == source_id)
        if status:
            stmt = stmt.where(WebPage.status == status.upper())
        stmt = stmt.order_by(WebPage.first_discovered_at, WebPage.url).limit(limit).offset(offset)
        return list((await self.session.execute(stmt)).scalars().all())

    async def get_page(self, page_id: uuid.UUID, p: Principal):
        page = await self.session.get(WebPage, page_id)
        if page is None:
            raise NotFoundError("Page not found.", {"id": str(page_id)})
        src = await self.knowledge.get_source(page.source_id, p)
        revisions = (await self.session.execute(
            select(WebPageRevision).where(WebPageRevision.page_id == page.id)
            .order_by(WebPageRevision.revision_number.desc()))).scalars().all()
        return page, src, list(revisions)

    async def reingest_page(self, page_id: uuid.UUID, p: Principal, force: bool = False):
        page, src, _ = await self.get_page(page_id, p)
        self._assert_crawlable(src)
        try:
            task_id = await run_in_threadpool(enqueue_page_reingest, page.id, force)
            return page, task_id
        except Exception as exc:
            logger.error(f"[crawler] could not enqueue reingest {page.id}: {exc.__class__.__name__}")
            raise ConflictError("The task queue is unavailable; try again shortly.", {"code": "QUEUE_UNAVAILABLE"})

    # ------------------------------------------------------------------ conflicts
    async def list_conflicts(self, p: Principal, scope: Optional[str] = None, status: Optional[str] = None,
                             limit: int = 50, offset: int = 0, subject_type: Optional[str] = None) -> List[ClaimConflict]:
        stmt = select(ClaimConflict)
        if scope:
            stmt = stmt.where(ClaimConflict.scope_key == KnowledgeService._scope_key(scope))
        if status:
            stmt = stmt.where(ClaimConflict.status == status.upper())
        if subject_type:
            stmt = stmt.where(ClaimConflict.subject_type == subject_type.upper())
        stmt = stmt.order_by(ClaimConflict.detected_at.desc(), ClaimConflict.id).limit(limit).offset(offset)
        rows = list((await self.session.execute(stmt)).scalars().all())
        # RESTRICTED sources: hide occurrences that came from sources the caller cannot see
        visible = {str(s.id) for s in await self.knowledge.list_sources(p, limit=200)}
        for r in rows:
            r.occurrences = [o for o in r.occurrences if o.get("source_id") in visible]
        return [r for r in rows if r.occurrences]
