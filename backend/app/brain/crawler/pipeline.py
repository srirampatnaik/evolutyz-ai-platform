"""Bridge from an extracted web page to the EXISTING ingestion pipeline.

The extracted Markdown is stored as the document original (so its SHA-256 is a stable change-detection
hash that ignores HTML noise), the raw HTML is kept separately as evidence, and a normal
``ingestion_jobs`` row is queued: the existing worker then parses -> cleans -> chunks -> persists.
No cleaning or chunking is implemented here.
"""
import hashlib
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Optional

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.logging import logger
from app.brain.crawler.claims import extract_claims
from app.brain.crawler.extractor import ExtractedPage
from app.brain.crawler.versioning import activate_revision
from app.brain.ingestion.storage import FileStorage, new_storage_key
from app.models.crawl import PageStatus, WebPage, WebPageRevision
from app.models.knowledge import (
    ApprovalStatus, Document, DocumentStatus, IngestionJob, JobStatus, KnowledgeSource, ProvenanceClass, TrustClass,
    UsagePermission,
)


@dataclass
class IngestOutcome:
    status: str                      # NEW_REVISION | UNCHANGED | RETRIED | RESTORED | DUPLICATE_CONTENT
    document_id: Optional[uuid.UUID] = None
    revision_number: Optional[int] = None


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _slug(url: str) -> str:
    s = re.sub(r"^https?://", "", url).lower()
    return (re.sub(r"[^a-z0-9]+", "-", s).strip("-")[:150] or "page") + ".md"


def _iso(dt: Optional[datetime]) -> Optional[str]:
    return dt.isoformat() if dt else None


def _provenance(page: WebPage, source: KnowledgeSource, ex: ExtractedPage, final_url: str, revision: int,
                fetched_at: datetime) -> dict:
    return {
        "url": page.url, "final_url": final_url, "canonical_url": ex.canonical_url or page.canonical_url,
        "domain": page.domain, "title": ex.title, "source_id": str(source.id), "page_id": str(page.id),
        "provenance_class": ProvenanceClass.PUBLIC_CRAWLED.value,
        "revision_number": revision, "trust_class": source.trust_class,
        "origin": "THIRD_PARTY" if source.trust_class == TrustClass.THIRD_PARTY.value else "OFFICIAL",
        "published_at": _iso(ex.published_at), "modified_at": _iso(ex.modified_at), "author": ex.author,
        "retrieved_at": fetched_at.isoformat(),
        "verification": "UNVERIFIED",   # crawled content is never auto-approved or treated as verified fact
    }


def apply_page_metadata(page: WebPage, ex: ExtractedPage, final_url: str, redirects: list) -> None:
    page.title = (ex.title or "")[:500] or None
    page.meta_description = ex.description
    page.author = (ex.author or "")[:300] or None
    page.published_at, page.modified_at = ex.published_at, ex.modified_at
    page.canonical_url = ex.canonical_url
    page.page_metadata = {
        **(page.page_metadata or {}), "final_url": final_url, "redirects": redirects[:10],
        "language": ex.language, "extraction_method": ex.method, "images": ex.images,
        "feed_urls": ex.feed_urls[:10], "internal_link_count": len(ex.links),
    }


def create_ingestion_job(session: Session, doc: Document, created_by: str) -> IngestionJob:
    job = IngestionJob(document_id=doc.id, status=JobStatus.QUEUED.value, attempts=0,
                       max_attempts=settings.INGESTION_MAX_ATTEMPTS, created_by=created_by)
    session.add(job)
    session.flush()
    return job


def dispatch(session: Session, job: IngestionJob, doc: Document, enqueue: Callable[[uuid.UUID], str]) -> None:
    """Queue processing; if the broker is down mark the doc/job FAILED so a later crawl or retry recovers."""
    try:
        job.celery_task_id = enqueue(job.id)
    except Exception as exc:
        logger.error(f"[crawler] could not enqueue ingestion job {job.id}: {exc.__class__.__name__}")
        now = datetime.now(timezone.utc)
        job.status, job.error_code, job.finished_at = JobStatus.FAILED.value, "QUEUE_UNAVAILABLE", now
        job.last_error = "The task queue is unavailable; retry the job once it is back."
        doc.status, doc.error_code = DocumentStatus.FAILED.value, "QUEUE_UNAVAILABLE"
        doc.extraction_error = job.last_error
    session.commit()


def requeue_document(session: Session, doc: Document, created_by: str, enqueue) -> IngestionJob:
    """New ingestion job for an existing document (regenerates chunks; idempotent in the processor).

    A document that already has an in-flight job is left alone (one active job per document)."""
    active = session.execute(select(IngestionJob).where(
        IngestionJob.document_id == doc.id, IngestionJob.status.in_([JobStatus.QUEUED.value, JobStatus.RUNNING.value])
    ).limit(1)).scalar_one_or_none()
    if active is not None:
        return active
    doc.status, doc.error_code, doc.extraction_error = DocumentStatus.PENDING.value, None, None
    job = create_ingestion_job(session, doc, created_by)
    session.commit()
    dispatch(session, job, doc, enqueue)
    return job


# Unique constraints that two concurrent workers can collide on. A collision means another worker just
# committed the same fact (same content in this scope / next revision of this page): not an error.
RACE_CONSTRAINTS = ("uq_documents_scope_content_hash", "uq_web_page_revisions_page_number",
                    "uq_web_page_revisions_one_current")
MAX_RACE_RETRIES = 3


class _LostRace(Exception):
    """Another worker committed first; re-evaluate against its committed state."""


def violated_constraint(exc: IntegrityError) -> Optional[str]:
    orig = getattr(exc, "orig", None)
    name = getattr(getattr(orig, "diag", None), "constraint_name", None)
    if name:
        return name
    text_ = str(orig)
    return next((c for c in RACE_CONSTRAINTS if c in text_), None)


def ingest_extracted_page(session: Session, **kwargs) -> IngestOutcome:
    """Ingest one extracted page. Concurrent workers handling identical content (or the same page) are
    handled EXPLICITLY: the loser's inserts roll back to a SAVEPOINT (the page's pending fetch state survives),
    its stored objects are removed, and the page is re-evaluated against the winner's committed rows, which
    yields DUPLICATE_CONTENT / UNCHANGED / the next revision number - never an unexpected error and never a
    duplicate document or chunk."""
    for attempt in range(MAX_RACE_RETRIES):
        try:
            return _ingest_once(session, **kwargs)
        except _LostRace as race:
            logger.info(f"[crawler] lost a concurrent-ingestion race ({race}); re-evaluating (attempt {attempt + 1})")
    return _ingest_once(session, **kwargs)   # still racing after retries: let a genuine failure surface


def _ingest_once(
    session: Session, *, page: WebPage, source: KnowledgeSource, extracted: ExtractedPage, raw_html: bytes,
    final_url: str, redirects: list, fetched_at: datetime, created_by: str, storage: FileStorage,
    enqueue: Callable[[uuid.UUID], str], force: bool = False,
) -> IngestOutcome:
    markdown = extracted.markdown.encode("utf-8")
    content_hash = sha256_hex(markdown)
    apply_page_metadata(page, extracted, final_url, redirects)

    latest = session.execute(select(WebPageRevision).where(WebPageRevision.page_id == page.id)
                             .order_by(WebPageRevision.revision_number.desc()).limit(1)).scalar_one_or_none()

    # -- unchanged content: skip reprocessing (a FAILED document is retried instead)
    if latest is not None and latest.content_hash == content_hash:
        doc = session.get(Document, latest.document_id)
        page.content_hash = content_hash
        if doc.status == DocumentStatus.FAILED.value or force:
            requeue_document(session, doc, created_by, enqueue)
            page.status = PageStatus.INGESTED.value
            session.commit()
            return IngestOutcome("RETRIED", doc.id, latest.revision_number)
        page.status = PageStatus.UNCHANGED.value if latest.is_current or doc.status == DocumentStatus.PROCESSED.value \
            else PageStatus.INGESTED.value
        page.error_code = page.error_message = None
        session.commit()
        return IngestOutcome("UNCHANGED", doc.id, latest.revision_number)

    next_number = (latest.revision_number if latest else 0) + 1
    existing = session.execute(select(Document).where(
        Document.scope_key == page.scope_key, Document.content_hash == content_hash)).scalar_one_or_none()

    if existing is not None:
        own = session.execute(select(WebPageRevision).where(
            WebPageRevision.page_id == page.id, WebPageRevision.document_id == existing.id)).first()
        if own is None:   # identical content already ingested from another page in this scope
            page.status, page.error_code = PageStatus.SKIPPED.value, "DUPLICATE_CONTENT"
            page.error_message = "Identical content is already ingested from another page in this brand scope."
            page.page_metadata = {**page.page_metadata, "duplicate_of_document_id": str(existing.id)}
            page.content_hash = content_hash
            session.commit()
            return IngestOutcome("DUPLICATE_CONTENT", existing.id)
        # the page reverted to an earlier version: new revision pointing at the preserved document
        rev = WebPageRevision(page_id=page.id, revision_number=next_number, document_id=existing.id,
                              content_hash=content_hash, title=page.title, published_at=page.published_at,
                              modified_at=page.modified_at, fetched_at=fetched_at, is_restoration=True,
                              claims=extract_claims(extracted.markdown))
        try:
            with session.begin_nested():
                session.add(rev)
        except IntegrityError as exc:
            if violated_constraint(exc) in RACE_CONSTRAINTS:
                raise _LostRace(violated_constraint(exc)) from exc
            raise
        page.content_hash = content_hash
        session.flush()
        if existing.status == DocumentStatus.PROCESSED.value:
            activate_revision(session, page, rev)
        session.commit()
        if existing.status == DocumentStatus.FAILED.value:
            requeue_document(session, existing, created_by, enqueue)
        return IngestOutcome("RESTORED", existing.id, next_number)

    # -- new or changed content: new document + revision (the previous version is preserved)
    doc_key = new_storage_key(page.scope_key)
    raw_key = new_storage_key(page.scope_key) + ".html"
    storage.put(doc_key, markdown)
    storage.put(raw_key, raw_html)
    try:
        with session.begin_nested():   # SAVEPOINT: only the inserts roll back if we lose a uniqueness race
            doc = Document(
                source_id=source.id, scope_key=page.scope_key, title=(extracted.title or page.url)[:300],
                original_filename=_slug(page.url), file_kind="MARKDOWN", content_type="text/markdown",
                size_bytes=len(markdown), content_hash=content_hash, storage_backend=storage.backend_name,
                storage_key=doc_key, status=DocumentStatus.PENDING.value,
                approval_status=ApprovalStatus.PENDING.value,
                # Governance: crawled content is PUBLIC_CRAWLED and its marketing usability is UNDETERMINED until a
                # reviewer decides. Approval never implies permission.
                provenance_class=ProvenanceClass.PUBLIC_CRAWLED.value,
                usage_permission=UsagePermission.UNDETERMINED.value, source_url=page.url,
                document_date=(extracted.published_at or extracted.modified_at).date()
                if (extracted.published_at or extracted.modified_at) else None,
                doc_metadata={"origin": "web", "web_page_id": str(page.id), "revision_number": next_number,
                              "provenance": _provenance(page, source, extracted, final_url, next_number, fetched_at)},
                created_by=created_by,
            )
            session.add(doc)
            session.flush()
            rev = WebPageRevision(
                page_id=page.id, revision_number=next_number, document_id=doc.id, content_hash=content_hash,
                title=page.title, published_at=page.published_at, modified_at=page.modified_at, fetched_at=fetched_at,
                raw_storage_key=raw_key, raw_content_hash=sha256_hex(raw_html), raw_size_bytes=len(raw_html),
                claims=extract_claims(extracted.markdown),
            )
            session.add(rev)
            job = create_ingestion_job(session, doc, created_by)
        page.content_hash = content_hash
        page.status = PageStatus.INGESTED.value
        page.error_code = page.error_message = None
        page.last_changed_at = fetched_at
        session.commit()
    except IntegrityError as exc:
        storage.delete(doc_key)      # the loser leaves no orphaned original or raw-HTML object behind
        storage.delete(raw_key)
        constraint = violated_constraint(exc)
        if constraint in RACE_CONSTRAINTS:
            raise _LostRace(constraint) from exc
        raise
    except Exception:
        session.rollback()
        storage.delete(doc_key)
        storage.delete(raw_key)
        raise
    dispatch(session, job, doc, enqueue)
    return IngestOutcome("NEW_REVISION", doc.id, next_number)
