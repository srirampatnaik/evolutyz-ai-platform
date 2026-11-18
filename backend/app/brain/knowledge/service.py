"""Knowledge service: source management, document upload and ingestion-job control.

Brand-scope isolation: every query is scoped by ``scope_key``; nothing here ever falls back to
another scope. Content-hash uniqueness is per scope (the same file may exist once in corporate and
once in each product scope).
"""
import uuid
from datetime import datetime, timedelta, timezone
from typing import List, Optional
from urllib.parse import urlsplit

from fastapi.concurrency import run_in_threadpool
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import Principal, Role
from app.core.config import settings
from app.core.exceptions import (
    ConflictError, DomainValidationError, NotFoundError, SeparationOfDutiesError,
)
from app.core.logging import logger
from app.brain.ingestion.queue import enqueue_ingestion_job
from app.brain.ingestion.storage import StorageError, get_storage, new_storage_key
from app.brain.ingestion.types import FileKind
from app.brain.ingestion.validation import detect_file, sanitize_filename
from app.models.knowledge import (
    AccessClassification, ApprovalStatus, Document, DocumentChunk, DocumentStatus, EntityType, IngestionJob, JobStatus,
    KnowledgeEntity, KnowledgeSource, KnowledgeSourceType, ACTIVE_JOB_STATUSES, ProvenanceClass, UsagePermission,
)
from app.brain.crawler.url_policy import is_restricted_domain
from app.models.knowledge import CrawlPolicy
from app.schemas.brand import BrandScope
from app.schemas.knowledge import SourceCreate

# File-typed sources only accept their own file kind; website/blog/internal sources accept any.
_KIND_FOR_SOURCE_TYPE = {
    KnowledgeSourceType.PDF_DOCUMENT.value: FileKind.PDF,
    KnowledgeSourceType.DOCX_DOCUMENT.value: FileKind.DOCX,
    KnowledgeSourceType.TXT_DOCUMENT.value: FileKind.TXT,
    KnowledgeSourceType.MARKDOWN_DOCUMENT.value: FileKind.MARKDOWN,
}
_SOURCE_TYPE_FOR_KIND = {v: k for k, v in _KIND_FOR_SOURCE_TYPE.items()}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _is_reviewer(p: Principal) -> bool:
    return p.has_role(Role.KNOWLEDGE_REVIEWER)


class KnowledgeService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    # ------------------------------------------------------------------ visibility
    def _source_visible(self, src: KnowledgeSource, p: Principal) -> bool:
        return (
            src.access_classification != AccessClassification.RESTRICTED.value
            or _is_reviewer(p) or src.created_by == p.user_id
        )

    def _visible_clause(self, p: Principal):
        """SQL predicate on KnowledgeSource: RESTRICTED is visible only to reviewers and the creator."""
        if _is_reviewer(p):
            return True
        return or_(
            KnowledgeSource.access_classification != AccessClassification.RESTRICTED.value,
            KnowledgeSource.created_by == p.user_id,
        )

    # ------------------------------------------------------------------ sources
    async def create_source(self, data: SourceCreate, p: Principal) -> KnowledgeSource:
        scope = BrandScope.parse(data.scope)
        domain = urlsplit(data.source_url).hostname.lower().rstrip(".") if data.source_url else None
        src = KnowledgeSource(
            title=data.title, source_type=data.source_type.value, source_url=data.source_url,
            scope_key=scope.key, scope_type=scope.scope_type.value, product_key=scope.product_key,
            access_classification=data.access_classification.value,
            approval_status=ApprovalStatus.PENDING.value, created_by=p.user_id,
            trust_class=data.trust_class.value if data.trust_class else None, domain=domain,
            # Login-walled platforms (e.g. LinkedIn) can be registered but are never fetched automatically.
            crawl_policy=(CrawlPolicy.APPROVED_ACCESS_ONLY if domain and is_restricted_domain(domain)
                          else CrawlPolicy.AUTO).value,
            crawl_config=data.crawl_config.model_dump(mode="json") if data.crawl_config else None,
        )
        self.session.add(src)
        await self.session.commit()
        await self.session.refresh(src)
        return src

    async def get_source(self, source_id: uuid.UUID, p: Principal) -> KnowledgeSource:
        src = await self.session.get(KnowledgeSource, source_id)
        # Hidden RESTRICTED sources are reported as missing so their existence is not leaked.
        if src is None or not self._source_visible(src, p):
            raise NotFoundError("Knowledge source not found.", {"id": str(source_id)})
        return src

    async def list_sources(
        self, p: Principal, scope: Optional[str] = None, source_type: Optional[KnowledgeSourceType] = None,
        approval_status: Optional[ApprovalStatus] = None, limit: int = 50, offset: int = 0,
    ) -> List[KnowledgeSource]:
        stmt = select(KnowledgeSource).where(self._visible_clause(p))
        if scope:
            stmt = stmt.where(KnowledgeSource.scope_key == self._scope_key(scope))
        if source_type:
            stmt = stmt.where(KnowledgeSource.source_type == source_type.value)
        if approval_status:
            stmt = stmt.where(KnowledgeSource.approval_status == approval_status.value)
        stmt = stmt.order_by(KnowledgeSource.created_at.desc(), KnowledgeSource.id).limit(limit).offset(offset)
        return list((await self.session.execute(stmt)).scalars().all())

    async def review_source(self, source_id: uuid.UUID, p: Principal, approve: bool, comment: Optional[str]) -> KnowledgeSource:
        src = (await self.session.execute(
            select(KnowledgeSource).where(KnowledgeSource.id == source_id).with_for_update())).scalar_one_or_none()
        if src is None or not self._source_visible(src, p):
            raise NotFoundError("Knowledge source not found.", {"id": str(source_id)})
        if src.approval_status != ApprovalStatus.PENDING.value:
            raise ConflictError(
                f"Source is already {src.approval_status}.", {"id": str(src.id), "status": src.approval_status}
            )
        if src.created_by == p.user_id:
            raise SeparationOfDutiesError(
                "Separation of duties: the creator cannot review their own source.",
                {"id": str(src.id), "action": "approve" if approve else "reject"},
            )
        if not approve and not (comment or "").strip():
            raise DomainValidationError("A comment is required when rejecting a source.")
        src.approval_status = (ApprovalStatus.APPROVED if approve else ApprovalStatus.REJECTED).value
        src.reviewed_by, src.reviewed_at, src.review_comment = p.user_id, _now(), comment
        await self.session.commit()
        await self.session.refresh(src)
        return src

    @staticmethod
    def _scope_key(scope: str) -> str:
        try:
            return BrandScope.parse(scope).key
        except ValueError as exc:
            raise DomainValidationError(str(exc), {"scope": scope})

    # ------------------------------------------------------------------ upload
    async def upload_document(
        self, *, filename: str, declared_type: Optional[str], data: bytes, sha256: str, p: Principal,
        scope: Optional[str], source_id: Optional[uuid.UUID], title: Optional[str],
        access_classification: AccessClassification, governance: Optional[dict] = None,
    ):
        detected = detect_file(filename, declared_type, data, settings.INGESTION_MAX_UNCOMPRESSED_BYTES)
        display_name = sanitize_filename(filename)

        implicit_source = None
        if source_id:
            src = await self.get_source(source_id, p)
            if scope and self._scope_key(scope) != src.scope_key:
                raise DomainValidationError(
                    "Requested scope does not match the source's scope.",
                    {"source_scope": src.scope_key, "requested_scope": scope},
                )
            expected = _KIND_FOR_SOURCE_TYPE.get(src.source_type)
            if expected is not None and expected != detected.kind:
                raise DomainValidationError(
                    f"Source type {src.source_type} only accepts {expected.value} files.",
                    {"source_type": src.source_type, "file_kind": detected.kind.value},
                )
            scope_key = src.scope_key
        else:
            if not scope:
                raise DomainValidationError("Either source_id or scope is required.")
            parsed = BrandScope.parse(self._scope_key(scope))
            scope_key = parsed.key
            implicit_source = KnowledgeSource(
                title=(title or display_name)[:300], source_type=_SOURCE_TYPE_FOR_KIND[detected.kind],
                scope_key=scope_key, scope_type=parsed.scope_type.value, product_key=parsed.product_key,
                access_classification=access_classification.value,
                approval_status=ApprovalStatus.PENDING.value, created_by=p.user_id,
            )

        meta = await self._validate_upload_governance(governance or {}, scope_key)
        await self._raise_if_duplicate(scope_key, sha256)

        storage = get_storage()
        key = new_storage_key(scope_key)
        try:
            await run_in_threadpool(storage.put, key, data)
        except StorageError as exc:
            raise ConflictError("Could not store the uploaded file.", {"code": "STORAGE_UNAVAILABLE"}) from exc

        try:
            if implicit_source is not None:
                implicit_source.file_reference = key
                self.session.add(implicit_source)
                await self.session.flush()
                src_id = implicit_source.id
            else:
                src_id = source_id
            doc = Document(
                source_id=src_id, scope_key=scope_key, title=(title or display_name)[:300],
                original_filename=display_name, file_kind=detected.kind.value, content_type=detected.content_type,
                size_bytes=len(data), content_hash=sha256, storage_backend=storage.backend_name, storage_key=key,
                status=DocumentStatus.PENDING.value, doc_metadata={}, created_by=p.user_id,
                # Uploads are curated internal knowledge. Marketing usability is UNDETERMINED unless explicitly set to
                # something MORE restrictive; EXTERNAL_MARKETING_OK can only be granted later by a reviewer.
                provenance_class=ProvenanceClass.INTERNAL_CURATED.value, **meta,
            )
            self.session.add(doc)
            await self.session.flush()
            job = IngestionJob(
                document_id=doc.id, status=JobStatus.QUEUED.value, attempts=0,
                max_attempts=settings.INGESTION_MAX_ATTEMPTS, created_by=p.user_id,
            )
            self.session.add(job)
            await self.session.commit()
        except IntegrityError as exc:
            await self.session.rollback()
            await run_in_threadpool(storage.delete, key)  # no orphaned original
            if "uq_documents_scope_content_hash" in str(exc.orig):
                await self._raise_if_duplicate(scope_key, sha256)
            raise
        except Exception:
            await self.session.rollback()
            await run_in_threadpool(storage.delete, key)
            raise

        await self._enqueue(job)
        await self.session.refresh(doc)
        return doc, job

    async def _validate_upload_governance(self, g: dict, scope_key: str) -> dict:
        permission = g.get("usage_permission") or UsagePermission.UNDETERMINED
        if permission == UsagePermission.EXTERNAL_MARKETING_OK:
            raise DomainValidationError(
                "EXTERNAL_MARKETING_OK cannot be set at upload; a reviewer grants it afterwards "
                "(POST /documents/{id}/usage-permission).", {"code": "PERMISSION_REQUIRES_REVIEW"})
        client_id = g.get("client_entity_id")
        if client_id is not None:
            entity = await self.session.get(KnowledgeEntity, client_id)
            if entity is None or entity.scope_key != scope_key or entity.entity_type != EntityType.CLIENT.value:
                raise DomainValidationError("client_entity_id must be a registered CLIENT entity in this brand scope.",
                                            {"client_entity_id": str(client_id), "scope": scope_key})
        category = g.get("document_category")
        return dict(
            usage_permission=permission.value if hasattr(permission, "value") else permission,
            document_category=category.value if category else None, client_entity_id=client_id,
            industry=g.get("industry"), document_date=g.get("document_date"), version_label=g.get("version_label"),
            source_url=g.get("source_url"),
        )

    async def _raise_if_duplicate(self, scope_key: str, sha256: str) -> None:
        existing = (await self.session.execute(
            select(Document).where(Document.scope_key == scope_key, Document.content_hash == sha256)
        )).scalar_one_or_none()
        if existing is not None:
            job_id = (await self.session.execute(
                select(IngestionJob.id).where(IngestionJob.document_id == existing.id)
                .order_by(IngestionJob.created_at.desc()).limit(1)
            )).scalar_one_or_none()
            raise ConflictError(
                "An identical document has already been ingested in this brand scope.",
                {"code": "DUPLICATE_DOCUMENT", "document_id": str(existing.id),
                 "job_id": str(job_id) if job_id else None, "scope": scope_key},
            )

    async def _enqueue(self, job: IngestionJob) -> None:
        """Queue the Celery task. If the broker is down the job is recorded FAILED and can be retried."""
        try:
            task_id = await run_in_threadpool(enqueue_ingestion_job, job.id)
            job.celery_task_id = task_id
        except Exception as exc:  # broker/network failure
            logger.error(f"[ingestion] could not enqueue job {job.id}: {exc.__class__.__name__}")
            job.status = JobStatus.FAILED.value
            job.error_code = "QUEUE_UNAVAILABLE"
            job.last_error = "The task queue is unavailable; retry the job once it is back."
            job.finished_at = _now()
        await self.session.commit()
        await self.session.refresh(job)

    # ------------------------------------------------------------------ documents
    def _doc_stmt(self, p: Principal):
        return (
            select(Document)
            .join(KnowledgeSource, (KnowledgeSource.id == Document.source_id) & (KnowledgeSource.scope_key == Document.scope_key))
            .where(self._visible_clause(p))
        )

    async def get_document(self, document_id: uuid.UUID, p: Principal) -> Document:
        doc = (await self.session.execute(self._doc_stmt(p).where(Document.id == document_id))).scalar_one_or_none()
        if doc is None:
            raise NotFoundError("Document not found.", {"id": str(document_id)})
        return doc

    async def list_documents(
        self, p: Principal, scope: Optional[str] = None, source_id: Optional[uuid.UUID] = None,
        status: Optional[DocumentStatus] = None, limit: int = 50, offset: int = 0, category: Optional[str] = None,
        client_entity_id: Optional[uuid.UUID] = None, industry: Optional[str] = None, provenance_class: Optional[str] = None,
        usage_permission: Optional[str] = None, superseded: Optional[bool] = None,
        approval_status: Optional[str] = None,
    ) -> List[Document]:
        stmt = self._doc_stmt(p)
        if category:
            stmt = stmt.where(Document.document_category == category)
        if client_entity_id:
            stmt = stmt.where(Document.client_entity_id == client_entity_id)
        if industry:
            stmt = stmt.where(Document.industry == industry)
        if provenance_class:
            stmt = stmt.where(Document.provenance_class == provenance_class)
        if usage_permission:
            stmt = stmt.where(Document.usage_permission == usage_permission)
        if approval_status:
            stmt = stmt.where(Document.approval_status == approval_status)
        if superseded is True:
            stmt = stmt.where(Document.superseded_at.is_not(None))
        elif superseded is False:
            stmt = stmt.where(Document.superseded_at.is_(None))
        if scope:
            stmt = stmt.where(Document.scope_key == self._scope_key(scope))
        if source_id:
            stmt = stmt.where(Document.source_id == source_id)
        if status:
            stmt = stmt.where(Document.status == status.value)
        stmt = stmt.order_by(Document.created_at.desc(), Document.id).limit(limit).offset(offset)
        return list((await self.session.execute(stmt)).scalars().all())

    async def latest_jobs(self, document_ids: List[uuid.UUID]) -> dict:
        if not document_ids:
            return {}
        rows = (await self.session.execute(
            select(IngestionJob).where(IngestionJob.document_id.in_(document_ids))
            .order_by(IngestionJob.created_at.desc())
        )).scalars().all()
        latest: dict = {}
        for j in rows:
            latest.setdefault(j.document_id, j)
        return latest

    async def list_chunks(self, document_id: uuid.UUID, p: Principal, limit: int = 100, offset: int = 0) -> List[DocumentChunk]:
        await self.get_document(document_id, p)  # enforces scope visibility / classification
        return list((await self.session.execute(
            select(DocumentChunk).where(DocumentChunk.document_id == document_id)
            .order_by(DocumentChunk.chunk_index).limit(limit).offset(offset)
        )).scalars().all())

    async def review_document(self, document_id: uuid.UUID, p: Principal, approve: bool,
                              comment: Optional[str]) -> Document:
        """Content approval. Crawled documents are NEVER auto-approved; a reviewer (not the creator) decides."""
        doc = await self.get_document(document_id, p)
        doc = (await self.session.execute(select(Document).where(Document.id == doc.id).with_for_update())).scalar_one()
        if doc.approval_status != ApprovalStatus.PENDING.value:
            raise ConflictError(f"Document is already {doc.approval_status}.",
                                {"id": str(doc.id), "status": doc.approval_status})
        if doc.created_by == p.user_id:
            raise SeparationOfDutiesError("Separation of duties: the creator cannot review their own document.",
                                          {"id": str(doc.id), "action": "approve" if approve else "reject"})
        if not approve and not (comment or "").strip():
            raise DomainValidationError("A comment is required when rejecting a document.")
        doc.approval_status = (ApprovalStatus.APPROVED if approve else ApprovalStatus.REJECTED).value
        doc.reviewed_by, doc.reviewed_at, doc.review_comment = p.user_id, _now(), comment
        await self.session.commit()
        await self.session.refresh(doc)
        return doc

    # ------------------------------------------------------------------ jobs
    async def _job_visible(self, job: IngestionJob, p: Principal) -> None:
        await self.get_document(job.document_id, p)

    async def get_job(self, job_id: uuid.UUID, p: Principal) -> IngestionJob:
        job = await self.session.get(IngestionJob, job_id)
        if job is None:
            raise NotFoundError("Ingestion job not found.", {"id": str(job_id)})
        await self._job_visible(job, p)
        return job

    def _is_stale(self, job: IngestionJob) -> bool:
        ref = job.started_at if job.status == JobStatus.RUNNING.value else job.queued_at
        return ref is not None and ref < _now() - timedelta(seconds=settings.INGESTION_STALE_AFTER_SECONDS)

    async def retry_job(self, job_id: uuid.UUID, p: Principal) -> IngestionJob:
        job = (await self.session.execute(
            select(IngestionJob).where(IngestionJob.id == job_id).with_for_update())).scalar_one_or_none()
        if job is None:
            raise NotFoundError("Ingestion job not found.", {"id": str(job_id)})
        await self._job_visible(job, p)
        retryable = job.status == JobStatus.FAILED.value or (
            job.status in ACTIVE_JOB_STATUSES and self._is_stale(job)
        )
        if not retryable:
            raise ConflictError(
                f"Job in status {job.status} cannot be retried.",
                {"code": "JOB_NOT_RETRYABLE", "id": str(job.id), "status": job.status},
            )
        if job.attempts >= job.max_attempts:
            raise ConflictError(
                "The maximum number of processing attempts has been reached.",
                {"code": "JOB_RETRY_LIMIT", "attempts": job.attempts, "max_attempts": job.max_attempts},
            )
        job.status, job.stage, job.finished_at = JobStatus.QUEUED.value, None, None
        job.queued_at, job.started_at = _now(), None
        await self.session.commit()
        await self._enqueue(job)
        return job
