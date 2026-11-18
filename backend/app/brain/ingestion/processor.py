"""Ingestion job processor (synchronous; runs inside the Celery worker).

Workflow:  claim job -> load original -> verify hash -> extract -> clean -> chunk -> persist -> complete.

Safety properties
* Idempotent claim: ``QUEUED -> RUNNING`` is one atomic UPDATE, so a duplicated/redelivered message
  does nothing. A stale RUNNING job (crashed worker) can be re-claimed after
  ``INGESTION_STALE_AFTER_SECONDS``.
* No duplicate chunks on retry: chunks are replaced (delete + insert) in the SAME transaction that
  marks the document PROCESSED and the job COMPLETED. A failure rolls everything back.
* Permanent errors (``ExtractionError``) fail the job immediately with a recorded code;
  transient errors (DB / storage) reset the job to QUEUED and raise ``TransientIngestionError``
  so the Celery task can retry with backoff.
* Extracted text is untrusted data: it is stored, never interpreted.
"""
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional

from sqlalchemy import and_, delete, insert, or_, select, update
from sqlalchemy.exc import DBAPIError, OperationalError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.logging import logger
from app.brain.crawler.versioning import on_document_processed
from app.brain.ingestion.chunking import ChunkingConfig, chunk_document
from app.brain.ingestion.cleaning import clean_document, has_usable_text
from app.brain.ingestion.parsers import get_parser
from app.brain.ingestion.storage import FileStorage, StorageError, StorageObjectMissing, get_storage
from app.brain.ingestion.types import ExtractionError, FileKind, TransientIngestionError
from app.brain.ingestion.validation import sha256_hex
from app.database.session import SyncSessionLocal
from app.models.knowledge import Document, DocumentChunk, DocumentStatus, IngestionJob, JobStatus

MAX_ERROR_LEN = 2000


@dataclass
class JobOutcome:
    job_id: uuid.UUID
    status: str            # COMPLETED | FAILED | SKIPPED
    chunk_count: int = 0
    error_code: Optional[str] = None


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _trim(msg: str) -> str:
    return msg[:MAX_ERROR_LEN]


def _claim(session: Session, job_id: uuid.UUID) -> Optional[uuid.UUID]:
    """Atomically move QUEUED (or stale RUNNING) -> RUNNING. Returns document_id or None."""
    now = _now()
    stale_before = now - timedelta(seconds=settings.INGESTION_STALE_AFTER_SECONDS)
    row = session.execute(
        update(IngestionJob)
        .where(
            IngestionJob.id == job_id,
            IngestionJob.attempts < IngestionJob.max_attempts,
            or_(
                IngestionJob.status == JobStatus.QUEUED.value,
                and_(IngestionJob.status == JobStatus.RUNNING.value, IngestionJob.started_at < stale_before),
            ),
        )
        .values(
            status=JobStatus.RUNNING.value, stage="EXTRACTING", attempts=IngestionJob.attempts + 1,
            started_at=now, finished_at=None, updated_at=now,
        )
        .returning(IngestionJob.document_id)
    ).first()
    if row is None:
        return None
    session.execute(
        update(Document).where(Document.id == row[0]).values(status=DocumentStatus.PROCESSING.value, updated_at=now)
    )
    session.commit()
    return row[0]


def _set_stage(session: Session, job_id: uuid.UUID, stage: str) -> None:
    session.execute(update(IngestionJob).where(IngestionJob.id == job_id).values(stage=stage, updated_at=_now()))
    session.commit()


def _fail(session: Session, job_id: uuid.UUID, document_id: uuid.UUID, code: str, message: str) -> None:
    session.rollback()
    now = _now()
    msg = _trim(message)
    session.execute(delete(DocumentChunk).where(DocumentChunk.document_id == document_id))
    session.execute(
        update(Document).where(Document.id == document_id).values(
            status=DocumentStatus.FAILED.value, error_code=code, extraction_error=msg, chunk_count=0, updated_at=now
        )
    )
    session.execute(
        update(IngestionJob).where(IngestionJob.id == job_id).values(
            status=JobStatus.FAILED.value, error_code=code, last_error=msg, finished_at=now, updated_at=now
        )
    )
    session.commit()


def _requeue_for_retry(session: Session, job_id: uuid.UUID, message: str) -> None:
    session.rollback()
    session.execute(
        update(IngestionJob).where(IngestionJob.id == job_id).values(
            status=JobStatus.QUEUED.value, stage=None, error_code="TRANSIENT_ERROR",
            last_error=_trim(message), updated_at=_now(),
        )
    )
    session.commit()


def mark_job_failed(job_id: uuid.UUID, code: str, message: str,
                    session_factory: Callable[[], Session] = SyncSessionLocal) -> None:
    """Fail a job outright (used when automatic transient retries are exhausted)."""
    with session_factory() as session:
        doc_id = session.execute(select(IngestionJob.document_id).where(IngestionJob.id == job_id)).scalar_one_or_none()
        if doc_id is not None:
            _fail(session, job_id, doc_id, code, message)


def process_ingestion_job(
    job_id: uuid.UUID,
    session_factory: Callable[[], Session] = SyncSessionLocal,
    storage: Optional[FileStorage] = None,
    chunking: Optional[ChunkingConfig] = None,
) -> JobOutcome:
    chunking = chunking or ChunkingConfig.from_settings()
    with session_factory() as session:
        try:
            document_id = _claim(session, job_id)
        except (OperationalError, DBAPIError) as exc:
            raise TransientIngestionError(f"Database unavailable while claiming job: {exc.__class__.__name__}") from exc
        if document_id is None:
            logger.info(f"[ingestion] job {job_id} not claimable (already running/finished/exhausted); skipping")
            exhausted = session.execute(
                update(IngestionJob)
                .where(IngestionJob.id == job_id, IngestionJob.status == JobStatus.QUEUED.value,
                       IngestionJob.attempts >= IngestionJob.max_attempts)
                .values(status=JobStatus.FAILED.value, error_code="MAX_ATTEMPTS_EXCEEDED",
                        last_error="Maximum processing attempts exceeded.", finished_at=_now(), updated_at=_now())
                .returning(IngestionJob.document_id)
            ).first()
            if exhausted:
                session.execute(
                    update(Document).where(Document.id == exhausted[0]).values(
                        status=DocumentStatus.FAILED.value, error_code="MAX_ATTEMPTS_EXCEEDED",
                        extraction_error="Maximum processing attempts exceeded.")
                )
            session.commit()
            return JobOutcome(job_id, "FAILED" if exhausted else "SKIPPED",
                              error_code="MAX_ATTEMPTS_EXCEEDED" if exhausted else None)

        try:
            storage = storage or get_storage()
            doc = session.get(Document, document_id)
            try:
                data = storage.get(doc.storage_key)
            except StorageObjectMissing as exc:
                raise ExtractionError("STORAGE_OBJECT_MISSING", str(exc)) from exc
            except StorageError as exc:
                raise TransientIngestionError(str(exc)) from exc
            if sha256_hex(data) != doc.content_hash:
                raise ExtractionError("STORAGE_INTEGRITY_ERROR", "Stored file does not match its recorded SHA-256 hash.")

            extracted = get_parser(FileKind(doc.file_kind))(data)
            _set_stage(session, job_id, "CLEANING")
            cleaned = clean_document(extracted)
            if not has_usable_text(cleaned):
                raise ExtractionError(
                    "EMPTY_DOCUMENT",
                    "No usable text could be extracted (the document may be empty or image-only; OCR is not supported).",
                )
            _set_stage(session, job_id, "CHUNKING")
            drafts = chunk_document(cleaned, chunking)
            if not drafts:
                raise ExtractionError("EMPTY_DOCUMENT", "The document produced no text chunks.")

            _set_stage(session, job_id, "PERSISTING")
            now = _now()
            # Lock the document so concurrent retries serialise; replace chunks atomically.
            session.execute(select(Document.id).where(Document.id == document_id).with_for_update())
            session.execute(delete(DocumentChunk).where(DocumentChunk.document_id == document_id))
            existing_meta = dict(doc.doc_metadata or {})
            # Provenance is inherited by EVERY chunk (uploads and crawled pages alike). Only immutable identity facts are
            # copied; mutable governance state (approval, usage permission, supersession) is read from the document at
            # retrieval time so that changing it takes effect immediately.
            provenance = {
                **(existing_meta.get("provenance") or {}),   # crawled pages: url, trust_class, dates, verification ...
                "provenance_class": doc.provenance_class, "document_id": str(document_id), "source_id": str(doc.source_id),
                "title": doc.title, "original_filename": doc.original_filename, "source_url": doc.source_url,
                "file_kind": doc.file_kind,
            }
            rows = [
                dict(
                    id=uuid.uuid4(), document_id=document_id, scope_key=doc.scope_key, chunk_index=d.index,
                    content=d.content, heading_path=d.heading_path, page_start=d.page_start, page_end=d.page_end,
                    char_count=len(d.content), token_estimate=max(1, -(-len(d.content) // 4)),
                    content_hash=sha256_hex(d.content.encode("utf-8")), provenance_class=doc.provenance_class,
                    chunk_metadata={**d.metadata, "document_id": str(document_id), "source_id": str(doc.source_id),
                              "file_kind": doc.file_kind,
                                    "provenance": provenance},
                )
                for d in drafts
            ]
            session.execute(insert(DocumentChunk), rows)
            char_count = sum(len(r["content"]) for r in rows)
            session.execute(
                update(Document).where(Document.id == document_id).values(
                    status=DocumentStatus.PROCESSED.value, page_count=cleaned.page_count, char_count=char_count,
                    chunk_count=len(rows), error_code=None, extraction_error=None, processed_at=now,
                    updated_at=now, **{"doc_metadata": {**existing_meta, **cleaned.metadata, "chunking": {
                        "chunk_size": chunking.chunk_size, "overlap": chunking.overlap}}},
                )
            )
            on_document_processed(session, document_id, job_id)   # web pages: activate the new revision atomically
            session.execute(
                update(IngestionJob).where(IngestionJob.id == job_id).values(
                    status=JobStatus.COMPLETED.value, stage="DONE", error_code=None, last_error=None,
                    finished_at=now, updated_at=now,
                )
            )
            session.commit()
            logger.info(f"[ingestion] job {job_id} completed: {len(rows)} chunks")
            return JobOutcome(job_id, "COMPLETED", chunk_count=len(rows))

        except ExtractionError as exc:
            logger.warning(f"[ingestion] job {job_id} failed permanently: {exc.code}")
            _fail(session, job_id, document_id, exc.code, exc.message)
            return JobOutcome(job_id, "FAILED", error_code=exc.code)
        except (TransientIngestionError, OperationalError) as exc:
            logger.warning(f"[ingestion] job {job_id} transient failure: {exc.__class__.__name__}")
            try:
                _requeue_for_retry(session, job_id, str(exc))
            except Exception:  # DB still down: job stays RUNNING and becomes re-claimable once stale
                logger.exception(f"[ingestion] could not requeue job {job_id}")
            raise TransientIngestionError(str(exc)) from exc
        except Exception as exc:  # unexpected: record it, do not retry blindly
            logger.exception(f"[ingestion] job {job_id} unexpected failure")
            _fail(session, job_id, document_id, "UNEXPECTED_ERROR", f"{exc.__class__.__name__}: {str(exc)[:300]}")
            return JobOutcome(job_id, "FAILED", error_code="UNEXPECTED_ERROR")
