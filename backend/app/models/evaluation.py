"""Early Access evaluation authorizations (see alembic 0014 and app/brain/evaluation.py)."""
import enum
import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import DateTime, String, Text, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base, UUIDMixin


class EvaluationSubject(str, enum.Enum):
    DOCUMENT = "DOCUMENT"
    CONSTITUTION = "CONSTITUTION"


class EvaluationAuthorization(UUIDMixin, Base):
    __tablename__ = "evaluation_authorizations"

    scope_key: Mapped[str] = mapped_column(String(100), nullable=False)
    subject_type: Mapped[str] = mapped_column(String(20), nullable=False)
    subject_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    authorized_by: Mapped[str] = mapped_column(String(254), nullable=False)
    note: Mapped[str] = mapped_column(Text, nullable=False)
    authorized_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    revoked_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_by: Mapped[Optional[str]] = mapped_column(String(254), nullable=True)
