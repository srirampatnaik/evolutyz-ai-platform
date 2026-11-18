"""Enqueue seams for crawl work (one place for the API and tests to patch)."""
import uuid


def enqueue_crawl_job(job_id: uuid.UUID) -> str:
    from app.jobs.tasks import crawl_source

    return crawl_source.apply_async(args=[str(job_id)]).id


def enqueue_page_reingest(page_id: uuid.UUID, force: bool = False) -> str:
    from app.jobs.tasks import reingest_web_page

    return reingest_web_page.apply_async(args=[str(page_id), force]).id
