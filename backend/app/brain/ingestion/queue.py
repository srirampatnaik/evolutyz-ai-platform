"""Thin dispatcher so the API (and tests) have one seam for enqueueing ingestion jobs."""
import uuid


def enqueue_ingestion_job(job_id: uuid.UUID) -> str:
    """Queue the Celery task for a job and return the Celery task id (blocking network call)."""
    from app.jobs.tasks import ingest_document  # local import: avoids import cycles at API start-up

    return ingest_document.apply_async(args=[str(job_id)]).id
