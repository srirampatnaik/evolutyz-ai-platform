"""blog_drafts: human-review drafts for the Blog Writing Agent, plus a full-text index on document chunks

Revision ID: 0011_blog_drafts
Revises: 0010_runtime_grants
Create Date: 2026-11-23 10:00:00.000000

Additive. NOT applied to the live database without explicit approval.
  * ``blog_drafts``: DRAFT / APPROVED / REJECTED only (no PUBLISHED state exists), reviewer must differ from the
    requester (CHECK), and a decision requires a recorded comment (CHECK).
  * GIN index on ``to_tsvector('english', document_chunks.content)`` for PostgreSQL full-text retrieval.
Runtime grants for the new table: SELECT, INSERT, UPDATE (no DELETE, no TRUNCATE), matching privileges.py.
Runs as evolutyz_owner (see alembic/env.py), so the table is owned by the owner role like every other table.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0011_blog_drafts"
down_revision: Union[str, None] = "0010_runtime_grants"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

APP = "evolutyz_app"


def upgrade() -> None:
    op.create_table(
        "blog_drafts",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("scope_key", sa.String(120), nullable=False),
        sa.Column("topic", sa.String(300), nullable=False),
        sa.Column("audience", sa.String(300), nullable=False),
        sa.Column("brief", sa.Text, nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("title", sa.String(300), nullable=False),
        sa.Column("outline", postgresql.JSONB, nullable=False),
        sa.Column("body_markdown", sa.Text, nullable=False),
        sa.Column("claims", postgresql.JSONB, nullable=False),
        sa.Column("citations", postgresql.JSONB, nullable=False),
        sa.Column("image_suggestions", postgresql.JSONB, nullable=False),
        sa.Column("warnings", postgresql.JSONB, nullable=False),
        sa.Column("constitution_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("constitution_version", sa.Integer, nullable=False),
        sa.Column("generation_meta", postgresql.JSONB, nullable=False),
        sa.Column("created_by", sa.String(100), nullable=False),
        sa.Column("reviewer_id", sa.String(100), nullable=True),
        sa.Column("review_comment", sa.Text, nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.CheckConstraint("status IN ('DRAFT', 'APPROVED', 'REJECTED')", name="ck_blog_drafts_status"),
        sa.CheckConstraint("reviewer_id IS NULL OR reviewer_id <> created_by", name="ck_blog_drafts_reviewer_not_author"),
        sa.CheckConstraint("status = 'DRAFT' OR (reviewer_id IS NOT NULL AND review_comment IS NOT NULL "
                           "AND length(btrim(review_comment)) > 0)", name="ck_blog_drafts_review_recorded"),
    )
    op.create_index("ix_blog_drafts_scope_status", "blog_drafts", ["scope_key", "status", "created_at"])
    op.execute("CREATE INDEX ix_document_chunks_content_fts ON document_chunks "
               "USING gin (to_tsvector('english', content))")
    op.execute(f'GRANT SELECT, INSERT, UPDATE ON TABLE blog_drafts TO {APP}')   # default privileges gave SELECT+INSERT


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_document_chunks_content_fts")
    op.drop_table("blog_drafts")
