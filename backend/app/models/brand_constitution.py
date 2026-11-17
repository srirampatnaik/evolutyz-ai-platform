import enum
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional

from sqlalchemy import (
    BigInteger, Boolean, CheckConstraint, DateTime, ForeignKey, Index, Integer, String, Text,
    UniqueConstraint, func, text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base, TimestampMixin, UUIDMixin


class ConstitutionStatus(str, enum.Enum):
    DRAFT = "DRAFT"
    IN_REVIEW = "IN_REVIEW"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    ARCHIVED = "ARCHIVED"


IMMUTABLE_STATUSES = (ConstitutionStatus.APPROVED, ConstitutionStatus.ARCHIVED)

_STATUS_LIST = ", ".join(f"'{s.value}'" for s in ConstitutionStatus)


class BrandConstitution(UUIDMixin, TimestampMixin, Base):
    """One version of a brand constitution for a single brand scope.

    Approved/archived rows are immutable (enforced by the service layer and by a database
    trigger, see migration 0002). Changes always create a new row with the next version number.
    """

    __tablename__ = "brand_constitutions"
    __table_args__ = (
        UniqueConstraint("scope_key", "version_number", name="uq_brand_constitutions_scope_version"),
        CheckConstraint(f"status IN ({_STATUS_LIST})", name="ck_brand_constitutions_status"),
        # Lifecycle invariant: a version is the live (active) one exactly when it is APPROVED;
        # approving a new version archives the previous one in the same statement batch.
        CheckConstraint("is_active = (status = 'APPROVED')", name="ck_brand_constitutions_active_iff_approved"),
        CheckConstraint("scope_type IN ('corporate', 'product')", name="ck_brand_constitutions_scope_type"),
        CheckConstraint(
            "(scope_type = 'corporate' AND product_key IS NULL) OR (scope_type = 'product' AND product_key IS NOT NULL)",
            name="ck_brand_constitutions_scope_product_key",
        ),
        # At most one active (approved) constitution per brand scope.
        Index(
            "uq_brand_constitutions_one_active_per_scope",
            "scope_key",
            unique=True,
            postgresql_where=text("is_active"),
        ),
        Index("ix_brand_constitutions_scope_status", "scope_key", "status"),
    )

    scope_key: Mapped[str] = mapped_column(String(100), nullable=False)  # "corporate" | "product:<slug>"
    scope_type: Mapped[str] = mapped_column(String(20), nullable=False)
    product_key: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)

    version_number: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default=ConstitutionStatus.DRAFT.value)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("false"))

    title: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    change_summary: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    rules: Mapped[Dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    source_references: Mapped[List[Dict[str, Any]]] = mapped_column(JSONB, nullable=False, default=list)

    # User references (no users table yet; opaque identifiers from the auth layer).
    author_id: Mapped[str] = mapped_column(String(100), nullable=False)
    reviewer_id: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    review_comment: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    submitted_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    reviewed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    approved_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    effective_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    based_on_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("brand_constitutions.id", ondelete="SET NULL"), nullable=True
    )
    restored_from_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("brand_constitutions.id", ondelete="SET NULL"), nullable=True
    )

    events: Mapped[List["BrandConstitutionEvent"]] = relationship(
        back_populates="constitution",
        order_by="BrandConstitutionEvent.seq",
        lazy="raise",
    )


class BrandConstitutionEvent(UUIDMixin, Base):
    """Append-only audit trail of lifecycle actions (review comments live here)."""

    __tablename__ = "brand_constitution_events"
    __table_args__ = (
        Index("ix_brand_constitution_events_constitution", "constitution_id", "seq"),
        Index("uq_brand_constitution_events_seq", "seq", unique=True),
    )

    # Database-generated, strictly increasing: the authoritative event order (created_at can tie
    # because now() is constant within a transaction).
    seq: Mapped[int] = mapped_column(
        BigInteger,
        server_default=text("nextval('brand_constitution_events_seq_seq')"),
        nullable=False,
    )
    constitution_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("brand_constitutions.id", ondelete="CASCADE"), nullable=False
    )
    action: Mapped[str] = mapped_column(String(30), nullable=False)
    actor_id: Mapped[str] = mapped_column(String(100), nullable=False)
    from_status: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    to_status: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    comment: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    constitution: Mapped[BrandConstitution] = relationship(back_populates="events", lazy="raise")
