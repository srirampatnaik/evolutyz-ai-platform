"""knowledge_ingestion: knowledge_sources, documents, document_chunks, ingestion_jobs

Revision ID: 0005_knowledge_ingestion
Revises: 0004_approved_iff_active
Create Date: 2026-11-17 14:00:00.000000

No embedding / vector columns here: those belong to Milestone 4 (its own migration).
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0005_knowledge_ingestion"
down_revision: Union[str, None] = "0004_approved_iff_active"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

SOURCE_TYPES = ("COMPANY_WEBSITE", "PRODUCT_WEBSITE", "BLOG", "PDF_DOCUMENT", "DOCX_DOCUMENT",
                "TXT_DOCUMENT", "MARKDOWN_DOCUMENT", "INTERNAL_DOCUMENT")
ACCESS = ("PUBLIC", "INTERNAL", "CONFIDENTIAL", "RESTRICTED")
APPROVAL = ("PENDING", "APPROVED", "REJECTED")
DOC_STATUS = ("PENDING", "PROCESSING", "PROCESSED", "FAILED")
JOB_STATUS = ("QUEUED", "RUNNING", "COMPLETED", "FAILED")


def _in(col: str, values) -> str:
    return f"{col} IN ({', '.join(repr(v) for v in values)})"


def _uuid_pk():
    return sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True)


def _timestamps():
    return [
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    ]


def upgrade() -> None:
    op.create_table(
        "knowledge_sources",
        _uuid_pk(),
        sa.Column("title", sa.String(300), nullable=False),
        sa.Column("source_type", sa.String(30), nullable=False),
        sa.Column("source_url", sa.String(2048), nullable=True),
        sa.Column("file_reference", sa.String(512), nullable=True),
        sa.Column("scope_key", sa.String(100), nullable=False),
        sa.Column("scope_type", sa.String(20), nullable=False),
        sa.Column("product_key", sa.String(64), nullable=True),
        sa.Column("access_classification", sa.String(20), nullable=False),
        sa.Column("approval_status", sa.String(20), nullable=False),
        sa.Column("reviewed_by", sa.String(100), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("review_comment", sa.Text, nullable=True),
        sa.Column("created_by", sa.String(100), nullable=False),
        *_timestamps(),
        sa.UniqueConstraint("id", "scope_key", name="uq_knowledge_sources_id_scope"),
        sa.CheckConstraint(_in("source_type", SOURCE_TYPES), name="ck_knowledge_sources_type"),
        sa.CheckConstraint(_in("access_classification", ACCESS), name="ck_knowledge_sources_access"),
        sa.CheckConstraint(_in("approval_status", APPROVAL), name="ck_knowledge_sources_approval"),
        sa.CheckConstraint("scope_type IN ('corporate', 'product')", name="ck_knowledge_sources_scope_type"),
        sa.CheckConstraint(
            "(scope_type = 'corporate' AND product_key IS NULL) OR (scope_type = 'product' AND product_key IS NOT NULL)",
            name="ck_knowledge_sources_scope_product_key",
        ),
    )
    op.create_index("ix_knowledge_sources_scope_approval", "knowledge_sources", ["scope_key", "approval_status"])
    op.create_index("ix_knowledge_sources_type", "knowledge_sources", ["source_type"])

    op.create_table(
        "documents",
        _uuid_pk(),
        sa.Column("source_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("scope_key", sa.String(100), nullable=False),
        sa.Column("title", sa.String(300), nullable=False),
        sa.Column("original_filename", sa.String(255), nullable=False),
        sa.Column("file_kind", sa.String(20), nullable=False),
        sa.Column("content_type", sa.String(150), nullable=False),
        sa.Column("size_bytes", sa.BigInteger, nullable=False),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("storage_backend", sa.String(20), nullable=False),
        sa.Column("storage_key", sa.String(512), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("page_count", sa.Integer, nullable=True),
        sa.Column("char_count", sa.Integer, nullable=True),
        sa.Column("chunk_count", sa.Integer, nullable=False, server_default=sa.text("0")),
        sa.Column("error_code", sa.String(50), nullable=True),
        sa.Column("extraction_error", sa.Text, nullable=True),
        sa.Column("metadata", postgresql.JSONB, nullable=False),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", sa.String(100), nullable=False),
        *_timestamps(),
        sa.ForeignKeyConstraint(
            ["source_id", "scope_key"], ["knowledge_sources.id", "knowledge_sources.scope_key"],
            name="fk_documents_source_scope", ondelete="RESTRICT",
        ),
        sa.UniqueConstraint("id", "scope_key", name="uq_documents_id_scope"),
        sa.UniqueConstraint("scope_key", "content_hash", name="uq_documents_scope_content_hash"),
        sa.CheckConstraint(_in("status", DOC_STATUS), name="ck_documents_status"),
        sa.CheckConstraint("size_bytes > 0", name="ck_documents_size_positive"),
    )
    op.create_index("ix_documents_source", "documents", ["source_id"])
    op.create_index("ix_documents_scope_status", "documents", ["scope_key", "status"])

    op.create_table(
        "document_chunks",
        _uuid_pk(),
        sa.Column("document_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("scope_key", sa.String(100), nullable=False),
        sa.Column("chunk_index", sa.Integer, nullable=False),
        sa.Column("content", sa.Text, nullable=False),
        sa.Column("heading_path", postgresql.JSONB, nullable=False),
        sa.Column("page_start", sa.Integer, nullable=True),
        sa.Column("page_end", sa.Integer, nullable=True),
        sa.Column("char_count", sa.Integer, nullable=False),
        sa.Column("token_estimate", sa.Integer, nullable=False),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("metadata", postgresql.JSONB, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(
            ["document_id", "scope_key"], ["documents.id", "documents.scope_key"],
            name="fk_document_chunks_document_scope", ondelete="CASCADE",
        ),
        sa.UniqueConstraint("document_id", "chunk_index", name="uq_document_chunks_document_index"),
        sa.CheckConstraint("chunk_index >= 0", name="ck_document_chunks_index"),
    )
    op.create_index("ix_document_chunks_scope", "document_chunks", ["scope_key"])

    op.create_table(
        "ingestion_jobs",
        _uuid_pk(),
        sa.Column("document_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("documents.id", ondelete="CASCADE"), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("stage", sa.String(20), nullable=True),
        sa.Column("attempts", sa.Integer, nullable=False, server_default=sa.text("0")),
        sa.Column("max_attempts", sa.Integer, nullable=False),
        sa.Column("error_code", sa.String(50), nullable=True),
        sa.Column("last_error", sa.Text, nullable=True),
        sa.Column("celery_task_id", sa.String(100), nullable=True),
        sa.Column("queued_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", sa.String(100), nullable=False),
        *_timestamps(),
        sa.CheckConstraint(_in("status", JOB_STATUS), name="ck_ingestion_jobs_status"),
        sa.CheckConstraint("attempts >= 0 AND max_attempts >= 1", name="ck_ingestion_jobs_attempts"),
    )
    op.create_index(
        "uq_ingestion_jobs_one_active_per_document", "ingestion_jobs", ["document_id"], unique=True,
        postgresql_where=sa.text("status IN ('QUEUED', 'RUNNING')"),
    )
    op.create_index("ix_ingestion_jobs_status", "ingestion_jobs", ["status"])
    op.create_index("ix_ingestion_jobs_document", "ingestion_jobs", ["document_id"])


def downgrade() -> None:
    op.drop_table("ingestion_jobs")
    op.drop_table("document_chunks")
    op.drop_table("documents")
    op.drop_table("knowledge_sources")
