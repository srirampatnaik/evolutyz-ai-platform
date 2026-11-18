"""Crawl-job liveness and recovery (heartbeat + lease + fencing).

Model
* A worker CLAIMS a job atomically (QUEUED -> RUNNING) and receives a random ``lease_token``.
* While it runs it beats ``heartbeat_at`` (a background thread every CRAWL_HEARTBEAT_INTERVAL_SECONDS plus
  after every page). Every state write the worker makes is conditional on its lease token.
* A RUNNING job is STALE only when there has been no heartbeat for CRAWL_HEARTBEAT_TIMEOUT_SECONDS, so a
  legitimately long crawl that keeps beating is never mis-detected. A QUEUED job is stale when its queue
  message was probably lost (CRAWL_QUEUE_TIMEOUT_SECONDS).
* Recovery clears the lease (fencing out a zombie worker whose writes then affect 0 rows) and re-queues the
  job, or fails it once ``max_attempts`` is exhausted. Re-delivery is harmless because claiming is atomic.

All decisions are single conditional UPDATE statements evaluated with the DATABASE clock, so recovery and
manual retry are atomic and race-free across workers and API replicas. Every action appends an event.
"""
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional

from sqlalchemy import and_, bindparam, func, or_, select, update
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.logging import logger
from app.models.crawl import CrawlJob, CrawlJobStatus
from app.models.knowledge import CrawlStatus, KnowledgeSource

ACTIVE = (CrawlJobStatus.QUEUED.value, CrawlJobStatus.RUNNING.value)


def running_stale_clause():
    """RUNNING with no heartbeat for the timeout (falls back to started_at / queued_at for old rows)."""
    return and_(
        CrawlJob.status == CrawlJobStatus.RUNNING.value,
        func.coalesce(CrawlJob.heartbeat_at, CrawlJob.started_at, CrawlJob.queued_at)
        < func.now() - timedelta(seconds=settings.CRAWL_HEARTBEAT_TIMEOUT_SECONDS),
    )


def queued_stale_clause():
    return and_(CrawlJob.status == CrawlJobStatus.QUEUED.value,
                CrawlJob.queued_at < func.now() - timedelta(seconds=settings.CRAWL_QUEUE_TIMEOUT_SECONDS))


def stale_clause():
    return or_(running_stale_clause(), queued_stale_clause())


def job_is_stale(job: CrawlJob, now: Optional[datetime] = None) -> bool:
    """Python mirror of ``stale_clause`` for API responses (the SQL clause is authoritative for decisions)."""
    now = now or datetime.now(timezone.utc)
    if job.status == CrawlJobStatus.RUNNING.value:
        last = job.heartbeat_at or job.started_at or job.queued_at
        return last is not None and last < now - timedelta(seconds=settings.CRAWL_HEARTBEAT_TIMEOUT_SECONDS)
    if job.status == CrawlJobStatus.QUEUED.value:
        return job.queued_at < now - timedelta(seconds=settings.CRAWL_QUEUE_TIMEOUT_SECONDS)
    return False


def make_event(kind: str, by: str, **extra: Any) -> Dict[str, Any]:
    return {"at": datetime.now(timezone.utc).isoformat(), "type": kind, "by": by, **extra}


def append_event(event: Dict[str, Any]):
    """SQL expression appending one event to the JSONB log atomically (no read-modify-write)."""
    return CrawlJob.events.op("||")(bindparam("evt", [event], type_=JSONB))


def requeue_statement(job_id: uuid.UUID, require, event: Dict[str, Any]):
    """Atomically move a job back to QUEUED. ``require`` is the eligibility predicate (stale / failed).

    The attempt cap is part of the same UPDATE, and clearing lease_token fences out any zombie worker.
    The partial unique index (one active crawl per source) still guards against two active jobs."""
    return (update(CrawlJob)
            .where(CrawlJob.id == job_id, require, CrawlJob.attempts < CrawlJob.max_attempts)
            .values(status=CrawlJobStatus.QUEUED.value, queued_at=func.now(), started_at=None, finished_at=None,
                    heartbeat_at=None, lease_token=None, celery_task_id=None, error_code=None, last_error=None,
                    events=append_event(event), updated_at=func.now())
            .returning(CrawlJob.id, CrawlJob.source_id, CrawlJob.attempts))


def fail_statement(job_id: uuid.UUID, require, code: str, message: str, event: Dict[str, Any]):
    return (update(CrawlJob).where(CrawlJob.id == job_id, require)
            .values(status=CrawlJobStatus.FAILED.value, error_code=code, last_error=message, finished_at=func.now(),
                    heartbeat_at=None, lease_token=None, events=append_event(event), updated_at=func.now())
            .returning(CrawlJob.id, CrawlJob.source_id))


def set_source_status(source_id: uuid.UUID, status: CrawlStatus, error: Optional[str] = None):
    return (update(KnowledgeSource).where(KnowledgeSource.id == source_id)
            .values(crawl_status=status.value, crawl_error=error))


# ====================================================================== sync recovery (worker / sweeper)
def mark_queue_unavailable(session: Session, job_id: uuid.UUID, source_id: uuid.UUID) -> None:
    msg = "The task queue is unavailable; retry the crawl job once it is back."
    session.execute(fail_statement(
        job_id, CrawlJob.status == CrawlJobStatus.QUEUED.value, "QUEUE_UNAVAILABLE", msg,
        make_event("QUEUE_UNAVAILABLE", "system", reason=msg)))
    session.execute(set_source_status(source_id, CrawlStatus.FAILED, msg))
    session.commit()


def recover_stale_crawl_jobs(
    session_factory: Optional[Callable[[], Session]] = None,
    enqueue: Optional[Callable[[uuid.UUID], str]] = None, limit: int = 50, by: str = "system",
) -> List[Dict[str, Any]]:
    """Find stale crawl jobs and re-queue (or fail, when attempts are exhausted) each one atomically.

    Safe to call concurrently and repeatedly: each job is handled by ONE conditional UPDATE, so exactly one
    caller wins; the others see 0 rows and skip."""
    from app.brain.crawler.queue import enqueue_crawl_job
    from app.database.session import SyncSessionLocal

    session_factory = session_factory or SyncSessionLocal
    enqueue = enqueue or enqueue_crawl_job
    with session_factory() as session:
        ids = list(session.execute(select(CrawlJob.id).where(stale_clause()).limit(limit)).scalars())
    results: List[Dict[str, Any]] = []
    for job_id in ids:
        with session_factory() as session:
            failed = session.execute(fail_statement(
                job_id, and_(stale_clause(), CrawlJob.attempts >= CrawlJob.max_attempts), "MAX_ATTEMPTS_EXCEEDED",
                "The job went stale and has used all of its attempts.",
                make_event("MAX_ATTEMPTS_EXCEEDED", by, reason="stale and attempts exhausted"))).first()
            if failed:
                session.execute(set_source_status(failed[1], CrawlStatus.FAILED, "Crawl abandoned after repeated stale attempts."))
                session.commit()
                logger.warning(f"[crawler] stale crawl job {job_id} failed: attempts exhausted")
                results.append({"job_id": job_id, "action": "FAILED_EXHAUSTED"})
                continue
            row = session.execute(requeue_statement(
                job_id, stale_clause(), make_event("RECOVERED_STALE", by, reason="no heartbeat / lost queue message"))).first()
            if row is None:                   # healed, claimed or recovered by someone else in the meantime
                session.rollback()
                continue
            session.execute(set_source_status(row[1], CrawlStatus.QUEUED))
            session.commit()
            source_id, attempts = row[1], row[2]
        try:
            task_id = enqueue(job_id)
            with session_factory() as session:
                session.execute(update(CrawlJob).where(CrawlJob.id == job_id, CrawlJob.status == CrawlJobStatus.QUEUED.value)
                                .values(celery_task_id=task_id))
                session.commit()
        except Exception as exc:
            logger.error(f"[crawler] could not re-queue recovered crawl job {job_id}: {exc.__class__.__name__}")
            with session_factory() as session:
                mark_queue_unavailable(session, job_id, source_id)
            results.append({"job_id": job_id, "action": "QUEUE_UNAVAILABLE"})
            continue
        logger.warning(f"[crawler] recovered stale crawl job {job_id} (attempts so far: {attempts})")
        results.append({"job_id": job_id, "action": "REQUEUED", "attempts": attempts})
    return results
