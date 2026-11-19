"""Celery crawl tasks and migration 0006."""
import os
import uuid

from alembic import command
from alembic.config import Config
from sqlalchemy import select, text
from tests.db_roles import new_owner_engine  # privileged identity: DDL, TRUNCATE, trigger/migration proofs

import app.brain.crawler.engine as engine_mod
from app.database.session import SyncSessionLocal
from app.jobs.celery_app import celery_app
from app.jobs.tasks import crawl_source, reingest_web_page
from app.models.crawl import CrawlJob, WebPage
from app.models.knowledge import Document
from tests.crawl_helpers import FakeSite, LONG, article, make_engine, make_fetcher, make_job, make_source, SMALL


def test_crawl_tasks_are_registered_with_long_time_limits():
    assert "app.jobs.tasks.crawl_source" in celery_app.tasks and "app.jobs.tasks.reingest_web_page" in celery_app.tasks
    assert crawl_source.time_limit > celery_app.conf.task_time_limit            # crawls need more than the 300s default


def test_crawl_task_runs_the_engine_and_redelivery_is_harmless(monkeypatch, knowledge_storage_dir):
    site = FakeSite().add("/robots.txt", "", ctype="text/plain").add("/", article("TestCo Home", [LONG * 2]))
    monkeypatch.setattr(engine_mod, "SafeFetcher", lambda: make_fetcher(site))
    import app.brain.ingestion.processor as proc

    ran = []
    monkeypatch.setattr(engine_mod, "enqueue_ingestion_job", lambda jid: ran.append(jid) or "t")   # no broker in tests
    sid = make_source()
    jid = make_job(sid, max_depth=0)
    first = crawl_source.apply(args=[str(jid)]).get()
    assert first["status"] == "COMPLETED" and first["stats"]["pages_new_or_changed"] == 1 and len(ran) == 1
    assert crawl_source.apply(args=[str(jid)]).get()["status"] == "SKIPPED"
    proc.process_ingestion_job(ran[0], chunking=SMALL)                          # existing pipeline picks the queued document up
    with SyncSessionLocal() as s:
        assert s.execute(select(Document)).scalar_one().status == "PROCESSED"


def test_reingest_task_runs_for_one_page(monkeypatch, knowledge_storage_dir):
    site = FakeSite().add("/robots.txt", "", ctype="text/plain").add("/", article("TestCo Home", [LONG * 2]))
    monkeypatch.setattr(engine_mod, "SafeFetcher", lambda: make_fetcher(site))
    monkeypatch.setattr(engine_mod, "enqueue_ingestion_job", lambda jid: "t")
    sid = make_source()
    make_engine(site, knowledge_storage_dir).run(make_job(sid, max_depth=0))
    with SyncSessionLocal() as s:
        pid = s.execute(select(WebPage.id)).scalars().first()
    result = reingest_web_page.apply(args=[str(pid), False]).get()
    assert result["status"] in ("UNCHANGED", "INGESTED") and result["page_id"] == str(pid)
    assert reingest_web_page.apply(args=[str(uuid.uuid4()), False]).get()["status"] == "NOT_FOUND"


# ------------------------------------------------------------------ migration 0006
def _cfg():
    root = os.path.dirname(os.path.dirname(__file__))
    cfg = Config(os.path.join(root, "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(root, "alembic"))
    return cfg


def test_migration_0006_roundtrip_and_objects():
    cfg, engine = _cfg(), new_owner_engine()
    try:
        command.downgrade(cfg, "0005_knowledge_ingestion")
        with engine.begin() as c:
            tables = {r[0] for r in c.execute(text("SELECT tablename FROM pg_tables WHERE schemaname='public'"))}
            assert not ({"web_pages", "web_page_revisions", "crawl_jobs", "claim_conflicts"} & tables)
            cols = {r[0] for r in c.execute(text("SELECT column_name FROM information_schema.columns WHERE table_name='documents'"))}
            assert "approval_status" not in cols and "superseded_at" not in cols
    finally:
        command.upgrade(cfg, "head")
    with engine.begin() as c:
        cons = {r[0] for r in c.execute(text("SELECT conname FROM pg_constraint WHERE connamespace='public'::regnamespace"))}
        idx = {r[0] for r in c.execute(text("SELECT indexname FROM pg_indexes WHERE schemaname='public'"))}
    engine.dispose()
    assert {"uq_web_pages_source_url", "fk_web_pages_source_scope", "uq_web_page_revisions_page_number", "ck_documents_approval",
            "ck_knowledge_sources_trust_class", "ck_knowledge_sources_crawl_policy", "uq_claim_conflicts_scope_subject_metric",
            "ck_web_pages_status", "ck_crawl_jobs_status"} <= cons
    assert {"uq_crawl_jobs_one_active_per_source", "uq_web_page_revisions_one_current", "ix_web_pages_source_status"} <= idx


def test_downgrade_refuses_to_destroy_public_web_sources():
    import pytest

    cfg = _cfg()
    sid = make_source(stype="THIRD_PARTY_ARTICLE", trust="THIRD_PARTY")
    try:
        with pytest.raises(Exception) as exc:
            command.downgrade(cfg, "0005_knowledge_ingestion")
        assert "Refusing to downgrade" in str(exc.value)
    finally:
        engine = new_owner_engine()          # the runtime role never deletes source rows; this cleanup is privileged
        try:
            with engine.begin() as c:
                c.execute(text("DELETE FROM knowledge_sources"))
        finally:
            engine.dispose()
        command.upgrade(cfg, "head")


def test_existing_sources_and_documents_stay_valid_after_upgrade():
    """Pre-0006 rows (no web fields) remain valid: defaults apply and nothing is auto-approved."""
    cfg, engine = _cfg(), new_owner_engine()
    try:
        command.downgrade(cfg, "0005_knowledge_ingestion")
        with engine.begin() as c:
            c.execute(text("INSERT INTO knowledge_sources (id, title, source_type, scope_key, scope_type, access_classification,"
                           " approval_status, created_by) VALUES ('00000000-0000-0000-0000-0000000000b1','old','PDF_DOCUMENT','corporate',"
                           "'corporate','INTERNAL','PENDING','u')"))
            c.execute(text("INSERT INTO documents (id, source_id, scope_key, title, original_filename, file_kind, content_type, size_bytes,"
                           " content_hash, storage_backend, storage_key, status, metadata, created_by) VALUES ('00000000-0000-0000-0000-0000000000d1',"
                           "'00000000-0000-0000-0000-0000000000b1','corporate','t','f.pdf','PDF','application/pdf',1,'h','local','k','PROCESSED','{}'::jsonb,'u')"))
        command.upgrade(cfg, "head")
        with engine.begin() as c:
            src = c.execute(text("SELECT crawl_policy, crawl_status, trust_class, domain FROM knowledge_sources")).one()
            doc = c.execute(text("SELECT approval_status, superseded_at FROM documents")).one()
        assert tuple(src) == ("AUTO", "NEVER_CRAWLED", None, None) and tuple(doc) == ("PENDING", None)
    finally:
        command.upgrade(cfg, "head")
        with engine.begin() as c:
            c.execute(text("TRUNCATE ingestion_jobs, document_chunks, documents, knowledge_sources CASCADE"))
        engine.dispose()


def test_migration_0007_roundtrip_defaults_and_constraints():
    """0007 adds crawl-job liveness columns and ingestion-job warnings; existing rows keep working."""
    cfg, engine = _cfg(), new_owner_engine()
    try:
        command.downgrade(cfg, "0006_public_web_ingestion")
        with engine.begin() as c:
            cj = {r[0] for r in c.execute(text("SELECT column_name FROM information_schema.columns WHERE table_name='crawl_jobs'"))}
            ij = {r[0] for r in c.execute(text("SELECT column_name FROM information_schema.columns WHERE table_name='ingestion_jobs'"))}
            assert not ({"heartbeat_at", "lease_token", "max_attempts", "events"} & cj) and "warnings" not in ij
            c.execute(text("INSERT INTO knowledge_sources (id, title, source_type, scope_key, scope_type, access_classification,"
                           " approval_status, created_by, domain) VALUES ('00000000-0000-0000-0000-0000000000e1','s','COMPANY_WEBSITE',"
                           "'corporate','corporate','PUBLIC','APPROVED','u','x.example')"))
            c.execute(text("INSERT INTO crawl_jobs (id, source_id, status, options, stats, created_by) VALUES "
                           "('00000000-0000-0000-0000-0000000000f1','00000000-0000-0000-0000-0000000000e1','RUNNING','{}','{}','u')"))
        command.upgrade(cfg, "head")
        with engine.begin() as c:
            row = c.execute(text("SELECT heartbeat_at, lease_token, max_attempts, events, attempts FROM crawl_jobs")).one()
            assert tuple(row) == (None, None, 3, [], 0)                       # pre-existing job: safe defaults (stale via started_at)
            cons = {r[0] for r in c.execute(text("SELECT conname FROM pg_constraint WHERE conrelid='crawl_jobs'::regclass"))}
            assert "ck_crawl_jobs_attempts" in cons
            ij = {r[0] for r in c.execute(text("SELECT column_name FROM information_schema.columns WHERE table_name='ingestion_jobs'"))}
            assert "warnings" in ij
    finally:
        command.upgrade(cfg, "head")
        with engine.begin() as c:
            c.execute(text("TRUNCATE crawl_jobs, ingestion_jobs, document_chunks, documents, knowledge_sources CASCADE"))
        engine.dispose()
