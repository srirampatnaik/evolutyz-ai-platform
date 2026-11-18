"""Migration 0005 (knowledge ingestion): round trip and key integrity objects."""
import os

import pytest

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text

from app.core.config import settings

TABLES = {"knowledge_sources", "documents", "document_chunks", "ingestion_jobs"}


def _cfg() -> Config:
    root = os.path.dirname(os.path.dirname(__file__))
    cfg = Config(os.path.join(root, "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(root, "alembic"))
    return cfg


def _tables(conn):
    return {r[0] for r in conn.execute(text("SELECT tablename FROM pg_tables WHERE schemaname='public'"))}


def test_upgrade_downgrade_roundtrip_leaves_brand_tables_untouched():
    cfg, engine = _cfg(), create_engine(settings.sync_database_uri)
    try:
        command.downgrade(cfg, "0004_approved_iff_active")
        with engine.begin() as conn:
            tables = _tables(conn)
            assert not (TABLES & tables)                                     # knowledge tables gone
            assert {"brand_constitutions", "brand_constitution_events"} <= tables  # Milestone 2 untouched
    finally:
        command.upgrade(cfg, "head")
    with engine.begin() as conn:
        assert TABLES <= _tables(conn)
    engine.dispose()


def test_integrity_objects_exist():
    engine = create_engine(settings.sync_database_uri)
    with engine.begin() as conn:
        constraints = {r[0] for r in conn.execute(text(
            "SELECT conname FROM pg_constraint WHERE connamespace = 'public'::regnamespace"))}
        indexes = {r[0] for r in conn.execute(text("SELECT indexname FROM pg_indexes WHERE schemaname='public'"))}
        cols = {r[0] for r in conn.execute(text(
            "SELECT column_name FROM information_schema.columns WHERE table_name='document_chunks'"))}
    engine.dispose()
    assert {"uq_documents_scope_content_hash",          # duplicate prevention per brand scope
            "fk_documents_source_scope",                # scope isolation: composite FKs
            "fk_document_chunks_document_scope",
            "uq_document_chunks_document_index",
            "ck_knowledge_sources_approval", "ck_knowledge_sources_access", "ck_knowledge_sources_type",
            "ck_documents_status", "ck_ingestion_jobs_status"} <= constraints
    assert {"uq_ingestion_jobs_one_active_per_document", "ix_documents_scope_status",
            "ix_knowledge_sources_scope_approval", "ix_document_chunks_scope"} <= indexes
    assert not {"embedding", "search_vector"} & cols      # Milestone 4 territory: intentionally absent


# ====================================================================== migration 0008 (knowledge governance)
def test_migration_0008_backfills_provenance_and_links_existing_supersession():
    """Existing rows are classified from what they already say they are; nothing becomes marketing-usable."""
    cfg, engine = _cfg(), create_engine(settings.sync_database_uri)
    ids = {k: f"00000000-0000-0000-0000-0000000000{n:02d}" for n, k in enumerate(("src", "web_old", "web_new", "up", "page", "ch1", "ch2", "rev1", "rev2"), 10)}
    try:
        command.downgrade(cfg, "0007_crawl_liveness_and_warnings")
        with engine.begin() as c:
            cols = {r[0] for r in c.execute(text("SELECT column_name FROM information_schema.columns WHERE table_name='documents'"))}
            assert not ({"usage_permission", "provenance_class", "superseded_by_id"} & cols)
            c.execute(text("INSERT INTO knowledge_sources (id, title, source_type, scope_key, scope_type, access_classification, approval_status,"
                           " created_by, domain) VALUES (:s,'s','COMPANY_WEBSITE','corporate','corporate','PUBLIC','APPROVED','u','x.example')"), {"s": ids["src"]})
            doc = ("INSERT INTO documents (id, source_id, scope_key, title, original_filename, file_kind, content_type, size_bytes, content_hash,"
                   " storage_backend, storage_key, status, metadata, created_by, approval_status, superseded_at) VALUES (:i,:s,'corporate','t','f.md','MARKDOWN',"
                   "'text/markdown',5,:h,'local',:k,'PROCESSED', CAST(:m AS jsonb),'u','APPROVED', :sup)")
            web_meta = '{"origin":"web","provenance":{"url":"https://x.example/page","published_at":"2026-01-10T09:00:00+00:00"}}'
            c.execute(text(doc), {"i": ids["web_old"], "s": ids["src"], "h": "a" * 64, "k": "k1", "m": web_meta, "sup": "2026-02-01T00:00:00+00"})
            c.execute(text(doc), {"i": ids["web_new"], "s": ids["src"], "h": "b" * 64, "k": "k2", "m": web_meta, "sup": None})
            c.execute(text(doc), {"i": ids["up"], "s": ids["src"], "h": "c" * 64, "k": "k3", "m": "{}", "sup": None})
            c.execute(text("INSERT INTO web_pages (id, source_id, scope_key, url, url_hash, domain, depth, discovered_via, status, current_document_id, metadata)"
                           " VALUES (:p,:s,'corporate','https://x.example/page',:h,'x.example',0,'SEED','INGESTED',:cur,'{}'::jsonb)"),
                      {"p": ids["page"], "s": ids["src"], "h": "d" * 64, "cur": ids["web_new"]})
            for rev, d, n in ((ids["rev1"], ids["web_old"], 1), (ids["rev2"], ids["web_new"], 2)):
                c.execute(text("INSERT INTO web_page_revisions (id, page_id, revision_number, document_id, content_hash, fetched_at, claims, is_current)"
                               " VALUES (:r,:p,:n,:d,:h,now(),'[]'::jsonb,:cur)"), {"r": rev, "p": ids["page"], "n": n, "d": d, "h": "e" * 64, "cur": n == 2})
            ch = ("INSERT INTO document_chunks (id, document_id, scope_key, chunk_index, content, heading_path, char_count, token_estimate, content_hash, metadata)"
                  " VALUES (:i,:d,'corporate',0,'c','[]'::jsonb,1,1,:h,'{}'::jsonb)")
            c.execute(text(ch), {"i": ids["ch1"], "d": ids["web_new"], "h": "f" * 64})
            c.execute(text(ch), {"i": ids["ch2"], "d": ids["up"], "h": "9" * 64})
            c.execute(text("INSERT INTO claim_conflicts (id, scope_key, metric, status, occurrences) VALUES (gen_random_uuid(),'corporate','countries','OPEN','[]'::jsonb)"))

        command.upgrade(cfg, "head")

        with engine.begin() as c:
            row = lambda i: c.execute(text("SELECT provenance_class, usage_permission, source_url, document_date, superseded_by_id::text, client_entity_id"
                                           " FROM documents WHERE id=:i"), {"i": ids[i]}).one()
            old, new, up = row("web_old"), row("web_new"), row("up")
            assert old[0] == new[0] == "PUBLIC_CRAWLED" and up[0] == "INTERNAL_CURATED"                         # derived, not guessed
            assert old[1] == new[1] == up[1] == "UNDETERMINED"                                                 # nothing became marketing-usable
            assert old[2] == "https://x.example/page" and str(old[3]) == "2026-01-10" and up[2] is None and up[3] is None
            assert old[4] == ids["web_new"] and new[4] is None and up[4] is None                                # supersession link reconstructed
            chunk = lambda i: c.execute(text("SELECT provenance_class FROM document_chunks WHERE id=:i"), {"i": ids[i]}).scalar()
            assert chunk("ch1") == "PUBLIC_CRAWLED" and chunk("ch2") == "INTERNAL_CURATED"                      # inherited by chunks
            conflict = c.execute(text("SELECT subject_type, subject_key FROM claim_conflicts")).one()
            assert tuple(conflict) == ("COMPANY", "company")                                                    # legacy conflicts keep their meaning
    finally:
        command.upgrade(cfg, "head")
        with engine.begin() as c:
            c.execute(text("TRUNCATE claim_conflicts, web_page_revisions, web_pages, document_claims, document_chunks, documents, knowledge_entities, knowledge_sources CASCADE"))
        engine.dispose()


def test_migration_0008_objects_and_reversal_guard():
    cfg, engine = _cfg(), create_engine(settings.sync_database_uri)
    with engine.begin() as c:
        cons = {r[0] for r in c.execute(text("SELECT conname FROM pg_constraint WHERE connamespace='public'::regnamespace"))}
        idx = {r[0] for r in c.execute(text("SELECT indexname FROM pg_indexes WHERE schemaname='public'"))}
    assert {"ck_documents_usage_permission", "ck_documents_provenance_class", "ck_documents_category", "ck_documents_not_self_superseded",
            "ck_documents_superseded_consistent", "fk_documents_client_entity_scope", "fk_documents_superseded_by_scope",
            "uq_knowledge_entities_scope_type_slug", "fk_document_claims_document_scope", "ck_document_claims_ambiguous_flagged",
            "uq_claim_conflicts_scope_subject_metric", "ck_document_chunks_provenance_class"} <= cons
    assert {"ix_documents_scope_permission", "ix_documents_provenance_class", "ix_document_chunks_provenance_class",
            "ix_document_claims_scope_review"} <= idx
    # downgrade refuses to silently destroy governance decisions
    from tests.governance_helpers import make_doc, make_entity

    make_entity("Acme Foods")
    try:
        with pytest.raises(Exception) as exc:
            command.downgrade(cfg, "0007_crawl_liveness_and_warnings")
        assert "Refusing to downgrade 0008" in str(exc.value)
    finally:
        with engine.begin() as c:
            c.execute(text("TRUNCATE knowledge_entities, knowledge_sources CASCADE"))
        command.upgrade(cfg, "head")
        engine.dispose()
