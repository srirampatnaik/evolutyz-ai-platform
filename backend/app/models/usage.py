"""Paid-operation ledger used for per-user and global usage limits (see app/quota)."""
import enum
from datetime import datetime
from typing import Optional

from sqlalchemy import DateTime, Integer, String, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base, UUIDMixin


class UsageKind(str, enum.Enum):
    JOB = "JOB"                    # one blog-generation job (its writing calls)
    IMAGE_JOB = "IMAGE_JOB"        # the images a job is allowed to request (units = the job's image budget)
    REWRITE = "REWRITE"            # regenerate-with-feedback
    IMAGE_RETRY = "IMAGE_RETRY"    # manual image generation / regeneration / retry
    DRAFT_DIRECT = "DRAFT_DIRECT"  # legacy synchronous POST /drafts (counts as a job)


class UsageEvent(UUIDMixin, Base):
    __tablename__ = "usage_events"

    user_id: Mapped[str] = mapped_column(String(254), nullable=False)
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    units: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default=text("1"))
    ref: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    released_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    release_reason: Mapped[Optional[str]] = mapped_column(String(60), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
