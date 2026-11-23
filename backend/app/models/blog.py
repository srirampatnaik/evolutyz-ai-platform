"""Blog drafts produced by the Blog Writing Agent. Drafts are only ever DRAFT / APPROVED / REJECTED: there is
deliberately no PUBLISHED state and no publishing code path; a human publishes outside this system."""
import enum
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional

from sqlalchemy import CheckConstraint, DateTime, Index, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base, TimestampMixin, UUIDMixin


class DraftStatus(str, enum.Enum):
    DRAFT = "DRAFT"          # awaiting human review
    APPROVED = "APPROVED"    # a human reviewer accepted the text (still NOT published by this system)
    REJECTED = "REJECTED"


_STATUSES = ", ".join(f"'{s.value}'" for s in DraftStatus)


class BlogDraft(UUIDMixin, TimestampMixin, Base):
    __tablename__ = "blog_drafts"
    __table_args__ = (
        CheckConstraint(f"status IN ({_STATUSES})", name="ck_blog_drafts_status"),
        # Separation of duties at the database level: the requester can never be the reviewer.
        CheckConstraint("reviewer_id IS NULL OR reviewer_id <> created_by", name="ck_blog_drafts_reviewer_not_author"),
        CheckConstraint("status = 'DRAFT' OR (reviewer_id IS NOT NULL AND review_comment IS NOT NULL "
                        "AND length(btrim(review_comment)) > 0)", name="ck_blog_drafts_review_recorded"),
        Index("ix_blog_drafts_scope_status", "scope_key", "status", "created_at"),
    )

    scope_key: Mapped[str] = mapped_column(String(120), nullable=False)
    topic: Mapped[str] = mapped_column(String(300), nullable=False)
    audience: Mapped[str] = mapped_column(String(300), nullable=False)
    brief: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default=DraftStatus.DRAFT.value)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    outline: Mapped[List[Any]] = mapped_column(JSONB, nullable=False)
    body_markdown: Mapped[str] = mapped_column(Text, nullable=False)
    claims: Mapped[List[Any]] = mapped_column(JSONB, nullable=False)            # [{text, evidence: [chunk_id...]}]
    citations: Mapped[List[Any]] = mapped_column(JSONB, nullable=False)         # resolved from the governed evidence
    image_suggestions: Mapped[List[Any]] = mapped_column(JSONB, nullable=False)
    warnings: Mapped[List[Any]] = mapped_column(JSONB, nullable=False)
    constitution_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    constitution_version: Mapped[int] = mapped_column(Integer, nullable=False)
    generation_meta: Mapped[Dict[str, Any]] = mapped_column(JSONB, nullable=False)   # model, evidence ids, never prompts w/ secrets
    created_by: Mapped[str] = mapped_column(String(100), nullable=False)
    reviewer_id: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    review_comment: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    reviewed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
