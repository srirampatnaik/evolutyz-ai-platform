"""Page revision activation. Called by the existing ingestion processor when a document finishes.

A new revision becomes CURRENT only once its document has been fully processed, so retrieval never
sees a half-ingested page and a failed re-ingestion leaves the previous version in place. Older
documents are marked superseded (kept with their chunks as history), never deleted or overwritten.
"""
import uuid
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import bindparam, func, select, update
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.exc import DataError, IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.brain.crawler.claims import record_document_claims, update_conflicts
from app.core.logging import logger
from app.models.crawl import PageStatus, WebPage, WebPageRevision
from app.models.knowledge import Document, IngestionJob, KnowledgeSource

CONFLICT_WARNING = "CONFLICT_DETECTION_FAILED"
CLAIM_WARNING = "CLAIM_EXTRACTION_FAILED"


def _record_warning(session: Session, document_id: uuid.UUID, job_id: Optional[uuid.UUID], code: str,
                    message: str, stage: str = "CONFLICT_DETECTION") -> None:
    """Non-fatal diagnostic: on the document's metadata and (if known) on the ingestion job. Job and
    document statuses are NOT changed: the chunks really were processed."""
    warning = {"code": code, "message": message[:500], "stage": stage,
               "at": datetime.now(timezone.utc).isoformat()}
    meta = dict(session.execute(select(Document.doc_metadata).where(Document.id == document_id)).scalar_one() or {})
    meta["warnings"] = list(meta.get("warnings", [])) + [warning]
    session.execute(update(Document).where(Document.id == document_id).values(doc_metadata=meta))
    if job_id is not None:
        session.execute(update(IngestionJob).where(IngestionJob.id == job_id).values(
            warnings=IngestionJob.warnings.op("||")(bindparam("warning", [warning], type_=JSONB))))


def _update_conflicts_isolated(session: Session, scope_key: str, document_id: uuid.UUID,
                               job_id: Optional[uuid.UUID]) -> None:
    """Run conflict detection inside a SAVEPOINT so its failure cannot roll back the processed chunks.

    * Application/data errors (bugs, integrity or data errors) roll back ONLY the savepoint, are logged with
      their traceback and recorded as a warning; the document still completes accurately.
    * Serious database failures (lost connection, deadlock, lock/serialization timeout, schema errors ...)
      are NOT hidden: they propagate, the whole transaction fails, and the job is retried/failed visibly.
    Conflicts are recomputed from current data on every activation, so the next one self-heals."""
    try:
        with session.begin_nested():
            update_conflicts(session, scope_key)
    except Exception as exc:
        serious = isinstance(exc, SQLAlchemyError) and not isinstance(exc, (IntegrityError, DataError))
        if serious or not session.is_active:
            raise
        reason = str(getattr(exc, "orig", exc)).splitlines()[0] if str(getattr(exc, "orig", exc)) else ""
        logger.exception(f"[crawler] conflict detection failed for scope {scope_key} (document {document_id}); "
                         "chunks and activation are kept")
        _record_warning(session, document_id, job_id, CONFLICT_WARNING,
                        f"Claim-conflict detection failed ({exc.__class__.__name__}: {reason[:300]}); "
                        "the document was processed normally and conflicts will be recomputed on the next update.")


def _record_claims_isolated(session: Session, document_id: uuid.UUID, job_id: Optional[uuid.UUID]) -> None:
    """Extract + attribute the document's claims in their OWN savepoint (independent of conflict detection, so a
    conflict-detection failure never loses the claims). Same failure policy: data/application errors become a logged
    warning on the job and document; serious database failures are never hidden."""
    try:
        with session.begin_nested():
            record_document_claims(session, document_id)
    except Exception as exc:
        serious = isinstance(exc, SQLAlchemyError) and not isinstance(exc, (IntegrityError, DataError))
        if serious or not session.is_active:
            raise
        reason = str(getattr(exc, "orig", exc)).splitlines()[0] if str(getattr(exc, "orig", exc)) else ""
        logger.exception(f"[crawler] claim extraction failed for document {document_id}; chunks and activation are kept")
        _record_warning(session, document_id, job_id, CLAIM_WARNING,
                        f"Claim extraction failed ({exc.__class__.__name__}: {reason[:300]}); the document was processed "
                        "normally and claims will be recomputed if it is re-processed.", stage="CLAIM_EXTRACTION")


def activate_revision(session: Session, page: WebPage, rev: WebPageRevision,
                      job_id: Optional[uuid.UUID] = None) -> None:
    now = datetime.now(timezone.utc)
    session.execute(update(WebPageRevision).where(
        WebPageRevision.page_id == page.id, WebPageRevision.id != rev.id, WebPageRevision.is_current.is_(True)
    ).values(is_current=False))
    session.flush()
    older_docs = set(session.execute(
        select(WebPageRevision.document_id).where(WebPageRevision.page_id == page.id, WebPageRevision.id != rev.id)
    ).scalars()) - {rev.document_id}
    if older_docs:   # keep the old version (and its chunks) as history and record WHICH document replaced it
        session.execute(update(Document).where(Document.id.in_(older_docs), Document.superseded_at.is_(None))
                        .values(superseded_at=now, superseded_by_id=rev.document_id,
                                supersession_reason="Replaced by a newer version of the same web page"))
    session.execute(update(Document).where(Document.id == rev.document_id).values(
        superseded_at=None, superseded_by_id=None, supersession_reason=None))
    rev.is_current, rev.activated_at = True, now
    page.current_document_id = rev.document_id
    page.status = PageStatus.INGESTED.value
    page.error_code = page.error_message = None
    page.last_successful_ingestion_at = page.last_changed_at = now
    session.execute(update(KnowledgeSource).where(KnowledgeSource.id == page.source_id)
                    .values(last_successful_ingestion_at=now))
    session.flush()
    _update_conflicts_isolated(session, page.scope_key, rev.document_id, job_id)


def on_document_processed(session: Session, document_id: uuid.UUID, job_id: Optional[uuid.UUID] = None) -> None:
    """Hook for processor.process_ingestion_job (inside its persisting transaction), for EVERY document.

    1. record the document's claims (attributed to subjects), 2. web pages: activate the new revision (superseding the
    old one), 3. refresh conflicts for the brand scope. Steps 1 and 3 are savepoint-isolated."""
    doc = session.get(Document, document_id)
    if doc is None:
        return
    scope_key = doc.scope_key
    _record_claims_isolated(session, document_id, job_id)
    revs = session.execute(select(WebPageRevision).where(
        WebPageRevision.document_id == document_id, WebPageRevision.is_current.is_(False))).scalars().all()
    activated = False
    for rev in revs:
        latest = session.execute(select(func.max(WebPageRevision.revision_number))
                                 .where(WebPageRevision.page_id == rev.page_id)).scalar()
        page = session.get(WebPage, rev.page_id)
        if page is None:
            continue
        if rev.revision_number == latest:
            activate_revision(session, page, rev, job_id)   # also refreshes conflicts (isolated)
            activated = True
        else:  # a newer revision was queued meanwhile: this one is never served
            newer = session.execute(select(WebPageRevision.document_id).where(
                WebPageRevision.page_id == rev.page_id, WebPageRevision.revision_number == latest)).scalar()
            session.execute(update(Document).where(Document.id == document_id, Document.superseded_at.is_(None))
                            .values(superseded_at=datetime.now(timezone.utc),
                                    superseded_by_id=newer if newer != document_id else None,
                                    supersession_reason="Never served: a newer revision was queued before it finished"))
    if not activated:
        _update_conflicts_isolated(session, scope_key, document_id, job_id)
