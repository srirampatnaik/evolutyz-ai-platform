"""Public-web ingestion models (Milestone 3B): crawl jobs, pages, page revisions, claim conflicts.

A crawled page becomes a normal ``documents`` row (Markdown), so the existing ingestion pipeline,
jobs and chunk tables are reused unchanged. ``web_page_revisions`` keeps every version of a page
(each pointing at its own document + the raw HTML evidence); nothing is overwritten.
"""
import enum
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional

from sqlalchemy import (
    BigInteger, Boolean, CheckConstraint, DateTime, ForeignKey, ForeignKeyConstraint, Index, Integer, String,
    Text, UniqueConstraint, text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base, TimestampMixin, UUIDMixin


class CrawlJobStatus(str, enum.Enum):
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    COMPLETED_WITH_ERRORS = "COMPLETED_WITH_ERRORS"
    FAILED = "FAILED"


class PageStatus(str, enum.Enum):
    DISCOVERED = "DISCOVERED"   # known, not fetched (e.g. found via sitemap / link from another source)
    INGESTED = "INGESTED"       # content accepted: a revision exists (queued or processed)
    UNCHANGED = "UNCHANGED"     # re-fetched, content hash identical -> nothing reprocessed
    SKIPPED = "SKIPPED"         # fetched but not ingestible (empty, noindex, duplicate, unsupported type ...)
    BLOCKED = "BLOCKED"         # robots.txt / access restriction / policy: never bypassed
    FAILED = "FAILED"           # transport or HTTP error; retried on the next crawl or via reingest


def _in(column: str, enum_cls) -> str:
    return f"{column} IN ({', '.join(repr(m.value) for m in enum_cls)})"


class CrawlJob(UUIDMixin, TimestampMixin, Base):
    __tablename__ = "crawl_jobs"
    __table_args__ = (
        CheckConstraint(_in("status", CrawlJobStatus), name="ck_crawl_jobs_status"),
        CheckConstraint("attempts >= 0 AND max_attempts >= 1", name="ck_crawl_jobs_attempts"),
        Index("uq_crawl_jobs_one_active_per_source", "source_id", unique=True,
              postgresql_where=text("status IN ('QUEUED', 'RUNNING')")),
        Index("ix_crawl_jobs_source", "source_id", "created_at"),
    )

    source_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("knowledge_sources.id", ondelete="CASCADE"), nullable=False)
    status: Mapped[str] = mapped_column(String(30), nullable=False, default=CrawlJobStatus.QUEUED.value)
    options: Mapped[Dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)   # resolved effective limits
    stats: Mapped[Dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)     # counters
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    error_code: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    celery_task_id: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    queued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=text("now()"))
    started_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    # Liveness (migration 0007): the worker that holds the lease beats `heartbeat_at`; recovery clears the
    # lease so a zombie worker is fenced out. `events` is the append-only recovery/retry log.
    heartbeat_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    lease_token: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=3, server_default=text("3"))
    events: Mapped[List[Dict[str, Any]]] = mapped_column(JSONB, nullable=False, default=list,
                                                         server_default=text("'[]'::jsonb"))
    created_by: Mapped[str] = mapped_column(String(100), nullable=False)


class WebPage(UUIDMixin, TimestampMixin, Base):
    __tablename__ = "web_pages"
    __table_args__ = (
        ForeignKeyConstraint(
            ["source_id", "scope_key"], ["knowledge_sources.id", "knowledge_sources.scope_key"],
            name="fk_web_pages_source_scope", ondelete="CASCADE"),
        UniqueConstraint("source_id", "url_hash", name="uq_web_pages_source_url"),
        CheckConstraint(_in("status", PageStatus), name="ck_web_pages_status"),
        Index("ix_web_pages_source_status", "source_id", "status"),
        Index("ix_web_pages_scope", "scope_key"),
        Index("ix_web_pages_content_hash", "content_hash"),
    )

    source_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    scope_key: Mapped[str] = mapped_column(String(100), nullable=False)
    url: Mapped[str] = mapped_column(String(2048), nullable=False)          # normalised original URL
    url_hash: Mapped[str] = mapped_column(String(64), nullable=False)       # sha256(url)
    domain: Mapped[str] = mapped_column(String(255), nullable=False)
    canonical_url: Mapped[Optional[str]] = mapped_column(String(2048), nullable=True)
    depth: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    discovered_via: Mapped[str] = mapped_column(String(20), nullable=False, default="SEED")

    status: Mapped[str] = mapped_column(String(20), nullable=False, default=PageStatus.DISCOVERED.value)
    http_status: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    error_code: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    fetch_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))

    title: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    meta_description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    author: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)
    published_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    modified_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    content_hash: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)  # sha256 of EXTRACTED content
    etag: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)
    last_modified_header: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)

    first_discovered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False,
                                                          server_default=text("now()"))
    last_fetched_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    last_successful_ingestion_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    last_changed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    current_document_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("documents.id", ondelete="SET NULL"), nullable=True)
    page_metadata: Mapped[Dict[str, Any]] = mapped_column("metadata", JSONB, nullable=False, default=dict)


class WebPageRevision(UUIDMixin, Base):
    """One version of a page. Documents of older revisions (and their chunks) are preserved."""

    __tablename__ = "web_page_revisions"
    __table_args__ = (
        UniqueConstraint("page_id", "revision_number", name="uq_web_page_revisions_page_number"),
        Index("uq_web_page_revisions_one_current", "page_id", unique=True, postgresql_where=text("is_current")),
        Index("ix_web_page_revisions_document", "document_id"),
    )

    page_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("web_pages.id", ondelete="CASCADE"), nullable=False)
    revision_number: Mapped[int] = mapped_column(Integer, nullable=False)
    document_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("documents.id", ondelete="RESTRICT"), nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    title: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    published_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    modified_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    raw_storage_key: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)   # raw HTML evidence
    raw_content_hash: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    raw_size_bytes: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    is_current: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("false"))
    is_restoration: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("false"))
    activated_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    claims: Mapped[List[Dict[str, Any]]] = mapped_column(JSONB, nullable=False, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=text("now()"))


class ClaimConflict(UUIDMixin, TimestampMixin, Base):
    """Flags that CURRENT pages in one brand scope state different values for the same company fact.

    It never picks a winner: every source (URL, trust class, snippet) is preserved for human review.
    """

    __tablename__ = "claim_conflicts"
    __table_args__ = (
        # One conflict per (brand scope, SUBJECT, metric): a client's figure and the company's never collide.
        UniqueConstraint("scope_key", "subject_type", "subject_key", "metric", name="uq_claim_conflicts_scope_subject_metric"),
        CheckConstraint("status IN ('OPEN', 'CLEARED')", name="ck_claim_conflicts_status"),
        CheckConstraint("subject_type IN ('COMPANY', 'CLIENT', 'PRODUCT', 'INDUSTRY')", name="ck_claim_conflicts_subject_type"),
        Index("ix_claim_conflicts_scope_status", "scope_key", "status"),
    )

    scope_key: Mapped[str] = mapped_column(String(100), nullable=False)
    subject_type: Mapped[str] = mapped_column(String(20), nullable=False, default="COMPANY", server_default=text("'COMPANY'"))
    subject_key: Mapped[str] = mapped_column(String(120), nullable=False, default="company", server_default=text("'company'"))
    subject_label: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    metric: Mapped[str] = mapped_column(String(50), nullable=False)
    status: Mapped[str] = mapped_column(String(10), nullable=False, default="OPEN")
    occurrences: Mapped[List[Dict[str, Any]]] = mapped_column(JSONB, nullable=False, default=list)
    detected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=text("now()"))
    cleared_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
