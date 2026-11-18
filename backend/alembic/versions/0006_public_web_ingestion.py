"""public_web_ingestion: web provenance on sources, document approval/versioning, crawl tables

Revision ID: 0006_public_web_ingestion
Revises: 0005_knowledge_ingestion
Create Date: 2026-11-18 10:00:00.000000

Additive. Existing rows stay valid (new columns are nullable or defaulted). Crawled content is never
auto-approved: documents default to approval_status='PENDING'. Older page versions are kept
(documents.superseded_at + web_page_revisions) instead of being overwritten.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0006_public_web_ingestion"
down_revision: Union[str, None] = "0005_knowledge_ingestion"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

OLD_TYPES = ("COMPANY_WEBSITE", "PRODUCT_WEBSITE", "BLOG", "PDF_DOCUMENT", "DOCX_DOCUMENT",
             "TXT_DOCUMENT", "MARKDOWN_DOCUMENT", "INTERNAL_DOCUMENT")
NEW_TYPES = ("CASE_STUDY", "SOCIAL_CONTENT", "THIRD_PARTY_ARTICLE", "PUBLIC_REFERENCE")
TRUST = ("OFFICIAL_COMPANY", "OFFICIAL_PRODUCT", "APPROVED_SOCIAL", "THIRD_PARTY")
CRAWL_POLICY = ("AUTO", "APPROVED_ACCESS_ONLY")
CRAWL_STATUS = ("NEVER_CRAWLED", "QUEUED", "RUNNING", "COMPLETED", "COMPLETED_WITH_ERRORS", "FAILED")
APPROVAL = ("PENDING", "APPROVED", "REJECTED")
JOB_STATUS = ("QUEUED", "RUNNING", "COMPLETED", "COMPLETED_WITH_ERRORS", "FAILED")
PAGE_STATUS = ("DISCOVERED", "INGESTED", "UNCHANGED", "SKIPPED", "BLOCKED", "FAILED")


def _in(col, values):
    return f"{col} IN ({', '.join(repr(v) for v in values)})"


def _ts():
    return [sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)]


def upgrade() -> None:
    # ---- knowledge_sources: web provenance + crawl state
    op.drop_constraint("ck_knowledge_sources_type", "knowledge_sources", type_="check")
    op.create_check_constraint("ck_knowledge_sources_type", "knowledge_sources", _in("source_type", OLD_TYPES + NEW_TYPES))
    op.add_column("knowledge_sources", sa.Column("trust_class", sa.String(30), nullable=True))
    op.add_column("knowledge_sources", sa.Column("domain", sa.String(255), nullable=True))
    op.add_column("knowledge_sources", sa.Column("crawl_policy", sa.String(30), nullable=False, server_default=sa.text("'AUTO'")))
    op.add_column("knowledge_sources", sa.Column("crawl_config", postgresql.JSONB, nullable=True))
    op.add_column("knowledge_sources", sa.Column("crawl_status", sa.String(30), nullable=False, server_default=sa.text("'NEVER_CRAWLED'")))
    op.add_column("knowledge_sources", sa.Column("crawl_error", sa.Text, nullable=True))
    op.add_column("knowledge_sources", sa.Column("last_crawled_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("knowledge_sources", sa.Column("last_successful_ingestion_at", sa.DateTime(timezone=True), nullable=True))
    op.create_check_constraint("ck_knowledge_sources_trust_class", "knowledge_sources", "trust_class IS NULL OR " + _in("trust_class", TRUST))
    op.create_check_constraint("ck_knowledge_sources_crawl_policy", "knowledge_sources", _in("crawl_policy", CRAWL_POLICY))
    op.create_check_constraint("ck_knowledge_sources_crawl_status", "knowledge_sources", _in("crawl_status", CRAWL_STATUS))
    op.create_index("ix_knowledge_sources_domain", "knowledge_sources", ["domain"])

    # ---- documents: content approval + supersession
    op.add_column("documents", sa.Column("approval_status", sa.String(20), nullable=False, server_default=sa.text("'PENDING'")))
    op.add_column("documents", sa.Column("reviewed_by", sa.String(100), nullable=True))
    op.add_column("documents", sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("documents", sa.Column("review_comment", sa.Text, nullable=True))
    op.add_column("documents", sa.Column("superseded_at", sa.DateTime(timezone=True), nullable=True))
    op.create_check_constraint("ck_documents_approval", "documents", _in("approval_status", APPROVAL))

    # ---- crawl_jobs
    op.create_table(
        "crawl_jobs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("source_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("knowledge_sources.id", ondelete="CASCADE"), nullable=False),
        sa.Column("status", sa.String(30), nullable=False),
        sa.Column("options", postgresql.JSONB, nullable=False),
        sa.Column("stats", postgresql.JSONB, nullable=False),
        sa.Column("attempts", sa.Integer, nullable=False, server_default=sa.text("0")),
        sa.Column("error_code", sa.String(50), nullable=True),
        sa.Column("last_error", sa.Text, nullable=True),
        sa.Column("celery_task_id", sa.String(100), nullable=True),
        sa.Column("queued_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", sa.String(100), nullable=False),
        *_ts(),
        sa.CheckConstraint(_in("status", JOB_STATUS), name="ck_crawl_jobs_status"),
    )
    op.create_index("uq_crawl_jobs_one_active_per_source", "crawl_jobs", ["source_id"], unique=True,
                    postgresql_where=sa.text("status IN ('QUEUED', 'RUNNING')"))
    op.create_index("ix_crawl_jobs_source", "crawl_jobs", ["source_id", "created_at"])

    # ---- web_pages
    op.create_table(
        "web_pages",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("source_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("scope_key", sa.String(100), nullable=False),
        sa.Column("url", sa.String(2048), nullable=False),
        sa.Column("url_hash", sa.String(64), nullable=False),
        sa.Column("domain", sa.String(255), nullable=False),
        sa.Column("canonical_url", sa.String(2048), nullable=True),
        sa.Column("depth", sa.Integer, nullable=False),
        sa.Column("discovered_via", sa.String(20), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("http_status", sa.Integer, nullable=True),
        sa.Column("error_code", sa.String(50), nullable=True),
        sa.Column("error_message", sa.Text, nullable=True),
        sa.Column("fetch_attempts", sa.Integer, nullable=False, server_default=sa.text("0")),
        sa.Column("title", sa.String(500), nullable=True),
        sa.Column("meta_description", sa.Text, nullable=True),
        sa.Column("author", sa.String(300), nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("modified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("content_hash", sa.String(64), nullable=True),
        sa.Column("etag", sa.String(300), nullable=True),
        sa.Column("last_modified_header", sa.String(100), nullable=True),
        sa.Column("first_discovered_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("last_fetched_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_successful_ingestion_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_changed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("current_document_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("documents.id", ondelete="SET NULL"), nullable=True),
        sa.Column("metadata", postgresql.JSONB, nullable=False),
        *_ts(),
        sa.ForeignKeyConstraint(["source_id", "scope_key"], ["knowledge_sources.id", "knowledge_sources.scope_key"],
                                name="fk_web_pages_source_scope", ondelete="CASCADE"),
        sa.UniqueConstraint("source_id", "url_hash", name="uq_web_pages_source_url"),
        sa.CheckConstraint(_in("status", PAGE_STATUS), name="ck_web_pages_status"),
    )
    op.create_index("ix_web_pages_source_status", "web_pages", ["source_id", "status"])
    op.create_index("ix_web_pages_scope", "web_pages", ["scope_key"])
    op.create_index("ix_web_pages_content_hash", "web_pages", ["content_hash"])

    # ---- web_page_revisions
    op.create_table(
        "web_page_revisions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("page_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("web_pages.id", ondelete="CASCADE"), nullable=False),
        sa.Column("revision_number", sa.Integer, nullable=False),
        sa.Column("document_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("documents.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("title", sa.String(500), nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("modified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("raw_storage_key", sa.String(512), nullable=True),
        sa.Column("raw_content_hash", sa.String(64), nullable=True),
        sa.Column("raw_size_bytes", sa.BigInteger, nullable=True),
        sa.Column("is_current", sa.Boolean, nullable=False, server_default=sa.text("false")),
        sa.Column("is_restoration", sa.Boolean, nullable=False, server_default=sa.text("false")),
        sa.Column("activated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("claims", postgresql.JSONB, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("page_id", "revision_number", name="uq_web_page_revisions_page_number"),
    )
    op.create_index("uq_web_page_revisions_one_current", "web_page_revisions", ["page_id"], unique=True,
                    postgresql_where=sa.text("is_current"))
    op.create_index("ix_web_page_revisions_document", "web_page_revisions", ["document_id"])

    # ---- claim_conflicts
    op.create_table(
        "claim_conflicts",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("scope_key", sa.String(100), nullable=False),
        sa.Column("metric", sa.String(50), nullable=False),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("occurrences", postgresql.JSONB, nullable=False),
        sa.Column("detected_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("cleared_at", sa.DateTime(timezone=True), nullable=True),
        *_ts(),
        sa.UniqueConstraint("scope_key", "metric", name="uq_claim_conflicts_scope_metric"),
        sa.CheckConstraint("status IN ('OPEN', 'CLEARED')", name="ck_claim_conflicts_status"),
    )
    op.create_index("ix_claim_conflicts_scope_status", "claim_conflicts", ["scope_key", "status"])


def downgrade() -> None:
    bind = op.get_bind()
    n = bind.execute(sa.text(
        "SELECT count(*) FROM knowledge_sources WHERE source_type IN ('CASE_STUDY','SOCIAL_CONTENT',"
        "'THIRD_PARTY_ARTICLE','PUBLIC_REFERENCE')")).scalar()
    if n:
        raise RuntimeError(
            f"Refusing to downgrade 0006: {n} knowledge source(s) use public-web source types. "
            "Delete them explicitly first; this migration will not silently destroy data.")
    op.drop_table("claim_conflicts")
    op.drop_table("web_page_revisions")
    op.drop_table("web_pages")
    op.drop_table("crawl_jobs")
    op.drop_constraint("ck_documents_approval", "documents", type_="check")
    for c in ("superseded_at", "review_comment", "reviewed_at", "reviewed_by", "approval_status"):
        op.drop_column("documents", c)
    op.drop_index("ix_knowledge_sources_domain", table_name="knowledge_sources")
    for ck in ("ck_knowledge_sources_crawl_status", "ck_knowledge_sources_crawl_policy", "ck_knowledge_sources_trust_class"):
        op.drop_constraint(ck, "knowledge_sources", type_="check")
    for c in ("last_successful_ingestion_at", "last_crawled_at", "crawl_error", "crawl_status", "crawl_config",
              "crawl_policy", "domain", "trust_class"):
        op.drop_column("knowledge_sources", c)
    op.drop_constraint("ck_knowledge_sources_type", "knowledge_sources", type_="check")
    op.create_check_constraint("ck_knowledge_sources_type", "knowledge_sources", _in("source_type", OLD_TYPES))
