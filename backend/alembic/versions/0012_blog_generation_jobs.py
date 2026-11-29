"""blog_generation_jobs: persisted jobs for automatic article + visual generation

Revision ID: 0012_blog_generation_jobs
Revises: 0011_blog_drafts
Create Date: 2026-11-27 12:00:00.000000

Additive: one new table. Approved ONLY for the scratch demo and test databases; NOT applied to the live database.
  * one ACTIVE (QUEUED/RUNNING) job per (owner, identical request) is enforced by a partial unique index;
  * (owner, idempotency_key) is unique when a key is supplied;
  * runtime grants: SELECT, INSERT, UPDATE (no DELETE, no TRUNCATE), matching privileges.py.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0012_blog_generation_jobs"
down_revision: Union[str, None] = "0011_blog_drafts"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

APP = "evolutyz_app"


def upgrade() -> None:
    op.create_table(
        "blog_generation_jobs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("created_by", sa.String(100), nullable=False),
        sa.Column("scope_key", sa.String(120), nullable=False),
        sa.Column("visual_mode", sa.String(20), nullable=False),
        sa.Column("request", postgresql.JSONB, nullable=False),
        sa.Column("request_fingerprint", sa.String(64), nullable=False),
        sa.Column("idempotency_key", sa.String(100), nullable=True),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("steps", postgresql.JSONB, nullable=False),
        sa.Column("draft_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("usage", postgresql.JSONB, nullable=False),
        sa.Column("error_code", sa.String(60), nullable=True),
        sa.Column("error_message", sa.Text, nullable=True),
        sa.Column("cancel_requested", sa.Boolean, nullable=False, server_default=sa.text("false")),
        sa.Column("lease_owner", sa.String(80), nullable=True),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("attempts", sa.Integer, nullable=False, server_default=sa.text("0")),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.CheckConstraint("status IN ('QUEUED','RUNNING','SUCCEEDED','PARTIAL','FAILED','CANCELLED')", name="ck_blog_jobs_status"),
        sa.CheckConstraint("visual_mode IN ('TEXT_ONLY','HERO_ONLY','FULL')", name="ck_blog_jobs_visual_mode"),
    )
    op.create_index("ix_blog_jobs_owner_idem", "blog_generation_jobs", ["created_by", "idempotency_key"], unique=True,
                    postgresql_where=sa.text("idempotency_key IS NOT NULL"))
    op.create_index("ux_blog_jobs_active_fingerprint", "blog_generation_jobs", ["created_by", "request_fingerprint"], unique=True,
                    postgresql_where=sa.text("status IN ('QUEUED', 'RUNNING')"))
    op.create_index("ix_blog_jobs_status_heartbeat", "blog_generation_jobs", ["status", "heartbeat_at"])
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON TABLE blog_generation_jobs TO {APP}")


def downgrade() -> None:
    op.drop_table("blog_generation_jobs")
