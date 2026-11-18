import time
from app.jobs.celery_app import celery_app
from app.core.logging import logger


@celery_app.task(name="app.jobs.tasks.health_ping", bind=True)
def health_ping(self, payload: str = "ping") -> dict:
    """Sample background task to verify Celery worker functionality."""
    logger.info(f"[Celery Task {self.request.id}] Processing health_ping with payload: {payload}")
    return {
        "task_id": self.request.id,
        "payload": payload,
        "reply": f"pong: {payload}",
        "timestamp": time.time(),
        "status": "success",
    }



@celery_app.task(name="app.jobs.tasks.ingest_document", bind=True, max_retries=3)
def ingest_document(self, job_id: str) -> dict:
    """Run one knowledge-ingestion job: extract -> clean -> chunk -> persist.

    Idempotent: re-delivery of an already running/finished job is a no-op. Only transient
    infrastructure errors are retried (with backoff); document errors fail the job permanently.
    """
    import uuid

    from app.brain.ingestion.processor import mark_job_failed, process_ingestion_job
    from app.brain.ingestion.types import TransientIngestionError

    jid = uuid.UUID(job_id)
    try:
        outcome = process_ingestion_job(jid)
    except TransientIngestionError as exc:
        if self.request.retries >= self.max_retries:
            mark_job_failed(jid, "TRANSIENT_ERROR_EXHAUSTED", f"Gave up after repeated transient errors: {exc}")
            return {"job_id": job_id, "status": "FAILED", "error_code": "TRANSIENT_ERROR_EXHAUSTED"}
        raise self.retry(exc=exc, countdown=min(60, 5 * 2 ** self.request.retries))
    return {"job_id": job_id, "status": outcome.status, "chunk_count": outcome.chunk_count,
            "error_code": outcome.error_code}


@celery_app.task(name="app.jobs.tasks.crawl_source", bind=True, soft_time_limit=3300, time_limit=3600)
def crawl_source(self, job_id: str) -> dict:
    """Run one crawl job (robots/sitemaps/links -> fetch -> extract -> ingestion pipeline). Idempotent claim."""
    import uuid

    from app.brain.crawler.engine import CrawlEngine

    outcome = CrawlEngine().run(uuid.UUID(job_id))
    return {"job_id": job_id, "status": outcome.status, "error_code": outcome.error_code, "stats": outcome.stats}


@celery_app.task(name="app.jobs.tasks.recover_stale_crawls")
def recover_stale_crawls() -> dict:
    """Re-queue crawl jobs whose worker died (no heartbeat) or whose queue message was lost. Idempotent and
    race-free (each job is recovered by one conditional UPDATE). Run on worker start-up and periodically."""
    from app.brain.crawler.recovery import recover_stale_crawl_jobs

    results = recover_stale_crawl_jobs()
    return {"recovered": [{"job_id": str(r["job_id"]), "action": r["action"]} for r in results]}


@celery_app.task(name="app.jobs.tasks.reingest_web_page", bind=True, soft_time_limit=270, time_limit=300)
def reingest_web_page(self, page_id: str, force: bool = False) -> dict:
    """Re-fetch one page and run it through the pipeline (unchanged content is skipped unless force)."""
    import uuid

    from app.brain.crawler.engine import CrawlEngine

    return {"page_id": page_id, **CrawlEngine().reingest_page(uuid.UUID(page_id), force)}
