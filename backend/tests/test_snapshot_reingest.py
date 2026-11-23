"""Offline re-ingestion from stored snapshots: no network, existing versioning/supersession, governance never inherited."""
import pytest
from sqlalchemy import select, text

from app.brain.crawler.snapshot_reingest import reingest_source_from_snapshots
from app.brain.ingestion.storage import LocalFileStorage
from app.database.session import SyncSessionLocal
from app.models.crawl import WebPage, WebPageRevision
from app.models.knowledge import Document
from tests.crawl_helpers import HOST, LONG, FakeSite, SMALL, make_engine, make_source, run_crawl
from app.brain.ingestion.processor import process_ingestion_job


def spa(path_title: str) -> str:
    # an SPA-like page: static generic <title>, a real <h1>, and a scroll-reveal block the OLD extractor dropped
    return (f"<html><head><title>Site | Generic Title</title></head><body><div id='root'><h1>{path_title}</h1>"
            f"<p>{path_title} {LONG * 2}</p><div style=\"opacity: 0; transform: translateY(20px);\"><p>REVEALED {path_title} {LONG * 2}</p></div></div></body></html>")


@pytest.fixture
def crawled(knowledge_storage_dir):
    site = FakeSite().add("/robots.txt", "User-agent: *\nAllow: /\n", ctype="text/plain")
    site.add("/", spa("Home Heading Text")).add("/services/data", spa("Data Engineering Service"))
    sid = make_source()
    # the existing site was crawled with the OLD extraction (generic title, reveal text dropped)
    run_crawl(make_engine(site, knowledge_storage_dir, inline=True), sid,
              seed_urls=[f"https://{HOST}/", f"https://{HOST}/services/data"], max_depth=0)
    return sid, LocalFileStorage(str(knowledge_storage_dir))


def docs(sid):
    with SyncSessionLocal() as s:
        return list(s.execute(select(Document).where(Document.source_id == sid).order_by(Document.created_at)).scalars())


def test_snapshots_are_reextracted_into_new_pending_documents_and_the_old_ones_are_superseded(crawled, knowledge_storage_dir):
    sid, storage = crawled
    old = docs(sid)
    assert len(old) == 2 and all(d.title == "Site | Generic Title" for d in old)
    with SyncSessionLocal() as s:                         # simulate human decisions made on the OLD documents
        s.execute(text("UPDATE documents SET approval_status='APPROVED', usage_permission='EXTERNAL_MARKETING_OK' WHERE source_id=:i"), {"i": str(sid)})
        s.commit()
    queued = []

    def enqueue(job_id):
        queued.append(job_id)
        process_ingestion_job(job_id, storage=storage, chunking=SMALL)
        return "t"

    with SyncSessionLocal() as s:
        report = reingest_source_from_snapshots(s, sid, storage, enqueue)
    assert report.counts() == {"NEW_REVISION": 2} and len(queued) == 2
    everything = docs(sid)
    assert len(everything) == 4
    new = [d for d in everything if d.id not in {o.id for o in old}]
    assert sorted(d.title for d in new) == ["Data Engineering Service", "Home Heading Text"]       # unique titles from the H1
    assert all("REVEALED" in storage.get(d.storage_key).decode() for d in new)                     # reveal text kept
    # governance is NEVER inherited by the new documents
    assert all(d.approval_status == "PENDING" and d.usage_permission == "UNDETERMINED" and d.provenance_class == "PUBLIC_CRAWLED" for d in new)
    assert all(d.superseded_at is None for d in new)
    # the old documents are kept as history and superseded once the new ones were processed
    fresh_old = [d for d in everything if d.id in {o.id for o in old}]
    assert all(d.superseded_at is not None and d.superseded_by_id in {n.id for n in new} for d in fresh_old)
    with SyncSessionLocal() as s:
        assert s.execute(text("SELECT count(*) FROM web_page_revisions WHERE is_current")).scalar() == 2


def test_running_it_twice_changes_nothing_and_never_touches_the_network(crawled):
    sid, storage = crawled
    queued = []
    with SyncSessionLocal() as s:
        reingest_source_from_snapshots(s, sid, storage, lambda j: queued.append(j) or "t")
    # (jobs were only queued, not processed, so the page still has revision 2 pending: a second run sees identical text)
    with SyncSessionLocal() as s:
        again = reingest_source_from_snapshots(s, sid, storage, lambda j: queued.append(j) or "t")
    assert set(again.counts()) <= {"UNCHANGED"} and len(queued) == 2


def test_pages_without_a_snapshot_or_with_an_unreadable_one_are_reported_not_fatal(crawled):
    sid, storage = crawled
    with SyncSessionLocal() as s:
        s.execute(text("UPDATE web_page_revisions SET raw_storage_key = NULL WHERE page_id = (SELECT id FROM web_pages WHERE url LIKE '%/services/data')"))
        s.execute(text("UPDATE web_page_revisions SET raw_storage_key = 'does/not/exist' WHERE page_id = (SELECT id FROM web_pages WHERE url = :u)"), {"u": f"https://{HOST}/"})
        s.commit()
    with SyncSessionLocal() as s:
        report = reingest_source_from_snapshots(s, sid, storage, lambda j: "t")
    assert sorted(report.counts()) == ["NO_SNAPSHOT", "SNAPSHOT_UNREADABLE"] and len(docs(sid)) == 2
