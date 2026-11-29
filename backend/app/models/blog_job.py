"""Persisted blog generation jobs (article + automatic visuals). The job row is the single source of truth for what the
UI shows: every stage in ``steps`` is real runtime state written by the executor. Execution is separate from this model
(see app/blog/jobs), so the in-process runner can later be replaced by Celery without touching it."""
import enum
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional

from sqlalchemy import Boolean, CheckConstraint, DateTime, Index, Integer, String, Text, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base, TimestampMixin, UUIDMixin


class JobStatus(str, enum.Enum):
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"      # article saved and every planned image ready
    PARTIAL = "PARTIAL"          # article saved; at least one image failed / is uncertain / was interrupted
    FAILED = "FAILED"            # no article was saved
    CANCELLED = "CANCELLED"


class VisualMode(str, enum.Enum):
    TEXT_ONLY = "TEXT_ONLY"
    HERO_ONLY = "HERO_ONLY"
    FULL = "FULL"


ACTIVE_STATUSES = (JobStatus.QUEUED.value, JobStatus.RUNNING.value)
_S = ", ".join(f"'{s.value}'" for s in JobStatus)
_V = ", ".join(f"'{v.value}'" for v in VisualMode)


class BlogGenerationJob(UUIDMixin, TimestampMixin, Base):
    __tablename__ = "blog_generation_jobs"
    __table_args__ = (
        CheckConstraint(f"status IN ({_S})", name="ck_blog_jobs_status"),
        CheckConstraint(f"visual_mode IN ({_V})", name="ck_blog_jobs_visual_mode"),
        Index("ix_blog_jobs_owner_idem", "created_by", "idempotency_key", unique=True,
              postgresql_where=text("idempotency_key IS NOT NULL")),
        # database-level duplicate prevention: one ACTIVE job per (owner, identical request)
        Index("ux_blog_jobs_active_fingerprint", "created_by", "request_fingerprint", unique=True,
              postgresql_where=text("status IN ('QUEUED', 'RUNNING')")),
        Index("ix_blog_jobs_status_heartbeat", "status", "heartbeat_at"),
    )

    created_by: Mapped[str] = mapped_column(String(100), nullable=False)
    scope_key: Mapped[str] = mapped_column(String(120), nullable=False)
    visual_mode: Mapped[str] = mapped_column(String(20), nullable=False)
    request: Mapped[Dict[str, Any]] = mapped_column(JSONB, nullable=False)
    request_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    idempotency_key: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default=JobStatus.QUEUED.value)
    steps: Mapped[List[Any]] = mapped_column(JSONB, nullable=False, default=list)
    draft_id: Mapped[Optional[uuid.UUID]] = mapped_column(UUID(as_uuid=True), nullable=True)
    usage: Mapped[Dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    error_code: Mapped[Optional[str]] = mapped_column(String(60), nullable=True)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    lease_owner: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)
    heartbeat_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    started_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
