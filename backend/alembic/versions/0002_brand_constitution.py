"""brand_constitution

Revision ID: 0002_brand_constitution
Revises: 0001_initial_pgvector
Create Date: 2026-11-10 12:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002_brand_constitution"
down_revision: Union[str, None] = "0001_initial_pgvector"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

STATUSES = "'DRAFT', 'IN_REVIEW', 'APPROVED', 'REJECTED', 'ARCHIVED'"

IMMUTABILITY_FN = """
CREATE OR REPLACE FUNCTION brand_constitutions_guard_immutable() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        IF OLD.status IN ('APPROVED', 'ARCHIVED') THEN
            RAISE EXCEPTION 'brand_constitutions: approved/archived versions cannot be deleted'
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN OLD;
    END IF;

    IF OLD.status IN ('APPROVED', 'ARCHIVED') THEN
        IF NEW.scope_key IS DISTINCT FROM OLD.scope_key
           OR NEW.scope_type IS DISTINCT FROM OLD.scope_type
           OR NEW.product_key IS DISTINCT FROM OLD.product_key
           OR NEW.version_number IS DISTINCT FROM OLD.version_number
           OR NEW.title IS DISTINCT FROM OLD.title
           OR NEW.change_summary IS DISTINCT FROM OLD.change_summary
           OR NEW.rules IS DISTINCT FROM OLD.rules
           OR NEW.source_references IS DISTINCT FROM OLD.source_references
           OR NEW.author_id IS DISTINCT FROM OLD.author_id
           OR NEW.reviewer_id IS DISTINCT FROM OLD.reviewer_id
           OR NEW.review_comment IS DISTINCT FROM OLD.review_comment
           OR NEW.submitted_at IS DISTINCT FROM OLD.submitted_at
           OR NEW.reviewed_at IS DISTINCT FROM OLD.reviewed_at
           OR NEW.approved_at IS DISTINCT FROM OLD.approved_at
           OR NEW.effective_at IS DISTINCT FROM OLD.effective_at
           OR NEW.based_on_id IS DISTINCT FROM OLD.based_on_id
           OR NEW.restored_from_id IS DISTINCT FROM OLD.restored_from_id THEN
            RAISE EXCEPTION 'brand_constitutions: approved/archived versions are immutable'
                USING ERRCODE = 'check_violation';
        END IF;
        -- Only allowed lifecycle move: APPROVED -> ARCHIVED (superseded).
        IF OLD.status = 'ARCHIVED' AND NEW.status <> 'ARCHIVED' THEN
            RAISE EXCEPTION 'brand_constitutions: archived versions cannot change status'
                USING ERRCODE = 'check_violation';
        END IF;
        IF OLD.status = 'APPROVED' AND NEW.status NOT IN ('APPROVED', 'ARCHIVED') THEN
            RAISE EXCEPTION 'brand_constitutions: approved versions can only be archived'
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
"""


def upgrade() -> None:
    op.create_table(
        "brand_constitutions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("scope_key", sa.String(100), nullable=False),
        sa.Column("scope_type", sa.String(20), nullable=False),
        sa.Column("product_key", sa.String(64), nullable=True),
        sa.Column("version_number", sa.Integer, nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("is_active", sa.Boolean, nullable=False, server_default=sa.text("false")),
        sa.Column("title", sa.String(200), nullable=True),
        sa.Column("change_summary", sa.Text, nullable=True),
        sa.Column("rules", postgresql.JSONB, nullable=False),
        sa.Column("source_references", postgresql.JSONB, nullable=False),
        sa.Column("author_id", sa.String(100), nullable=False),
        sa.Column("reviewer_id", sa.String(100), nullable=True),
        sa.Column("review_comment", sa.Text, nullable=True),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("effective_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("based_on_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("brand_constitutions.id", ondelete="SET NULL"), nullable=True),
        sa.Column("restored_from_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("brand_constitutions.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("scope_key", "version_number", name="uq_brand_constitutions_scope_version"),
        sa.CheckConstraint(f"status IN ({STATUSES})", name="ck_brand_constitutions_status"),
        sa.CheckConstraint("NOT is_active OR status = 'APPROVED'", name="ck_brand_constitutions_active_is_approved"),
        sa.CheckConstraint("scope_type IN ('corporate', 'product')", name="ck_brand_constitutions_scope_type"),
        sa.CheckConstraint(
            "(scope_type = 'corporate' AND product_key IS NULL) OR (scope_type = 'product' AND product_key IS NOT NULL)",
            name="ck_brand_constitutions_scope_product_key",
        ),
    )
    op.create_index(
        "uq_brand_constitutions_one_active_per_scope",
        "brand_constitutions",
        ["scope_key"],
        unique=True,
        postgresql_where=sa.text("is_active"),
    )
    op.create_index("ix_brand_constitutions_scope_status", "brand_constitutions", ["scope_key", "status"])

    op.create_table(
        "brand_constitution_events",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("constitution_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("brand_constitutions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("action", sa.String(30), nullable=False),
        sa.Column("actor_id", sa.String(100), nullable=False),
        sa.Column("from_status", sa.String(20), nullable=True),
        sa.Column("to_status", sa.String(20), nullable=True),
        sa.Column("comment", sa.Text, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index(
        "ix_brand_constitution_events_constitution",
        "brand_constitution_events",
        ["constitution_id", "created_at"],
    )

    op.execute(IMMUTABILITY_FN)
    op.execute(
        "CREATE TRIGGER trg_brand_constitutions_immutable "
        "BEFORE UPDATE OR DELETE ON brand_constitutions "
        "FOR EACH ROW EXECUTE FUNCTION brand_constitutions_guard_immutable();"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_brand_constitutions_immutable ON brand_constitutions;")
    op.execute("DROP FUNCTION IF EXISTS brand_constitutions_guard_immutable();")
    op.drop_index("ix_brand_constitution_events_constitution", table_name="brand_constitution_events")
    op.drop_table("brand_constitution_events")
    op.drop_index("ix_brand_constitutions_scope_status", table_name="brand_constitutions")
    op.drop_index("uq_brand_constitutions_one_active_per_scope", table_name="brand_constitutions")
    op.drop_table("brand_constitutions")
