"""Fix 2 (conflict-detection savepoint) and Fix 3 (concurrent duplicate ingestion)."""
import logging
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import pytest
from httpx import AsyncClient
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError, OperationalError

import app.brain.crawler.versioning as versioning
from app.brain.crawler.engine import CrawlEngine, url_hash
from app.brain.crawler.extractor import extract_page
from app.brain.crawler.pipeline import RACE_CONSTRAINTS, ingest_extracted_page, violated_constraint
from app.brain.ingestion.processor import process_ingestion_job
from app.brain.ingestion.storage import LocalFileStorage
from app.brain.ingestion.types import TransientIngestionError
from app.database.session import SyncSessionLocal
from app.models.crawl import ClaimConflict, WebPage, WebPageRevision
from app.models.knowledge import Document, DocumentChunk, IngestionJob, KnowledgeSource
from tests.crawl_helpers import (
    HOST, LONG, SMALL, FakeClock, FakeSite, article, html_page, job_row, make_engine, make_fetcher, make_job,
    make_source, pages, plain, run_crawl,
)
from tests.knowledge_helpers import BASE, EDITOR


@pytest.fixture(autouse=True)
def app_logger_enabled():
    """Alembic's in-process fileConfig (used by the test DB fixture) disables pre-existing loggers; production runs
    Alembic in a separate process. Re-enable ours so these tests can assert on what the application logs."""
    lg = logging.getLogger("evolutyz.brain")
    previous = lg.disabled
    lg.disabled = False
    yield
    lg.disabled = previous


def rows(model):
    with SyncSessionLocal() as s:
        return s.execute(select(model)).scalars().all()


def processed_site(paths_to_body):
    site = FakeSite().add("/robots.txt", "", ctype="text/plain")
    for path, html in paths_to_body.items():
        site.add(path, html)
    return site


# ====================================================================== FIX 2: conflict detection in a SAVEPOINT
def bad_integrity(session, scope_key):
    """Simulated bug: violates a NOT NULL constraint, which aborts a plain transaction."""
    session.execute(text("INSERT INTO claim_conflicts (id, scope_key, metric, status, occurrences)"
                         " VALUES (gen_random_uuid(), NULL, 'm', 'OPEN', '[]'::jsonb)"))


def bad_python(session, scope_key):
    raise ValueError("boom in conflict heuristics")


def crawl_one_unprocessed(kdir):
    site = processed_site({"/": plain("TestCo Home", [LONG * 3])})
    sid = make_source()
    queued = []
    run_crawl(make_engine(site, kdir, queued=queued), sid, max_depth=0)
    return sid, queued[0]


@pytest.mark.parametrize("failure,exc_name", [(bad_integrity, "IntegrityError"), (bad_python, "ValueError")])
def test_conflict_failure_does_not_roll_back_processed_chunks(knowledge_storage_dir, monkeypatch, caplog, failure, exc_name):
    sid, ingestion_job = crawl_one_unprocessed(knowledge_storage_dir)
    monkeypatch.setattr(versioning, "update_conflicts", failure)
    with caplog.at_level(logging.ERROR, logger="evolutyz.brain"):
        out = process_ingestion_job(ingestion_job, chunking=SMALL)

    assert out.status == "COMPLETED" and out.chunk_count > 0                         # processing succeeded
    with SyncSessionLocal() as s:
        doc = s.execute(select(Document)).scalar_one()
        assert doc.status == "PROCESSED" and doc.chunk_count == out.chunk_count and doc.error_code is None
        assert len(s.execute(select(DocumentChunk)).scalars().all()) == out.chunk_count   # chunks were NOT rolled back
        rev = s.execute(select(WebPageRevision)).scalar_one()
        page = s.execute(select(WebPage)).scalar_one()
        assert rev.is_current and page.status == "INGESTED" and page.current_document_id == doc.id   # activation kept
        job = s.get(IngestionJob, ingestion_job)
        assert job.status == "COMPLETED" and job.stage == "DONE" and job.error_code is None              # status stays accurate
        assert len(job.warnings) == 1 and job.warnings[0]["code"] == "CONFLICT_DETECTION_FAILED"
        assert exc_name in job.warnings[0]["message"] and job.warnings[0]["at"] and job.warnings[0]["stage"] == "CONFLICT_DETECTION"
        assert doc.doc_metadata["warnings"][0]["code"] == "CONFLICT_DETECTION_FAILED"
        assert doc.doc_metadata["provenance"]["url"]                               # earlier metadata intact
        assert s.execute(select(ClaimConflict)).scalars().all() == []
    logged = [r for r in caplog.records if "conflict detection failed" in r.getMessage()]
    assert logged and logged[0].levelno == logging.ERROR and logged[0].exc_info                        # logged WITH traceback


def test_failure_is_isolated_but_a_serious_database_error_is_not_hidden(knowledge_storage_dir, monkeypatch):
    sid, ingestion_job = crawl_one_unprocessed(knowledge_storage_dir)
    real_detection = versioning.update_conflicts

    def connection_lost(session, scope_key):
        raise OperationalError("SELECT 1", {}, Exception("server closed the connection unexpectedly"))

    monkeypatch.setattr(versioning, "update_conflicts", connection_lost)
    with pytest.raises(TransientIngestionError):                                    # NOT swallowed as a warning
        process_ingestion_job(ingestion_job, chunking=SMALL)
    with SyncSessionLocal() as s:
        assert s.execute(select(DocumentChunk)).scalars().all() == []                # whole transaction rolled back
        assert s.execute(select(WebPageRevision)).scalar_one().is_current is False
        job = s.get(IngestionJob, ingestion_job)
        assert job.status == "QUEUED" and job.error_code == "TRANSIENT_ERROR" and job.warnings == []
    monkeypatch.setattr(versioning, "update_conflicts", real_detection)             # the database "recovers": retry succeeds
    out = process_ingestion_job(ingestion_job, chunking=SMALL)
    assert out.status == "COMPLETED" and len(rows(DocumentChunk)) == out.chunk_count


def test_schema_errors_are_also_not_hidden(knowledge_storage_dir, monkeypatch):
    from sqlalchemy.exc import ProgrammingError

    sid, ingestion_job = crawl_one_unprocessed(knowledge_storage_dir)

    def missing_table(session, scope_key):
        session.execute(text("SELECT * FROM table_that_does_not_exist"))

    monkeypatch.setattr(versioning, "update_conflicts", missing_table)
    out = process_ingestion_job(ingestion_job, chunking=SMALL)
    assert out.status == "FAILED" and out.error_code == "UNEXPECTED_ERROR"        # surfaced as a visible failure
    assert rows(DocumentChunk) == [] and rows(Document)[0].status == "FAILED"


def test_conflicts_self_heal_on_the_next_successful_activation(knowledge_storage_dir, monkeypatch):
    site = processed_site({
        "/": plain("Home", [LONG * 2], links=["/about", "/story"]),
        "/about": plain("About", ["Founded in 2010 by placeholder people. " + LONG]),
        "/story": plain("Story", ["Founded in 2012 by placeholder people. " + LONG]),
    })
    queued = []
    run_crawl(make_engine(site, knowledge_storage_dir, queued=queued), make_source(), max_depth=1)
    assert len(queued) == 3
    jobs = {rows_.document_id: rows_.id for rows_ in rows(IngestionJob)}
    docs = {d.title: d.id for d in rows(Document)}
    real_detection = versioning.update_conflicts
    monkeypatch.setattr(versioning, "update_conflicts", bad_python)                 # detection broken for the first page
    assert process_ingestion_job(jobs[docs["About"]], chunking=SMALL).status == "COMPLETED"
    assert process_ingestion_job(jobs[docs["Home"]], chunking=SMALL).status == "COMPLETED"
    monkeypatch.setattr(versioning, "update_conflicts", real_detection)
    assert rows(ClaimConflict) == []                                                 # nothing flagged yet
    assert process_ingestion_job(jobs[docs["Story"]], chunking=SMALL).status == "COMPLETED"
    conflict = rows(ClaimConflict)[0]                                                # recomputed from ALL current pages
    assert conflict.metric == "founded_year" and {o["value"] for o in conflict.occurrences} == {2010, 2012}


async def test_warnings_are_visible_through_the_api(async_client: AsyncClient, knowledge_storage_dir, monkeypatch):
    sid, ingestion_job = crawl_one_unprocessed(knowledge_storage_dir)
    monkeypatch.setattr(versioning, "update_conflicts", bad_python)
    process_ingestion_job(ingestion_job, chunking=SMALL)
    job = (await async_client.get(f"{BASE}/jobs/{ingestion_job}", headers=EDITOR)).json()
    assert job["status"] == "COMPLETED" and job["warnings"][0]["code"] == "CONFLICT_DETECTION_FAILED"


def test_uploaded_documents_have_no_warnings_and_are_unaffected(knowledge_storage_dir):
    """The hook is a no-op for non-web documents."""
    from tests.knowledge_helpers import sample_txt

    sid = make_source(stype="TXT_DOCUMENT", domain="uploads.example")
    with SyncSessionLocal() as s:
        storage = LocalFileStorage(str(knowledge_storage_dir))
        key, data = "corporate/ab/up1", sample_txt()
        storage.put(key, data)
        import hashlib

        doc = Document(source_id=sid, scope_key="corporate", title="t", original_filename="a.txt", file_kind="TXT",
                       content_type="text/plain", size_bytes=len(data), content_hash=hashlib.sha256(data).hexdigest(),
                       storage_backend="local", storage_key=key, status="PENDING", doc_metadata={}, created_by="u")
        s.add(doc); s.flush()
        job = IngestionJob(document_id=doc.id, status="QUEUED", max_attempts=3, created_by="u")
        s.add(job); s.commit(); jid = job.id
    assert process_ingestion_job(jid, chunking=SMALL).status == "COMPLETED"
    assert rows(IngestionJob)[0].warnings == []


# ====================================================================== FIX 3: concurrent duplicate ingestion
class BarrierStorage(LocalFileStorage):
    """Makes N workers reach the INSERT phase together: each thread's first put() waits for the others, which
    forces every worker past the 'does this content exist?' check before anyone commits."""

    def __init__(self, root, parties=2):
        super().__init__(root)
        self.barrier = threading.Barrier(parties, timeout=20)
        self._local = threading.local()

    def put(self, key, data):
        if not getattr(self._local, "synced", False):
            self._local.synced = True
            self.barrier.wait()
        super().put(key, data)


def stored(kdir):
    return sorted(p.name for p in kdir.rglob("*") if p.is_file())


def seed_pages(urls, sid=None, scope="corporate"):
    sid = sid or make_source(scope=scope)
    ids = []
    with SyncSessionLocal() as s:
        for u in urls:
            p = WebPage(source_id=sid, scope_key=scope, url=u, url_hash=url_hash(u), domain="testco.example", depth=0,
                        discovered_via="SEED", status="DISCOVERED", page_metadata={})
            s.add(p); s.flush(); ids.append(p.id)
        s.commit()
    return sid, ids


def ingest_in_thread(storage, page_id, html, url):
    """What one worker does: load its own rows in its own session, then ingest."""
    with SyncSessionLocal() as s:
        page, source = s.get(WebPage, page_id), None
        source = s.get(KnowledgeSource, page.source_id)
        extracted = extract_page(html.encode(), url)
        page.last_fetched_at = datetime.now(timezone.utc)
        return ingest_extracted_page(
            s, page=page, source=source, extracted=extracted, raw_html=html.encode(), final_url=url, redirects=[],
            fetched_at=datetime.now(timezone.utc), created_by="erin", storage=storage, enqueue=lambda j: "t").status


def test_two_workers_ingesting_identical_content_create_exactly_one_document(knowledge_storage_dir):
    html = plain("Same Content", [LONG * 3, "identical body text " * 10])
    sid, (p1, p2) = seed_pages([f"https://{HOST}/a", f"https://{HOST}/b"])
    storage = BarrierStorage(str(knowledge_storage_dir), parties=2)
    with ThreadPoolExecutor(2) as pool:
        outcomes = sorted(pool.map(lambda args: ingest_in_thread(storage, *args),
                                   [(p1, html, f"https://{HOST}/a"), (p2, html, f"https://{HOST}/b")]))
    assert outcomes == ["DUPLICATE_CONTENT", "NEW_REVISION"]                          # explicit, not UNEXPECTED_ERROR

    docs, revs, jobs = rows(Document), rows(WebPageRevision), rows(IngestionJob)
    assert len(docs) == 1 and len(revs) == 1 and len(jobs) == 1                         # no duplicate rows
    by_status = {p.status: p for p in rows(WebPage)}
    assert set(by_status) == {"INGESTED", "SKIPPED"}
    loser = by_status["SKIPPED"]
    assert loser.error_code == "DUPLICATE_CONTENT" and loser.page_metadata["duplicate_of_document_id"] == str(docs[0].id)
    assert len(stored(knowledge_storage_dir)) == 2                                      # winner's doc + raw HTML only: loser cleaned up

    out = process_ingestion_job(jobs[0].id, chunking=SMALL)                             # winner's job -> chunks, once
    assert out.status == "COMPLETED"
    assert len(rows(DocumentChunk)) == out.chunk_count
    assert process_ingestion_job(jobs[0].id, chunking=SMALL).status == "SKIPPED"
    assert len(rows(DocumentChunk)) == out.chunk_count                                  # still no duplicate chunks


def test_many_workers_racing_on_identical_content_still_yield_one_document(knowledge_storage_dir):
    html = plain("Same Content", [LONG * 3, "identical body text " * 10])
    urls = [f"https://{HOST}/p{i}" for i in range(5)]
    sid, ids = seed_pages(urls)
    storage = BarrierStorage(str(knowledge_storage_dir), parties=5)
    with ThreadPoolExecutor(5) as pool:
        outcomes = list(pool.map(lambda args: ingest_in_thread(storage, *args), [(i, html, u) for i, u in zip(ids, urls)]))
    assert sorted(outcomes) == ["DUPLICATE_CONTENT"] * 4 + ["NEW_REVISION"]
    assert len(rows(Document)) == 1 and len(rows(WebPageRevision)) == 1 and len(stored(knowledge_storage_dir)) == 2


def test_two_workers_on_the_same_page_with_the_same_content(knowledge_storage_dir):
    html = plain("Same Page", [LONG * 3])
    sid, (pid,) = seed_pages([f"https://{HOST}/a"])
    storage = BarrierStorage(str(knowledge_storage_dir), parties=2)
    with ThreadPoolExecutor(2) as pool:
        outcomes = sorted(pool.map(lambda args: ingest_in_thread(storage, *args), [(pid, html, f"https://{HOST}/a")] * 2))
    assert outcomes == ["NEW_REVISION", "UNCHANGED"]                                    # the loser sees the winner's revision
    assert len(rows(WebPageRevision)) == 1 and len(rows(Document)) == 1 and len(stored(knowledge_storage_dir)) == 2


def test_two_workers_on_the_same_page_with_different_content_get_consecutive_revisions(knowledge_storage_dir):
    a, b = plain("Version", [LONG * 3, "edition A " * 10]), plain("Version", [LONG * 3, "edition B " * 10])
    sid, (pid,) = seed_pages([f"https://{HOST}/a"])
    storage = BarrierStorage(str(knowledge_storage_dir), parties=2)
    with ThreadPoolExecutor(2) as pool:
        outcomes = list(pool.map(lambda args: ingest_in_thread(storage, *args), [(pid, a, f"https://{HOST}/a"), (pid, b, f"https://{HOST}/a")]))
    assert outcomes == ["NEW_REVISION", "NEW_REVISION"]                                 # revision-number race handled
    assert sorted(r.revision_number for r in rows(WebPageRevision)) == [1, 2] and len(rows(Document)) == 2
    assert len(stored(knowledge_storage_dir)) == 4                                      # nothing orphaned by the loser's retry


def test_two_crawl_engines_with_identical_pages_both_complete_without_unexpected_errors(knowledge_storage_dir):
    """End to end: two sources in one brand scope serve identical content; both crawls run at the same moment."""
    html = plain("Shared Page", [LONG * 3, "identical content " * 10])
    storage = BarrierStorage(str(knowledge_storage_dir), parties=2)
    engines, jobs, sids = [], [], []
    for host in ("a.testco.example", "b.testco.example"):
        site = FakeSite().add("/robots.txt", "", ctype="text/plain", host=host).add("/", html, host=host)
        sid = make_source(domain=host)
        sids.append(sid)
        jobs.append(make_job(sid, max_depth=0))
        engines.append(CrawlEngine(fetcher=make_fetcher(site), storage=storage, enqueue=lambda j: "t", clock=FakeClock()))
    with ThreadPoolExecutor(2) as pool:
        outs = list(pool.map(lambda args: args[0].run(args[1]), zip(engines, jobs)))
    assert [o.status for o in outs] == ["COMPLETED", "COMPLETED"]
    assert sum(o.stats["pages_new_or_changed"] for o in outs) == 1 and sum(o.stats["pages_skipped"] for o in outs) == 1
    assert sum(o.stats["pages_failed"] for o in outs) == 0
    all_pages = [p for sid in sids for p in pages(sid).values()]
    assert sorted((p.status, p.error_code) for p in all_pages) == [("INGESTED", None), ("SKIPPED", "DUPLICATE_CONTENT")]
    assert not any(p.error_code == "UNEXPECTED_ERROR" for p in all_pages)
    assert len(rows(Document)) == 1 and len(stored(knowledge_storage_dir)) == 2


def test_a_non_race_integrity_error_is_still_raised_not_swallowed(knowledge_storage_dir):
    """Only the known race constraints are treated as 'lost a race'. Anything else is a real failure."""
    html = plain("Bad Source", [LONG * 3])
    sid, (pid,) = seed_pages([f"https://{HOST}/a"])
    with SyncSessionLocal() as s:
        page, source = s.get(WebPage, pid), s.get(KnowledgeSource, sid)
        ghost = KnowledgeSource(id=uuid.uuid4(), title="ghost", source_type="COMPANY_WEBSITE", scope_key="corporate",
                                scope_type="corporate", access_classification="PUBLIC", approval_status="APPROVED",
                                created_by="x")           # never added to the session: FK to a missing source
        with pytest.raises(IntegrityError):
            ingest_extracted_page(s, page=page, source=ghost, extracted=extract_page(html.encode(), "https://x/"),
                                  raw_html=html.encode(), final_url="https://x/", redirects=[],
                                  fetched_at=datetime.now(timezone.utc), created_by="erin",
                                  storage=LocalFileStorage(str(knowledge_storage_dir)), enqueue=lambda j: "t")
    assert stored(knowledge_storage_dir) == []                                          # and no orphaned objects either


def test_violated_constraint_extraction():
    class Diag:
        constraint_name = "uq_documents_scope_content_hash"

    class Orig(Exception):
        diag = Diag()

    assert violated_constraint(IntegrityError("x", {}, Orig("dup"))) == "uq_documents_scope_content_hash"
    assert violated_constraint(IntegrityError("x", {}, Exception("duplicate key value violates unique constraint "
                                                                 '"uq_web_page_revisions_page_number"'))) == "uq_web_page_revisions_page_number"
    assert violated_constraint(IntegrityError("x", {}, Exception("some other failure"))) is None
    assert set(RACE_CONSTRAINTS) == {"uq_documents_scope_content_hash", "uq_web_page_revisions_page_number",
                                     "uq_web_page_revisions_one_current"}


def test_concurrent_page_row_creation_is_handled(knowledge_storage_dir):
    """Two workers upserting the same URL at once: the loser adopts the winner's row instead of failing."""
    sid = make_source()
    engine = CrawlEngine()
    from app.brain.crawler.engine import _Ctx
    from app.brain.crawler.fetcher import RobotsPolicy

    url = f"https://{HOST}/race"
    with SyncSessionLocal() as winner_session:
        src = winner_session.get(KnowledgeSource, sid)
        ctx = _Ctx(source=src, opts=__import__("app.brain.crawler.engine", fromlist=["CrawlOptions"]).CrawlOptions(),
                   host=HOST, scheme="https", allowed_hosts=[HOST], created_by="erin", storage=None, fetcher=None,
                   started=0.0, external_hosts={})
        existing = engine._upsert_page(winner_session, ctx, url, 0, "SEED")
        winner_session.commit()
        existing_id = existing.id
    with SyncSessionLocal() as loser:
        real_execute, calls = loser.execute, {"n": 0}

        class Empty:
            def scalar_one_or_none(self):
                return None

        def first_lookup_misses(stmt, *a, **k):      # the loser's initial page SELECT ran before the winner committed
            if "FROM web_pages" in str(stmt) and calls["n"] == 0:
                calls["n"] += 1
                return Empty()
            return real_execute(stmt, *a, **k)

        loser.execute = first_lookup_misses
        src = loser.get(KnowledgeSource, sid)
        ctx2 = _Ctx(source=src, opts=ctx.opts, host=HOST, scheme="https", allowed_hosts=[HOST], created_by="erin",
                    storage=None, fetcher=None, started=0.0, external_hosts={})
        page = engine._upsert_page(loser, ctx2, url, 0, "SEED")
        assert page.id == existing_id
    assert len(rows(WebPage)) == 1
