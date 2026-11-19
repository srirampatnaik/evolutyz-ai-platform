import uuid
from typing import List, Optional

from datetime import date

from fastapi import APIRouter, Depends, File, Form, Query, Request, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import Principal, Role, require_roles
from app.core.config import settings
from app.core.exceptions import PayloadTooLargeError
from app.database.session import get_async_db
from app.brain.ingestion.validation import read_upload
from app.brain.knowledge.service import KnowledgeService
from app.models.knowledge import (
    AccessClassification, ApprovalStatus, ClaimReviewStatus, DocumentCategory, DocumentStatus, EntityType,
    KnowledgeSourceType, ProvenanceClass, TrustClass, UsagePermission,
)
from app.schemas.knowledge import (
    ChunkRead, DocumentRead, JobRead, ReviewRequest, SourceCreate, SourceRead, UploadResponse, slugify,
)

router = APIRouter()

Editor = Depends(require_roles(Role.KNOWLEDGE_EDITOR))
Reviewer = Depends(require_roles(Role.KNOWLEDGE_REVIEWER))
AnyKnowledgeUser = Depends(require_roles(Role.KNOWLEDGE_EDITOR, Role.KNOWLEDGE_REVIEWER))

# Multipart framing overhead allowed on top of the file limit when pre-checking Content-Length.
_MULTIPART_SLACK = 64 * 1024


def _checked_url(value: Optional[str]) -> Optional[str]:
    from app.core.exceptions import DomainValidationError
    from app.schemas.knowledge import validate_http_url

    if not value:
        return None
    try:
        return validate_http_url(value)
    except ValueError as exc:
        raise DomainValidationError(str(exc), {"field": "source_url"})


def _svc(db: AsyncSession = Depends(get_async_db)) -> KnowledgeService:
    return KnowledgeService(db)


# ------------------------------------------------------------------ sources
@router.post("/sources", response_model=SourceRead, status_code=status.HTTP_201_CREATED)
async def create_source(body: SourceCreate, svc: KnowledgeService = Depends(_svc), user: Principal = Editor):
    """Register a knowledge source (website, blog, document container …) in a brand scope."""
    return await svc.create_source(body, user)


@router.get("/sources", response_model=List[SourceRead])
async def list_sources(
    scope: Optional[str] = Query(None, description="'corporate' or 'product:<slug>'"),
    source_type: Optional[KnowledgeSourceType] = None,
    approval_status: Optional[ApprovalStatus] = None,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    svc: KnowledgeService = Depends(_svc),
    user: Principal = AnyKnowledgeUser,
):
    return await svc.list_sources(user, scope, source_type, approval_status, limit, offset)


@router.get("/sources/{source_id}", response_model=SourceRead)
async def get_source(source_id: uuid.UUID, svc: KnowledgeService = Depends(_svc), user: Principal = AnyKnowledgeUser):
    return await svc.get_source(source_id, user)


@router.post("/sources/{source_id}/approve", response_model=SourceRead)
async def approve_source(
    source_id: uuid.UUID, body: ReviewRequest = ReviewRequest(),
    svc: KnowledgeService = Depends(_svc), user: Principal = Reviewer,
):
    """Approve a source (reviewer role; the creator cannot review their own source)."""
    return await svc.review_source(source_id, user, True, body.comment)


@router.post("/sources/{source_id}/reject", response_model=SourceRead)
async def reject_source(
    source_id: uuid.UUID, body: ReviewRequest, svc: KnowledgeService = Depends(_svc), user: Principal = Reviewer,
):
    return await svc.review_source(source_id, user, False, body.comment)


# ------------------------------------------------------------------ documents
@router.post("/documents/upload", response_model=UploadResponse, status_code=status.HTTP_202_ACCEPTED)
async def upload_document(
    request: Request,
    file: UploadFile = File(..., description="PDF, DOCX, TXT or Markdown"),
    scope: Optional[str] = Form(None, description="'corporate' or 'product:<slug>' (required without source_id)"),
    source_id: Optional[uuid.UUID] = Form(None),
    title: Optional[str] = Form(None, max_length=300),
    access_classification: AccessClassification = Form(AccessClassification.INTERNAL),
    document_category: Optional[DocumentCategory] = Form(None),
    client_entity_id: Optional[uuid.UUID] = Form(None, description="A registered CLIENT entity in the same brand scope"),
    industry: Optional[str] = Form(None, max_length=100),
    document_date: Optional[date] = Form(None, description="Date OF the document (not the upload date)"),
    version_label: Optional[str] = Form(None, max_length=100),
    source_url: Optional[str] = Form(None, max_length=2048),
    usage_permission: UsagePermission = Form(UsagePermission.UNDETERMINED, description="Only restrictive values; "
                                             "EXTERNAL_MARKETING_OK is granted later by a reviewer"),
    svc: KnowledgeService = Depends(_svc),
    user: Principal = Editor,
) -> UploadResponse:
    """Validate and store the original, create the document + ingestion job and queue processing.

    Extraction/cleaning/chunking happen in the Celery worker; poll ``GET /knowledge/jobs/{job_id}``.
    """
    limit = settings.INGESTION_MAX_UPLOAD_BYTES
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > limit + _MULTIPART_SLACK:
        raise PayloadTooLargeError(f"Request exceeds the maximum upload size of {limit} bytes.", {"limit_bytes": limit})
    data, sha256 = await read_upload(file, limit)
    doc, job = await svc.upload_document(
        filename=file.filename or "upload", declared_type=file.content_type, data=data, sha256=sha256, p=user,
        scope=scope, source_id=source_id, title=title, access_classification=access_classification,
        governance=dict(
            document_category=document_category, client_entity_id=client_entity_id, usage_permission=usage_permission,
            industry=(slugify(industry) or None) if industry else None, document_date=document_date,
            version_label=version_label, source_url=_checked_url(source_url)),
    )
    return UploadResponse(
        job_id=job.id, document_id=doc.id, source_id=doc.source_id, job_status=job.status,
        document_status=doc.status, error_code=job.error_code,
    )


async def _with_job(svc: KnowledgeService, doc) -> DocumentRead:
    latest = (await svc.latest_jobs([doc.id])).get(doc.id)
    out = DocumentRead.model_validate(doc)
    out.latest_job = JobRead.model_validate(latest) if latest else None
    return out


@router.get("/documents", response_model=List[DocumentRead])
async def list_documents(
    scope: Optional[str] = Query(None),
    source_id: Optional[uuid.UUID] = None,
    status_: Optional[DocumentStatus] = Query(None, alias="status"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    category: Optional[DocumentCategory] = None,
    client_entity_id: Optional[uuid.UUID] = None,
    industry: Optional[str] = None,
    provenance: Optional[ProvenanceClass] = None,
    usage_permission: Optional[UsagePermission] = None,
    approval_status: Optional[ApprovalStatus] = None,
    superseded: Optional[bool] = Query(None, description="true = historical only, false = current only, omitted = all"),
    svc: KnowledgeService = Depends(_svc),
    user: Principal = AnyKnowledgeUser,
):
    docs = await svc.list_documents(
        user, scope, source_id, status_, limit, offset, category.value if category else None, client_entity_id,
        slugify(industry) if industry else None, provenance.value if provenance else None,
        usage_permission.value if usage_permission else None, superseded,
        approval_status.value if approval_status else None)
    jobs = await svc.latest_jobs([d.id for d in docs])
    out = []
    for d in docs:
        item = DocumentRead.model_validate(d)
        item.latest_job = JobRead.model_validate(jobs[d.id]) if d.id in jobs else None
        out.append(item)
    return out


@router.get("/documents/{document_id}", response_model=DocumentRead)
async def get_document(document_id: uuid.UUID, svc: KnowledgeService = Depends(_svc), user: Principal = AnyKnowledgeUser):
    return await _with_job(svc, await svc.get_document(document_id, user))


@router.get("/documents/{document_id}/chunks", response_model=List[ChunkRead])
async def list_document_chunks(
    document_id: uuid.UUID,
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    svc: KnowledgeService = Depends(_svc),
    user: Principal = AnyKnowledgeUser,
):
    """Chunks of a processed document (untrusted source text; no embeddings yet)."""
    return await svc.list_chunks(document_id, user, limit, offset)


# ------------------------------------------------------------------ jobs
@router.get("/jobs/{job_id}", response_model=JobRead)
async def get_job(job_id: uuid.UUID, svc: KnowledgeService = Depends(_svc), user: Principal = AnyKnowledgeUser):
    return await svc.get_job(job_id, user)


@router.post("/jobs/{job_id}/retry", response_model=JobRead, status_code=status.HTTP_202_ACCEPTED)
async def retry_job(job_id: uuid.UUID, svc: KnowledgeService = Depends(_svc), user: Principal = Editor):
    """Re-queue a FAILED (or stuck) job. Retries never duplicate documents or chunks."""
    return await svc.retry_job(job_id, user)


# ====================================================================== public web crawling (Milestone 3B)
from app.brain.knowledge.crawl_service import CrawlService  # noqa: E402
from app.schemas.knowledge import (  # noqa: E402
    ConflictRead, CrawlConfigUpdate, CrawlJobRead, CrawlRequest, ReingestResponse, RevisionRead,
    SourceEventRead, WebPageDetail, WebPageRead,
)


def _crawl_svc(db: AsyncSession = Depends(get_async_db)) -> CrawlService:
    return CrawlService(db)


def _job_read(job) -> CrawlJobRead:
    from app.brain.crawler.recovery import job_is_stale

    out = CrawlJobRead.model_validate(job)
    out.stale = job_is_stale(job)
    return out


@router.post("/sources/{source_id}/crawl", response_model=CrawlJobRead, status_code=status.HTTP_202_ACCEPTED)
async def crawl_source(
    source_id: uuid.UUID, body: CrawlRequest = CrawlRequest(),
    svc: CrawlService = Depends(_crawl_svc), user: Principal = Editor,
):
    """Queue a crawl of an APPROVED public source. Only the source's own domain is crawled.
    A stale active crawl (dead worker / lost message) is abandoned automatically and replaced."""
    return _job_read(await svc.start_crawl(source_id, user, body))


@router.put("/sources/{source_id}/crawl-config", response_model=SourceRead)
async def update_crawl_config(source_id: uuid.UUID, body: CrawlConfigUpdate,
                              svc: CrawlService = Depends(_crawl_svc), user: Principal = Reviewer):
    """Reviewer-only, audited: enable/disable JS rendering and set the exact extra hosts the renderer may load from.

    Only ``render_js`` and ``render_allowed_hosts`` can change; every other crawl setting is preserved. A review
    comment is mandatory. Refused while a crawl is queued or running. Each change appends an immutable audit event
    (actor, time, previous and new configuration, comment); read them with GET /sources/{id}/events."""
    return await svc.update_crawl_config(source_id, user, body)


@router.get("/sources/{source_id}/events", response_model=List[SourceEventRead])
async def list_source_events(source_id: uuid.UUID, limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
                             svc: CrawlService = Depends(_crawl_svc), user: Principal = AnyKnowledgeUser):
    """Append-only audit trail of security-relevant source changes, newest first."""
    return await svc.list_source_events(source_id, user, limit, offset)


@router.post("/crawl", response_model=CrawlJobRead, status_code=status.HTTP_202_ACCEPTED)
async def start_crawl(body: CrawlRequest, svc: CrawlService = Depends(_crawl_svc), user: Principal = Editor):
    """Same as /sources/{id}/crawl with the source in the body (seed URLs must be on that source's domain)."""
    if body.source_id is None:
        from app.core.exceptions import DomainValidationError

        raise DomainValidationError("source_id is required: crawls are only allowed for domains in the source registry.")
    return _job_read(await svc.start_crawl(body.source_id, user, body))


@router.get("/crawl-jobs/{job_id}", response_model=CrawlJobRead)
async def get_crawl_job(job_id: uuid.UUID, svc: CrawlService = Depends(_crawl_svc), user: Principal = AnyKnowledgeUser):
    return _job_read(await svc.get_crawl_job(job_id, user))


@router.post("/crawl-jobs/{job_id}/retry", response_model=CrawlJobRead, status_code=status.HTTP_202_ACCEPTED)
async def retry_crawl_job(job_id: uuid.UUID, svc: CrawlService = Depends(_crawl_svc), user: Principal = Editor):
    """Re-queue a FAILED or STALE crawl job (atomic; capped by max_attempts; one active crawl per source).
    Healthy active jobs and finished jobs are refused with 409."""
    return _job_read(await svc.retry_crawl_job(job_id, user))


@router.get("/sources/{source_id}/pages", response_model=List[WebPageRead])
async def list_source_pages(
    source_id: uuid.UUID,
    status_: Optional[str] = Query(None, alias="status", description="DISCOVERED|INGESTED|UNCHANGED|SKIPPED|BLOCKED|FAILED"),
    limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
    svc: CrawlService = Depends(_crawl_svc), user: Principal = AnyKnowledgeUser,
):
    return await svc.list_pages(source_id, user, status_, limit, offset)


@router.get("/pages/{page_id}", response_model=WebPageDetail)
async def get_page(page_id: uuid.UUID, svc: CrawlService = Depends(_crawl_svc), user: Principal = AnyKnowledgeUser):
    """A crawled page with its provenance metadata and full revision history."""
    page, src, revisions = await svc.get_page(page_id, user)
    detail = WebPageDetail.model_validate(page)
    detail.page_metadata = page.page_metadata
    detail.revisions = [RevisionRead.model_validate(r) for r in revisions]
    detail.source_trust_class = TrustClass(src.trust_class) if src.trust_class else None
    detail.source_origin = None if src.trust_class is None else (
        "THIRD_PARTY" if src.trust_class == "THIRD_PARTY" else "OFFICIAL")
    return detail


@router.post("/pages/{page_id}/reingest", response_model=ReingestResponse, status_code=status.HTTP_202_ACCEPTED)
async def reingest_page(
    page_id: uuid.UUID, force: bool = Query(False, description="Also regenerate chunks when content is unchanged"),
    svc: CrawlService = Depends(_crawl_svc), user: Principal = Editor,
):
    """Re-fetch one page (robots, rate limits and approvals still apply). Unchanged content is skipped unless force."""
    page, task_id = await svc.reingest_page(page_id, user, force)
    return ReingestResponse(page_id=page.id, task_id=task_id, queued=True, force=force)


@router.get("/conflicts", response_model=List[ConflictRead])
async def list_conflicts(
    scope: Optional[str] = Query(None), status_: Optional[str] = Query(None, alias="status", description="OPEN|CLEARED"),
    limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
    subject_type: Optional[str] = Query(None, description="COMPANY | CLIENT | PRODUCT | INDUSTRY"),
    svc: CrawlService = Depends(_crawl_svc), user: Principal = AnyKnowledgeUser,
):
    """Statistics that DIFFER between current documents about the SAME subject (company, a client, a product or an
    industry). Flagged for review; no value is chosen."""
    return await svc.list_conflicts(user, scope, status_, limit, offset, subject_type)


@router.post("/documents/{document_id}/approve", response_model=DocumentRead)
async def approve_document(
    document_id: uuid.UUID, body: ReviewRequest = ReviewRequest(),
    svc: KnowledgeService = Depends(_svc), user: Principal = Reviewer,
):
    """Approve ingested content (crawled content is never auto-approved; the creator cannot approve their own)."""
    return await _with_job(svc, await svc.review_document(document_id, user, True, body.comment))


@router.post("/documents/{document_id}/reject", response_model=DocumentRead)
async def reject_document(
    document_id: uuid.UUID, body: ReviewRequest, svc: KnowledgeService = Depends(_svc), user: Principal = Reviewer,
):
    return await _with_job(svc, await svc.review_document(document_id, user, False, body.comment))


# ====================================================================== knowledge governance (migration 0008)
from app.brain.knowledge.governance import GovernanceService  # noqa: E402
from app.brain.retrieval import Audience, EvidenceQuery, SupersededMode, retrieve_evidence  # noqa: E402
from app.schemas.knowledge import (  # noqa: E402
    ClaimResolve, ClaimReviewRead, DocumentMetadataUpdate, EntityCreate, EntityRead, EntityUpdate, SourceAccessUpdate,
    SupersedeRequest, UnsupersedeRequest, UsagePermissionUpdate,
)


def _gov(db: AsyncSession = Depends(get_async_db)) -> GovernanceService:
    return GovernanceService(db)


@router.post("/entities", response_model=EntityRead, status_code=status.HTTP_201_CREATED)
async def create_entity(body: EntityCreate, svc: GovernanceService = Depends(_gov), user: Principal = Editor):
    """Register the company, a client or a product. Claim attribution only ever recognises registered names."""
    return await svc.create_entity(body, user)


@router.get("/entities", response_model=List[EntityRead])
async def list_entities(scope: Optional[str] = None, entity_type: Optional[EntityType] = None,
                        limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0),
                        svc: GovernanceService = Depends(_gov), user: Principal = AnyKnowledgeUser):
    return await svc.list_entities(scope, entity_type, limit, offset)


@router.get("/entities/{entity_id}", response_model=EntityRead)
async def get_entity(entity_id: uuid.UUID, svc: GovernanceService = Depends(_gov), user: Principal = AnyKnowledgeUser):
    return await svc.get_entity(entity_id)


@router.put("/entities/{entity_id}", response_model=EntityRead)
async def update_entity(entity_id: uuid.UUID, body: EntityUpdate, svc: GovernanceService = Depends(_gov), user: Principal = Editor):
    return await svc.update_entity(entity_id, body, user)


@router.patch("/documents/{document_id}/metadata", response_model=DocumentRead)
async def update_document_metadata(document_id: uuid.UUID, body: DocumentMetadataUpdate, svc: GovernanceService = Depends(_gov),
                                   ksvc: KnowledgeService = Depends(_svc), user: Principal = Editor):
    """Category, client entity, industry, document date, version label, source URL. Changing the client or industry
    re-attributes the document's claims."""
    return await _with_job(ksvc, await svc.update_metadata(document_id, body, user))


@router.post("/documents/{document_id}/usage-permission", response_model=DocumentRead)
async def set_usage_permission(document_id: uuid.UUID, body: UsagePermissionUpdate, svc: GovernanceService = Depends(_gov),
                               ksvc: KnowledgeService = Depends(_svc), user: Principal = AnyKnowledgeUser):
    """Separate from approval. Granting EXTERNAL_MARKETING_OK needs a reviewer who is not the creator, a written note and a
    PUBLIC source. Any editor may set a more restrictive value."""
    return await _with_job(ksvc, await svc.set_usage_permission(document_id, body, user))


@router.post("/documents/{document_id}/supersedes", response_model=List[DocumentRead])
async def supersede_documents(document_id: uuid.UUID, body: SupersedeRequest, svc: GovernanceService = Depends(_gov),
                              ksvc: KnowledgeService = Depends(_svc), user: Principal = Reviewer):
    """THIS (approved, processed) document replaces older ones. Old versions stay available as history and are excluded
    from default retrieval. Returns the replacement followed by the superseded documents."""
    new, olds = await svc.supersede(document_id, body, user)
    return [await _with_job(ksvc, d) for d in [new, *olds]]


@router.post("/documents/{document_id}/unsupersede", response_model=DocumentRead)
async def unsupersede_document(document_id: uuid.UUID, body: UnsupersedeRequest = UnsupersedeRequest(),
                               svc: GovernanceService = Depends(_gov), ksvc: KnowledgeService = Depends(_svc),
                               user: Principal = Reviewer):
    return await _with_job(ksvc, await svc.unsupersede(document_id, body.reason, user))


@router.post("/sources/{source_id}/access-classification", response_model=SourceRead)
async def set_source_access(source_id: uuid.UUID, body: SourceAccessUpdate, svc: GovernanceService = Depends(_gov),
                            user: Principal = Reviewer):
    """Reclassify who may see a source (e.g. CONFIDENTIAL until a client approves, then PUBLIC)."""
    return await svc.set_source_access(source_id, body, user)


@router.get("/claims/review", response_model=List[ClaimReviewRead])
async def list_claim_reviews(scope: Optional[str] = None,
                             status_: Optional[ClaimReviewStatus] = Query(None, alias="status"),
                             limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0),
                             svc: GovernanceService = Depends(_gov), user: Principal = AnyKnowledgeUser):
    """Claims whose subject could not be determined (never put into a conflict until a human decides)."""
    return await svc.list_claim_reviews(user, scope, status_, limit, offset)


@router.post("/claims/{claim_id}/resolve", response_model=ClaimReviewRead)
async def resolve_claim(claim_id: uuid.UUID, body: ClaimResolve, svc: GovernanceService = Depends(_gov), user: Principal = Reviewer):
    return await svc.resolve_claim(claim_id, body, user)


@router.get("/evidence")
async def get_evidence(
    scope: str = Query(..., description="'corporate' or 'product:<slug>' (retrieval never crosses brand scopes)"),
    audience: Audience = Audience.EXTERNAL_MARKETING,
    provenance: Optional[List[ProvenanceClass]] = Query(None),
    category: Optional[List[DocumentCategory]] = Query(None),
    client_entity_id: Optional[uuid.UUID] = None,
    industry: Optional[str] = None,
    approval_status: Optional[List[ApprovalStatus]] = Query(None, description="INTERNAL audience only"),
    usage_permission: Optional[List[UsagePermission]] = Query(None, description="INTERNAL audience only"),
    access: Optional[List[AccessClassification]] = Query(None, description="INTERNAL audience only"),
    superseded: SupersededMode = Query(SupersededMode.EXCLUDE, description="INCLUDE/ONLY: INTERNAL audience only"),
    limit: int = Query(50, ge=1, le=500), offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_async_db), user: Principal = AnyKnowledgeUser,
):
    """Governed, citation-ready chunks. EXTERNAL_MARKETING (default) is fail-closed and cannot be relaxed."""
    query = EvidenceQuery(
        scope=scope, audience=audience, provenance=set(provenance) if provenance else None,
        categories=set(category) if category else None, client_entity_id=client_entity_id,
        industry=slugify(industry) if industry else None, limit=limit, offset=offset, superseded=superseded,
    )
    if approval_status:
        query.approval_statuses = set(approval_status)
    if usage_permission:
        query.usage_permissions = set(usage_permission)
    if access:
        query.access = set(access)
    items = await retrieve_evidence(db, query, user)
    return [{"chunk_id": str(i.chunk_id), "chunk_index": i.chunk_index, "content": i.content, "heading_path": i.heading_path,
             "page_start": i.page_start, "page_end": i.page_end, "provenance_class": i.provenance_class,
             "document": i.document, "citation": i.citation} for i in items]
