"""Knowledge ingestion models (Milestone 3): sources, documents, chunks and ingestion jobs.

Scope isolation is enforced in the schema: documents and chunks carry ``scope_key`` and reference
their parent through a composite foreign key, so a row can never sit in a different brand scope
than its parent. Original files are never stored in PostgreSQL, only a storage key.
"""
import enum
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional

from datetime import date

from sqlalchemy import (
    BigInteger, Boolean, CheckConstraint, Date, DateTime, ForeignKey, ForeignKeyConstraint, Index, Integer, String,
    Text, UniqueConstraint, text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base, TimestampMixin, UUIDMixin


class KnowledgeSourceType(str, enum.Enum):
    COMPANY_WEBSITE = "COMPANY_WEBSITE"
    PRODUCT_WEBSITE = "PRODUCT_WEBSITE"
    BLOG = "BLOG"
    PDF_DOCUMENT = "PDF_DOCUMENT"
    DOCX_DOCUMENT = "DOCX_DOCUMENT"
    TXT_DOCUMENT = "TXT_DOCUMENT"
    MARKDOWN_DOCUMENT = "MARKDOWN_DOCUMENT"
    INTERNAL_DOCUMENT = "INTERNAL_DOCUMENT"
    # Milestone 3B: public web sources
    CASE_STUDY = "CASE_STUDY"
    SOCIAL_CONTENT = "SOCIAL_CONTENT"
    THIRD_PARTY_ARTICLE = "THIRD_PARTY_ARTICLE"
    PUBLIC_REFERENCE = "PUBLIC_REFERENCE"


class TrustClass(str, enum.Enum):
    """Provenance class of a web source. Third-party content is never treated as verified company fact."""
    OFFICIAL_COMPANY = "OFFICIAL_COMPANY"
    OFFICIAL_PRODUCT = "OFFICIAL_PRODUCT"
    APPROVED_SOCIAL = "APPROVED_SOCIAL"
    THIRD_PARTY = "THIRD_PARTY"


class CrawlPolicy(str, enum.Enum):
    AUTO = "AUTO"                                    # may be crawled once the source is approved
    APPROVED_ACCESS_ONLY = "APPROVED_ACCESS_ONLY"    # e.g. LinkedIn: registered, never fetched automatically


class CrawlStatus(str, enum.Enum):
    NEVER_CRAWLED = "NEVER_CRAWLED"
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    COMPLETED_WITH_ERRORS = "COMPLETED_WITH_ERRORS"
    FAILED = "FAILED"


class UsagePermission(str, enum.Enum):
    """May this document be used as EXTERNAL marketing evidence? Independent of approval_status.

    Only EXTERNAL_MARKETING_OK ever qualifies; the default is UNDETERMINED (fail closed)."""
    INTERNAL_ONLY = "INTERNAL_ONLY"
    EXTERNAL_MARKETING_OK = "EXTERNAL_MARKETING_OK"
    REQUIRES_CLIENT_APPROVAL = "REQUIRES_CLIENT_APPROVAL"
    UNDETERMINED = "UNDETERMINED"


class ProvenanceClass(str, enum.Enum):
    PUBLIC_CRAWLED = "PUBLIC_CRAWLED"      # fetched from public web pages by the crawler
    INTERNAL_CURATED = "INTERNAL_CURATED"  # curated by Evolutyz and uploaded


class DocumentCategory(str, enum.Enum):
    CLIENT_CASE_STUDY = "CLIENT_CASE_STUDY"
    COMPANY_INFORMATION = "COMPANY_INFORMATION"
    PRODUCT_INFORMATION = "PRODUCT_INFORMATION"
    SERVICE_INFORMATION = "SERVICE_INFORMATION"
    INDUSTRY_INFORMATION = "INDUSTRY_INFORMATION"
    THOUGHT_LEADERSHIP = "THOUGHT_LEADERSHIP"
    MARKETING_COLLATERAL = "MARKETING_COLLATERAL"
    OTHER = "OTHER"


class EntityType(str, enum.Enum):
    COMPANY = "COMPANY"
    CLIENT = "CLIENT"
    PRODUCT = "PRODUCT"


class ClaimSubjectType(str, enum.Enum):
    COMPANY = "COMPANY"
    CLIENT = "CLIENT"
    PRODUCT = "PRODUCT"
    INDUSTRY = "INDUSTRY"
    AMBIGUOUS = "AMBIGUOUS"   # could not be attributed from registered entities / document metadata: needs review


class ClaimReviewStatus(str, enum.Enum):
    NONE = "NONE"
    OPEN = "OPEN"
    RESOLVED = "RESOLVED"
    DISMISSED = "DISMISSED"


class AccessClassification(str, enum.Enum):
    PUBLIC = "PUBLIC"
    INTERNAL = "INTERNAL"
    CONFIDENTIAL = "CONFIDENTIAL"
    RESTRICTED = "RESTRICTED"


class ApprovalStatus(str, enum.Enum):
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"


class DocumentStatus(str, enum.Enum):
    PENDING = "PENDING"        # stored, not yet processed
    PROCESSING = "PROCESSING"
    PROCESSED = "PROCESSED"    # text extracted, cleaned, chunked and persisted
    FAILED = "FAILED"


class JobStatus(str, enum.Enum):
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


ACTIVE_JOB_STATUSES = (JobStatus.QUEUED.value, JobStatus.RUNNING.value)


def _in(column: str, enum_cls) -> str:
    return f"{column} IN ({', '.join(repr(m.value) for m in enum_cls)})"


class KnowledgeSource(UUIDMixin, TimestampMixin, Base):
    __tablename__ = "knowledge_sources"
    __table_args__ = (
        UniqueConstraint("id", "scope_key", name="uq_knowledge_sources_id_scope"),  # target of composite FKs
        CheckConstraint(_in("source_type", KnowledgeSourceType), name="ck_knowledge_sources_type"),
        CheckConstraint(_in("access_classification", AccessClassification), name="ck_knowledge_sources_access"),
        CheckConstraint(_in("approval_status", ApprovalStatus), name="ck_knowledge_sources_approval"),
        CheckConstraint("trust_class IS NULL OR " + _in("trust_class", TrustClass), name="ck_knowledge_sources_trust_class"),
        CheckConstraint(_in("crawl_policy", CrawlPolicy), name="ck_knowledge_sources_crawl_policy"),
        CheckConstraint(_in("crawl_status", CrawlStatus), name="ck_knowledge_sources_crawl_status"),
        CheckConstraint("scope_type IN ('corporate', 'product')", name="ck_knowledge_sources_scope_type"),
        CheckConstraint(
            "(scope_type = 'corporate' AND product_key IS NULL) OR (scope_type = 'product' AND product_key IS NOT NULL)",
            name="ck_knowledge_sources_scope_product_key",
        ),
        Index("ix_knowledge_sources_scope_approval", "scope_key", "approval_status"),
        Index("ix_knowledge_sources_type", "source_type"),
        Index("ix_knowledge_sources_domain", "domain"),
    )

    title: Mapped[str] = mapped_column(String(300), nullable=False)
    source_type: Mapped[str] = mapped_column(String(30), nullable=False)
    source_url: Mapped[Optional[str]] = mapped_column(String(2048), nullable=True)
    # Storage key of the primary file for sources created implicitly by a single upload.
    file_reference: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)

    scope_key: Mapped[str] = mapped_column(String(100), nullable=False)  # "corporate" | "product:<slug>"
    scope_type: Mapped[str] = mapped_column(String(20), nullable=False)
    product_key: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)

    access_classification: Mapped[str] = mapped_column(
        String(20), nullable=False, default=AccessClassification.INTERNAL.value
    )
    approval_status: Mapped[str] = mapped_column(String(20), nullable=False, default=ApprovalStatus.PENDING.value)
    reviewed_by: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    reviewed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    review_comment: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # --- Milestone 3B: public-web provenance and crawl state (all nullable/defaulted for non-web sources)
    trust_class: Mapped[Optional[str]] = mapped_column(String(30), nullable=True)
    domain: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)   # host of source_url, lowercase
    crawl_policy: Mapped[str] = mapped_column(String(30), nullable=False, default=CrawlPolicy.AUTO.value,
                                              server_default=text("'AUTO'"))
    crawl_config: Mapped[Optional[Dict[str, Any]]] = mapped_column(JSONB, nullable=True)
    crawl_status: Mapped[str] = mapped_column(String(30), nullable=False, default=CrawlStatus.NEVER_CRAWLED.value,
                                              server_default=text("'NEVER_CRAWLED'"))
    crawl_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    last_crawled_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    last_successful_ingestion_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    created_by: Mapped[str] = mapped_column(String(100), nullable=False)


class SourceEventType(str, enum.Enum):
    CRAWL_CONFIG_UPDATED = "CRAWL_CONFIG_UPDATED"


class KnowledgeSourceEvent(UUIDMixin, Base):
    """Append-only audit trail of security-relevant source changes (UPDATE and DELETE are blocked by a trigger).

    ``previous_config`` / ``new_config`` are the full ``crawl_config`` JSON before and after the change. The FK is
    RESTRICT, so a source that has audit history cannot be deleted.
    """

    __tablename__ = "knowledge_source_events"
    __table_args__ = (
        Index("ix_knowledge_source_events_source", "source_id", "seq"),
        Index("uq_knowledge_source_events_seq", "seq", unique=True),
        CheckConstraint(_in("event_type", SourceEventType), name="ck_knowledge_source_events_type"),
        CheckConstraint(
            "event_type <> 'CRAWL_CONFIG_UPDATED' OR (comment IS NOT NULL AND length(btrim(comment)) > 0 "
            "AND new_config IS NOT NULL)",
            name="ck_knowledge_source_events_config_complete"),
    )

    # Database-generated, strictly increasing: the authoritative order (created_at can tie within a transaction).
    seq: Mapped[int] = mapped_column(
        BigInteger, server_default=text("nextval('knowledge_source_events_seq_seq')"), nullable=False)
    source_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("knowledge_sources.id", ondelete="RESTRICT"), nullable=False)
    event_type: Mapped[str] = mapped_column(String(40), nullable=False)
    actor_id: Mapped[str] = mapped_column(String(100), nullable=False)
    previous_config: Mapped[Optional[Dict[str, Any]]] = mapped_column(JSONB, nullable=True)
    new_config: Mapped[Optional[Dict[str, Any]]] = mapped_column(JSONB, nullable=True)
    comment: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False)


class Document(UUIDMixin, TimestampMixin, Base):
    __tablename__ = "documents"
    __table_args__ = (
        ForeignKeyConstraint(
            ["source_id", "scope_key"], ["knowledge_sources.id", "knowledge_sources.scope_key"],
            name="fk_documents_source_scope", ondelete="RESTRICT",
        ),
        UniqueConstraint("id", "scope_key", name="uq_documents_id_scope"),
        # Identical content may exist once per brand scope (but may exist in several scopes).
        UniqueConstraint("scope_key", "content_hash", name="uq_documents_scope_content_hash"),
        CheckConstraint(_in("status", DocumentStatus), name="ck_documents_status"),
        CheckConstraint("size_bytes > 0", name="ck_documents_size_positive"),
        CheckConstraint(_in("approval_status", ApprovalStatus), name="ck_documents_approval"),
        CheckConstraint(_in("usage_permission", UsagePermission), name="ck_documents_usage_permission"),
        CheckConstraint(_in("provenance_class", ProvenanceClass), name="ck_documents_provenance_class"),
        CheckConstraint("document_category IS NULL OR " + _in("document_category", DocumentCategory),
                        name="ck_documents_category"),
        CheckConstraint("superseded_by_id IS NULL OR superseded_by_id <> id", name="ck_documents_not_self_superseded"),
        CheckConstraint("superseded_by_id IS NULL OR superseded_at IS NOT NULL", name="ck_documents_superseded_consistent"),
        # Same-scope guarantees for the governance references.
        ForeignKeyConstraint(["client_entity_id", "scope_key"], ["knowledge_entities.id", "knowledge_entities.scope_key"],
                             name="fk_documents_client_entity_scope", ondelete="RESTRICT"),
        ForeignKeyConstraint(["superseded_by_id", "scope_key"], ["documents.id", "documents.scope_key"],
                             name="fk_documents_superseded_by_scope", ondelete="SET NULL (superseded_by_id)"),
        Index("ix_documents_source", "source_id"),
        Index("ix_documents_scope_status", "scope_key", "status"),
        Index("ix_documents_scope_permission", "scope_key", "usage_permission"),
        Index("ix_documents_provenance_class", "provenance_class"),
        Index("ix_documents_category", "document_category"),
        Index("ix_documents_client_entity", "client_entity_id"),
        Index("ix_documents_superseded_by", "superseded_by_id"),
    )

    source_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    scope_key: Mapped[str] = mapped_column(String(100), nullable=False)

    title: Mapped[str] = mapped_column(String(300), nullable=False)
    original_filename: Mapped[str] = mapped_column(String(255), nullable=False)  # metadata only, never a path
    file_kind: Mapped[str] = mapped_column(String(20), nullable=False)           # PDF | DOCX | TXT | MARKDOWN
    content_type: Mapped[str] = mapped_column(String(150), nullable=False)       # detected, not client-declared
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)        # SHA-256 hex of original bytes
    storage_backend: Mapped[str] = mapped_column(String(20), nullable=False)
    storage_key: Mapped[str] = mapped_column(String(512), nullable=False)

    status: Mapped[str] = mapped_column(String(20), nullable=False, default=DocumentStatus.PENDING.value)
    page_count: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    char_count: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    chunk_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    error_code: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    extraction_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    doc_metadata: Mapped[Dict[str, Any]] = mapped_column("metadata", JSONB, nullable=False, default=dict)
    processed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    # Milestone 3B: content is never auto-approved; superseded versions are kept, not overwritten.
    approval_status: Mapped[str] = mapped_column(String(20), nullable=False, default=ApprovalStatus.PENDING.value,
                                                 server_default=text("'PENDING'"))
    reviewed_by: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    reviewed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    review_comment: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    superseded_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    # --- Knowledge governance (migration 0008)
    usage_permission: Mapped[str] = mapped_column(String(30), nullable=False, default=UsagePermission.UNDETERMINED.value,
                                                  server_default=text("'UNDETERMINED'"))
    usage_permission_set_by: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    usage_permission_set_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    usage_permission_note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    provenance_class: Mapped[str] = mapped_column(String(20), nullable=False, default=ProvenanceClass.INTERNAL_CURATED.value,
                                                  server_default=text("'INTERNAL_CURATED'"))
    document_category: Mapped[Optional[str]] = mapped_column(String(30), nullable=True)
    client_entity_id: Mapped[Optional[uuid.UUID]] = mapped_column(UUID(as_uuid=True), nullable=True)
    industry: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)           # normalised slug
    document_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)            # date OF the document
    version_label: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    source_url: Mapped[Optional[str]] = mapped_column(String(2048), nullable=True)        # original source URL
    superseded_by_id: Mapped[Optional[uuid.UUID]] = mapped_column(UUID(as_uuid=True), nullable=True)
    supersession_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    created_by: Mapped[str] = mapped_column(String(100), nullable=False)


class KnowledgeEntity(UUIDMixin, TimestampMixin, Base):
    """Registry of the company, its clients and its products. Documents and claims reference entities from here;
    mappings are never inferred for names that are not registered."""

    __tablename__ = "knowledge_entities"
    __table_args__ = (
        UniqueConstraint("id", "scope_key", name="uq_knowledge_entities_id_scope"),
        UniqueConstraint("scope_key", "entity_type", "slug", name="uq_knowledge_entities_scope_type_slug"),
        CheckConstraint(_in("entity_type", EntityType), name="ck_knowledge_entities_type"),
        Index("ix_knowledge_entities_scope_type", "scope_key", "entity_type"),
    )

    scope_key: Mapped[str] = mapped_column(String(100), nullable=False)
    entity_type: Mapped[str] = mapped_column(String(20), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    slug: Mapped[str] = mapped_column(String(100), nullable=False)
    aliases: Mapped[List[str]] = mapped_column(JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb"))
    created_by: Mapped[str] = mapped_column(String(100), nullable=False)


class DocumentChunk(UUIDMixin, Base):
    __tablename__ = "document_chunks"
    __table_args__ = (
        ForeignKeyConstraint(
            ["document_id", "scope_key"], ["documents.id", "documents.scope_key"],
            name="fk_document_chunks_document_scope", ondelete="CASCADE",
        ),
        UniqueConstraint("document_id", "chunk_index", name="uq_document_chunks_document_index"),
        CheckConstraint("chunk_index >= 0", name="ck_document_chunks_index"),
        CheckConstraint(_in("provenance_class", ProvenanceClass), name="ck_document_chunks_provenance_class"),
        Index("ix_document_chunks_scope", "scope_key"),
        Index("ix_document_chunks_provenance_class", "provenance_class"),
    )

    document_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    scope_key: Mapped[str] = mapped_column(String(100), nullable=False)
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    heading_path: Mapped[List[str]] = mapped_column(JSONB, nullable=False, default=list)
    page_start: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    page_end: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    char_count: Mapped[int] = mapped_column(Integer, nullable=False)
    token_estimate: Mapped[int] = mapped_column(Integer, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    chunk_metadata: Mapped[Dict[str, Any]] = mapped_column("metadata", JSONB, nullable=False, default=dict)
    # Inherited from the document when the chunk is created (provenance never changes). Mutable governance state
    # (approval, usage permission, supersession) is NOT copied: retrieval joins the document at query time.
    provenance_class: Mapped[str] = mapped_column(String(20), nullable=False, default=ProvenanceClass.INTERNAL_CURATED.value,
                                                  server_default=text("'INTERNAL_CURATED'"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


class DocumentClaim(UUIDMixin, Base):
    """One extracted statistic/claim from a processed document, attributed to a SUBJECT (company, a registered
    client or product, an industry) or flagged AMBIGUOUS for human review. Conflicts are computed per subject."""

    __tablename__ = "document_claims"
    __table_args__ = (
        ForeignKeyConstraint(["document_id", "scope_key"], ["documents.id", "documents.scope_key"],
                             name="fk_document_claims_document_scope", ondelete="CASCADE"),
        CheckConstraint(_in("subject_type", ClaimSubjectType), name="ck_document_claims_subject_type"),
        CheckConstraint(_in("review_status", ClaimReviewStatus), name="ck_document_claims_review_status"),
        CheckConstraint("subject_type <> 'AMBIGUOUS' OR review_status <> 'NONE'", name="ck_document_claims_ambiguous_flagged"),
        Index("ix_document_claims_scope_metric", "scope_key", "metric"),
        Index("ix_document_claims_document", "document_id"),
        Index("ix_document_claims_scope_review", "scope_key", "review_status"),
    )

    document_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    scope_key: Mapped[str] = mapped_column(String(100), nullable=False)
    chunk_index: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    page: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    metric: Mapped[str] = mapped_column(String(50), nullable=False)
    value: Mapped[int] = mapped_column(BigInteger, nullable=False)
    at_least: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("false"))
    snippet: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    subject_type: Mapped[str] = mapped_column(String(20), nullable=False)
    subject_key: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    subject_label: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    attribution: Mapped[str] = mapped_column(String(40), nullable=False)       # how the subject was determined
    ambiguity_reason: Mapped[Optional[str]] = mapped_column(String(60), nullable=True)
    review_status: Mapped[str] = mapped_column(String(12), nullable=False, default="NONE", server_default=text("'NONE'"))
    resolved_subject_type: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    resolved_subject_key: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    resolved_subject_label: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    resolved_by: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    resolved_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    review_note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=text("now()"))


class IngestionJob(UUIDMixin, TimestampMixin, Base):
    __tablename__ = "ingestion_jobs"
    __table_args__ = (
        CheckConstraint(_in("status", JobStatus), name="ck_ingestion_jobs_status"),
        CheckConstraint("attempts >= 0 AND max_attempts >= 1", name="ck_ingestion_jobs_attempts"),
        # At most one in-flight job per document: no parallel double-processing.
        Index(
            "uq_ingestion_jobs_one_active_per_document", "document_id", unique=True,
            postgresql_where=text("status IN ('QUEUED', 'RUNNING')"),
        ),
        Index("ix_ingestion_jobs_status", "status"),
        Index("ix_ingestion_jobs_document", "document_id"),
    )

    document_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("documents.id", ondelete="CASCADE"), nullable=False
    )
    status: Mapped[str] = mapped_column(String(20), nullable=False, default=JobStatus.QUEUED.value)
    stage: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)  # EXTRACTING|CLEANING|CHUNKING|PERSISTING|DONE
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False)
    error_code: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    celery_task_id: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    queued_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    started_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    # Non-fatal diagnostics on a job that still COMPLETED (e.g. a failed, isolated conflict-detection step).
    warnings: Mapped[List[Dict[str, Any]]] = mapped_column(JSONB, nullable=False, default=list,
                                                           server_default=text("'[]'::jsonb"))
    created_by: Mapped[str] = mapped_column(String(100), nullable=False)
