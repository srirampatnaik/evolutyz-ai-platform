"""knowledge_governance: usage permission, provenance class, document metadata, supersession, entities, claims

Revision ID: 0008_knowledge_governance
Revises: 0007_crawl_liveness_and_warnings
Create Date: 2026-11-20 10:00:00.000000

Additive. Existing rows stay valid:
  * documents.usage_permission defaults to UNDETERMINED (fail closed: nothing becomes marketing-usable by this migration)
  * documents.provenance_class is BACKFILLED: web documents -> PUBLIC_CRAWLED, everything else -> INTERNAL_CURATED
  * web documents get source_url / document_date backfilled from stored provenance; existing supersession is linked
  * document_chunks.provenance_class is backfilled from the document
  * claim_conflicts gains a subject (existing rows are the company-wide conflicts the old detector produced)
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0008_knowledge_governance"
down_revision: Union[str, None] = "0007_crawl_liveness_and_warnings"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

PERMISSIONS = ("INTERNAL_ONLY", "EXTERNAL_MARKETING_OK", "REQUIRES_CLIENT_APPROVAL", "UNDETERMINED")
PROVENANCE = ("PUBLIC_CRAWLED", "INTERNAL_CURATED")
CATEGORIES = ("CLIENT_CASE_STUDY", "COMPANY_INFORMATION", "PRODUCT_INFORMATION", "SERVICE_INFORMATION",
              "INDUSTRY_INFORMATION", "THOUGHT_LEADERSHIP", "MARKETING_COLLATERAL", "OTHER")
ENTITY_TYPES = ("COMPANY", "CLIENT", "PRODUCT")
SUBJECTS = ("COMPANY", "CLIENT", "PRODUCT", "INDUSTRY", "AMBIGUOUS")
REVIEW = ("NONE", "OPEN", "RESOLVED", "DISMISSED")


def _in(col, values):
    return f"{col} IN ({', '.join(repr(v) for v in values)})"


def upgrade() -> None:
    # ---------------------------------------------------------------- knowledge_entities
    op.create_table(
        "knowledge_entities",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("scope_key", sa.String(100), nullable=False),
        sa.Column("entity_type", sa.String(20), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("slug", sa.String(100), nullable=False),
        sa.Column("aliases", postgresql.JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("created_by", sa.String(100), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("id", "scope_key", name="uq_knowledge_entities_id_scope"),
        sa.UniqueConstraint("scope_key", "entity_type", "slug", name="uq_knowledge_entities_scope_type_slug"),
        sa.CheckConstraint(_in("entity_type", ENTITY_TYPES), name="ck_knowledge_entities_type"),
    )
    op.create_index("ix_knowledge_entities_scope_type", "knowledge_entities", ["scope_key", "entity_type"])

    # ---------------------------------------------------------------- documents: governance columns
    op.add_column("documents", sa.Column("usage_permission", sa.String(30), nullable=False, server_default=sa.text("'UNDETERMINED'")))
    op.add_column("documents", sa.Column("usage_permission_set_by", sa.String(100), nullable=True))
    op.add_column("documents", sa.Column("usage_permission_set_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("documents", sa.Column("usage_permission_note", sa.Text, nullable=True))
    op.add_column("documents", sa.Column("provenance_class", sa.String(20), nullable=False, server_default=sa.text("'INTERNAL_CURATED'")))
    op.add_column("documents", sa.Column("document_category", sa.String(30), nullable=True))
    op.add_column("documents", sa.Column("client_entity_id", postgresql.UUID(as_uuid=True), nullable=True))
    op.add_column("documents", sa.Column("industry", sa.String(100), nullable=True))
    op.add_column("documents", sa.Column("document_date", sa.Date, nullable=True))
    op.add_column("documents", sa.Column("version_label", sa.String(100), nullable=True))
    op.add_column("documents", sa.Column("source_url", sa.String(2048), nullable=True))
    op.add_column("documents", sa.Column("superseded_by_id", postgresql.UUID(as_uuid=True), nullable=True))
    op.add_column("documents", sa.Column("supersession_reason", sa.Text, nullable=True))

    # ---- backfills (provenance is DERIVED from what the row already says it is; nothing is made marketing-usable)
    op.execute("""
        UPDATE documents SET provenance_class =
            CASE WHEN metadata->>'origin' = 'web' THEN 'PUBLIC_CRAWLED' ELSE 'INTERNAL_CURATED' END
    """)
    op.execute("""
        UPDATE documents SET source_url = metadata->'provenance'->>'url'
        WHERE provenance_class = 'PUBLIC_CRAWLED' AND metadata->'provenance'->>'url' IS NOT NULL
    """)
    op.execute("""
        UPDATE documents SET document_date = LEFT(metadata->'provenance'->>'published_at', 10)::date
        WHERE provenance_class = 'PUBLIC_CRAWLED'
          AND metadata->'provenance'->>'published_at' ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}'
    """)
    op.execute("""
        UPDATE documents d SET superseded_by_id = p.current_document_id
        FROM web_page_revisions r JOIN web_pages p ON p.id = r.page_id
        WHERE r.document_id = d.id AND d.superseded_at IS NOT NULL
          AND p.current_document_id IS NOT NULL AND p.current_document_id <> d.id
    """)

    op.create_check_constraint("ck_documents_usage_permission", "documents", _in("usage_permission", PERMISSIONS))
    op.create_check_constraint("ck_documents_provenance_class", "documents", _in("provenance_class", PROVENANCE))
    op.create_check_constraint("ck_documents_category", "documents", "document_category IS NULL OR " + _in("document_category", CATEGORIES))
    op.create_check_constraint("ck_documents_not_self_superseded", "documents", "superseded_by_id IS NULL OR superseded_by_id <> id")
    op.create_check_constraint("ck_documents_superseded_consistent", "documents", "superseded_by_id IS NULL OR superseded_at IS NOT NULL")
    op.create_foreign_key("fk_documents_client_entity_scope", "documents", "knowledge_entities",
                          ["client_entity_id", "scope_key"], ["id", "scope_key"], ondelete="RESTRICT")
    op.create_foreign_key("fk_documents_superseded_by_scope", "documents", "documents",
                          ["superseded_by_id", "scope_key"], ["id", "scope_key"], ondelete="SET NULL (superseded_by_id)")
    op.create_index("ix_documents_scope_permission", "documents", ["scope_key", "usage_permission"])
    op.create_index("ix_documents_provenance_class", "documents", ["provenance_class"])
    op.create_index("ix_documents_category", "documents", ["document_category"])
    op.create_index("ix_documents_client_entity", "documents", ["client_entity_id"])
    op.create_index("ix_documents_superseded_by", "documents", ["superseded_by_id"])

    # ---------------------------------------------------------------- document_chunks: inherited provenance
    op.add_column("document_chunks", sa.Column("provenance_class", sa.String(20), nullable=False, server_default=sa.text("'INTERNAL_CURATED'")))
    op.execute("UPDATE document_chunks c SET provenance_class = d.provenance_class FROM documents d WHERE d.id = c.document_id")
    op.create_check_constraint("ck_document_chunks_provenance_class", "document_chunks", _in("provenance_class", PROVENANCE))
    op.create_index("ix_document_chunks_provenance_class", "document_chunks", ["provenance_class"])

    # ---------------------------------------------------------------- document_claims
    op.create_table(
        "document_claims",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("document_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("scope_key", sa.String(100), nullable=False),
        sa.Column("chunk_index", sa.Integer, nullable=True),
        sa.Column("page", sa.Integer, nullable=True),
        sa.Column("metric", sa.String(50), nullable=False),
        sa.Column("value", sa.BigInteger, nullable=False),
        sa.Column("at_least", sa.Boolean, nullable=False, server_default=sa.text("false")),
        sa.Column("snippet", sa.Text, nullable=True),
        sa.Column("subject_type", sa.String(20), nullable=False),
        sa.Column("subject_key", sa.String(120), nullable=True),
        sa.Column("subject_label", sa.String(200), nullable=True),
        sa.Column("attribution", sa.String(40), nullable=False),
        sa.Column("ambiguity_reason", sa.String(60), nullable=True),
        sa.Column("review_status", sa.String(12), nullable=False, server_default=sa.text("'NONE'")),
        sa.Column("resolved_subject_type", sa.String(20), nullable=True),
        sa.Column("resolved_subject_key", sa.String(120), nullable=True),
        sa.Column("resolved_subject_label", sa.String(200), nullable=True),
        sa.Column("resolved_by", sa.String(100), nullable=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("review_note", sa.Text, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["document_id", "scope_key"], ["documents.id", "documents.scope_key"],
                                name="fk_document_claims_document_scope", ondelete="CASCADE"),
        sa.CheckConstraint(_in("subject_type", SUBJECTS), name="ck_document_claims_subject_type"),
        sa.CheckConstraint(_in("review_status", REVIEW), name="ck_document_claims_review_status"),
        sa.CheckConstraint("subject_type <> 'AMBIGUOUS' OR review_status <> 'NONE'", name="ck_document_claims_ambiguous_flagged"),
    )
    op.create_index("ix_document_claims_scope_metric", "document_claims", ["scope_key", "metric"])
    op.create_index("ix_document_claims_document", "document_claims", ["document_id"])
    op.create_index("ix_document_claims_scope_review", "document_claims", ["scope_key", "review_status"])

    # ---------------------------------------------------------------- claim_conflicts: per-subject conflicts
    op.add_column("claim_conflicts", sa.Column("subject_type", sa.String(20), nullable=False, server_default=sa.text("'COMPANY'")))
    op.add_column("claim_conflicts", sa.Column("subject_key", sa.String(120), nullable=False, server_default=sa.text("'company'")))
    op.add_column("claim_conflicts", sa.Column("subject_label", sa.String(200), nullable=True))
    op.drop_constraint("uq_claim_conflicts_scope_metric", "claim_conflicts", type_="unique")
    op.create_unique_constraint("uq_claim_conflicts_scope_subject_metric", "claim_conflicts",
                                ["scope_key", "subject_type", "subject_key", "metric"])
    op.create_check_constraint("ck_claim_conflicts_subject_type", "claim_conflicts",
                               "subject_type IN ('COMPANY', 'CLIENT', 'PRODUCT', 'INDUSTRY')")


def downgrade() -> None:
    bind = op.get_bind()
    n_perm = bind.execute(sa.text("SELECT count(*) FROM documents WHERE usage_permission <> 'UNDETERMINED' "
                                  "OR client_entity_id IS NOT NULL")).scalar()
    n_ent = bind.execute(sa.text("SELECT count(*) FROM knowledge_entities")).scalar()
    if n_perm or n_ent:
        raise RuntimeError(
            f"Refusing to downgrade 0008: {n_perm} document(s) carry usage-permission/client decisions and {n_ent} "
            "entities are registered. Downgrading would silently destroy governance decisions; remove them explicitly first.")
    op.drop_constraint("ck_claim_conflicts_subject_type", "claim_conflicts", type_="check")
    op.drop_constraint("uq_claim_conflicts_scope_subject_metric", "claim_conflicts", type_="unique")
    op.execute("DELETE FROM claim_conflicts a USING claim_conflicts b "
               "WHERE a.scope_key = b.scope_key AND a.metric = b.metric AND a.id > b.id")   # old unique key was (scope, metric)
    op.create_unique_constraint("uq_claim_conflicts_scope_metric", "claim_conflicts", ["scope_key", "metric"])
    for col in ("subject_label", "subject_key", "subject_type"):
        op.drop_column("claim_conflicts", col)
    op.drop_table("document_claims")
    op.drop_index("ix_document_chunks_provenance_class", table_name="document_chunks")
    op.drop_constraint("ck_document_chunks_provenance_class", "document_chunks", type_="check")
    op.drop_column("document_chunks", "provenance_class")
    for ix in ("ix_documents_superseded_by", "ix_documents_client_entity", "ix_documents_category",
               "ix_documents_provenance_class", "ix_documents_scope_permission"):
        op.drop_index(ix, table_name="documents")
    op.drop_constraint("fk_documents_superseded_by_scope", "documents", type_="foreignkey")
    op.drop_constraint("fk_documents_client_entity_scope", "documents", type_="foreignkey")
    for ck in ("ck_documents_superseded_consistent", "ck_documents_not_self_superseded", "ck_documents_category",
               "ck_documents_provenance_class", "ck_documents_usage_permission"):
        op.drop_constraint(ck, "documents", type_="check")
    for col in ("supersession_reason", "superseded_by_id", "source_url", "version_label", "document_date", "industry",
                "client_entity_id", "document_category", "provenance_class", "usage_permission_note",
                "usage_permission_set_at", "usage_permission_set_by", "usage_permission"):
        op.drop_column("documents", col)
    op.drop_table("knowledge_entities")
