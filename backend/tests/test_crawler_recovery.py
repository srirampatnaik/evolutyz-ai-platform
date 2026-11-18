"""Fix 1: stuck crawl-job recovery — heartbeat/lease, stale detection, atomic recovery, fencing, idempotency."""
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import select, text

from app.brain.crawler import recovery
from app.brain.crawler.engine import CrawlEngine
from app.brain.crawler.recovery import job_is_stale, recover_stale_crawl_jobs
from app.core.config import settings
from app.database.session import SyncSessionLocal
from app.models.crawl import CrawlJob, WebPage, WebPageRevision
from app.models.knowledge import Document, KnowledgeSource
from tests.crawl_helpers import (
    HOST, LONG, FakeSite, age_job, article, html_page, job_row, make_engine, make_job, make_source, pages, run_crawl,
)


def plain(title, paragraphs, links=()):
    """A page without the shared nav bar (whose /about link 404s) so crawl statistics are exact."""
    body = "".join(f"<p>{p}</p>" for p in paragraphs) + "".join(f'<p><a href="{l}">link</a></p>' for l in links)
    return html_page(title, body, nav=False)

HOUR = 3600


@pytest.fixture
def site():
    return FakeSite().add("/robots.txt", "User-agent: *\nDisallow: /private/\n", ctype="text/plain")


def count(model):
    with SyncSessionLocal() as s:
        return len(s.execute(select(model)).scalars().all())


def src_status(sid):
    with SyncSessionLocal() as s:
        return s.get(KnowledgeSource, sid).crawl_status


def sweep(queued=None):
    queued = queued if queued is not None else []
    return recover_stale_crawl_jobs(enqueue=lambda j: queued.append(j) or "t"), queued


# ------------------------------------------------------------------ heartbeat / lease
def test_claim_takes_a_lease_and_beats_the_heart_and_finish_clears_the_lease(site, knowledge_storage_dir):
    seen = {}

    def peek(request):
        import httpx
        seen["row"] = job_row(jid)
        return httpx.Response(200, text=article("Home", [LONG * 2]), headers={"content-type": "text/html"})

    site.add("/", peek)
    sid = make_source()
    jid = make_job(sid, max_depth=0)
    out = make_engine(site, knowledge_storage_dir).run(jid)
    assert seen["row"]["status"] == "RUNNING" and seen["row"]["lease_token"] and seen["row"]["heartbeat_at"]   # during the crawl
    assert seen["row"]["attempts"] == 1
    done = job_row(jid)
    assert out.status == "COMPLETED" and done["status"] == "COMPLETED" and done["lease_token"] is None and done["finished_at"]


def test_heartbeat_thread_keeps_beating_during_one_long_operation(site, knowledge_storage_dir):
    """A single slow request must not make a live crawl look dead."""
    import httpx

    beats = {}

    def slow(request):
        beats["before"] = job_row(jid)["heartbeat_at"]
        time.sleep(0.6)                                       # real time: longer than several beat intervals
        beats["after"] = job_row(jid)["heartbeat_at"]
        return httpx.Response(200, text=article("Home", [LONG * 2]), headers={"content-type": "text/html"})

    site.add("/", slow)
    sid = make_source()
    jid = make_job(sid, max_depth=0)
    make_engine(site, knowledge_storage_dir, heartbeat_interval=0.1).run(jid)
    assert beats["after"] > beats["before"]


def test_a_healthy_long_running_job_is_never_stale():
    sid = make_source()
    jid = make_job(sid)
    age_job(jid, status="RUNNING", started_ago=3 * HOUR, heartbeat_ago=5, lease="abc", attempts=1)   # started 3h ago, beating now
    results, queued = sweep()
    assert results == [] and queued == []                                                            # nothing to recover
    assert job_row(jid)["status"] == "RUNNING" and job_row(jid)["events"] == []
    with SyncSessionLocal() as s:
        assert job_is_stale(s.get(CrawlJob, jid)) is False
    age_job(jid, heartbeat_ago=settings.CRAWL_HEARTBEAT_TIMEOUT_SECONDS + 60)                        # now it stopped beating
    with SyncSessionLocal() as s:
        assert job_is_stale(s.get(CrawlJob, jid)) is True


def test_legacy_job_without_heartbeat_falls_back_to_started_at():
    sid = make_source()
    jid = make_job(sid)
    age_job(jid, status="RUNNING", started_ago=settings.CRAWL_HEARTBEAT_TIMEOUT_SECONDS + 60, clear_heartbeat=True)
    assert [r["action"] for r in sweep()[0]] == ["REQUEUED"]


# ------------------------------------------------------------------ recovery
def test_stale_running_job_is_requeued_atomically_with_an_event(site, knowledge_storage_dir):
    site.add("/", article("Home", [LONG * 2]))
    sid = make_source()
    jid = make_job(sid, max_depth=0)
    age_job(jid, status="RUNNING", started_ago=2 * HOUR, heartbeat_ago=HOUR, lease="dead-worker", attempts=1)
    results, queued = sweep()
    assert results == [{"job_id": jid, "action": "REQUEUED", "attempts": 1}] and queued == [jid]
    row = job_row(jid)
    assert row["status"] == "QUEUED" and row["lease_token"] is None and row["heartbeat_at"] is None and row["started_at"] is None
    assert [e["type"] for e in row["events"]] == ["RECOVERED_STALE"] and row["events"][0]["by"] == "system"
    assert row["attempts"] == 1 and row["celery_task_id"] == "t" and src_status(sid) == "QUEUED"
    out = make_engine(site, knowledge_storage_dir).run(jid)                                          # the re-queued job really runs
    after = job_row(jid)
    assert out.status == "COMPLETED" and after["status"] == "COMPLETED" and after["attempts"] == 2    # attempt count recorded
    assert [e["type"] for e in after["events"]] == ["RECOVERED_STALE"]                               # history kept


def test_lost_queue_message_is_recovered_but_a_fresh_queued_job_is_left_alone():
    lost, fresh = make_job(make_source()), make_job(make_source(scope="product:fresh"))
    age_job(lost, queued_ago=settings.CRAWL_QUEUE_TIMEOUT_SECONDS + 600)
    results, queued = sweep()
    assert [r["job_id"] for r in results] == [lost] and queued == [lost]
    assert job_row(fresh)["status"] == "QUEUED" and job_row(fresh)["events"] == []


def test_exhausted_attempts_fail_the_job_instead_of_looping_forever():
    sid = make_source()
    jid = make_job(sid)
    age_job(jid, status="RUNNING", heartbeat_ago=HOUR, attempts=3)           # max_attempts defaults to 3
    results, queued = sweep()
    row = job_row(jid)
    assert results[0]["action"] == "FAILED_EXHAUSTED" and queued == []
    assert row["status"] == "FAILED" and row["error_code"] == "MAX_ATTEMPTS_EXCEEDED" and row["lease_token"] is None
    assert [e["type"] for e in row["events"]] == ["MAX_ATTEMPTS_EXCEEDED"] and src_status(sid) == "FAILED"
    assert sweep()[0] == []                                                  # FAILED is not "active": no further action


def test_concurrent_sweepers_recover_a_job_exactly_once():
    sid = make_source()
    jid = make_job(sid)
    age_job(jid, status="RUNNING", heartbeat_ago=HOUR, attempts=1)
    queued, lock = [], threading.Lock()

    def enqueue(j):
        with lock:
            queued.append(j)
        return "t"

    with ThreadPoolExecutor(6) as pool:
        results = list(pool.map(lambda _: recover_stale_crawl_jobs(enqueue=enqueue), range(6)))
    assert len(queued) == 1 and sum(1 for r in results for x in r if x["action"] == "REQUEUED") == 1
    assert len(job_row(jid)["events"]) == 1                                  # one recovery event, one enqueue


def test_queue_outage_during_recovery_is_recorded_and_retryable():
    sid = make_source()
    jid = make_job(sid)
    age_job(jid, status="RUNNING", heartbeat_ago=HOUR, attempts=1)

    def broken(job_id):
        raise ConnectionError("broker down")

    results = recover_stale_crawl_jobs(enqueue=broken)
    row = job_row(jid)
    assert results[0]["action"] == "QUEUE_UNAVAILABLE" and row["status"] == "FAILED" and row["error_code"] == "QUEUE_UNAVAILABLE"
    assert [e["type"] for e in row["events"]] == ["RECOVERED_STALE", "QUEUE_UNAVAILABLE"]


# ------------------------------------------------------------------ fencing / claiming
def test_a_zombie_worker_is_fenced_out_after_recovery(site, knowledge_storage_dir):
    """Worker A stalls; the sweeper recovers the job; worker B completes it. When A wakes up it must not
    overwrite B's state or ingest anything."""
    import httpx

    site.add("/", plain("TestCo Home", [LONG * 2], links=["/second"]))
    site.add("/second", plain("Second", [LONG * 2, "second page " * 20]))
    state = {"phase": "A"}
    queued = []
    engine_b = make_engine(site, knowledge_storage_dir, inline=True)

    def robots_during_A(request):
        if state["phase"] == "A":
            state["phase"] = "B"                      # worker A "stalls" here: no heartbeat, then recovery + worker B
            age_job(jid, heartbeat_ago=HOUR)
            recover_stale_crawl_jobs(enqueue=lambda j: queued.append(j) or "t")
            state["b_outcome"] = engine_b.run(jid)
        return httpx.Response(200, text="User-agent: *\nDisallow: /private/\n", headers={"content-type": "text/plain"})

    site.add("/robots.txt", robots_during_A)
    sid = make_source()
    jid = make_job(sid, max_depth=1)
    out_a = make_engine(site, knowledge_storage_dir, inline=True).run(jid)

    assert state["b_outcome"].status == "COMPLETED" and queued == [jid]
    assert out_a.status == "ABANDONED" and out_a.error_code == "LEASE_LOST"           # A stopped without writing
    row = job_row(jid)
    assert row["status"] == "COMPLETED" and row["attempts"] == 2 and row["lease_token"] is None
    assert [e["type"] for e in row["events"]] == ["RECOVERED_STALE"]
    assert row["stats"]["pages_new_or_changed"] == 2                                  # B's statistics stand
    assert count(Document) == 2 and count(WebPageRevision) == 2 and src_status(sid) == "COMPLETED"


def test_finishing_without_the_lease_writes_nothing():
    sid = make_source()
    jid = make_job(sid)
    age_job(jid, status="RUNNING", lease="current-owner", heartbeat_ago=1, attempts=1)
    from app.models.crawl import CrawlJobStatus

    eng = CrawlEngine()
    with SyncSessionLocal() as s:
        assert eng._finish_job(s, jid, sid, CrawlJobStatus.COMPLETED, {"x": 1}, "stale-owner") is False
    row = job_row(jid)
    assert row["status"] == "RUNNING" and row["lease_token"] == "current-owner" and row["stats"] == {}
    with SyncSessionLocal() as s:
        assert eng._finish_job(s, jid, sid, CrawlJobStatus.COMPLETED, {"x": 1}, "current-owner") is True
    assert job_row(jid)["status"] == "COMPLETED"


def test_redelivered_message_for_a_running_healthy_job_is_ignored(site, knowledge_storage_dir):
    site.add("/", article("Home", [LONG * 2]))
    sid = make_source()
    jid = make_job(sid, max_depth=0)
    age_job(jid, status="RUNNING", heartbeat_ago=2, lease="other-worker", attempts=1)
    assert make_engine(site, knowledge_storage_dir).run(jid).status == "SKIPPED" and site.requests == []
    assert job_row(jid)["lease_token"] == "other-worker"


def test_stale_running_job_can_be_taken_over_by_a_redelivered_message(site, knowledge_storage_dir):
    site.add("/", article("Home", [LONG * 2]))
    sid = make_source()
    jid = make_job(sid, max_depth=0)
    age_job(jid, status="RUNNING", heartbeat_ago=HOUR, lease="dead", attempts=1)
    assert make_engine(site, knowledge_storage_dir).run(jid).status == "COMPLETED"
    row = job_row(jid)
    assert row["attempts"] == 2 and [e["type"] for e in row["events"]] == ["TAKEN_OVER"]


def test_claim_refuses_when_attempts_are_exhausted(site, knowledge_storage_dir):
    sid = make_source()
    jid = make_job(sid, max_depth=0)
    age_job(jid, attempts=3)
    out = make_engine(site, knowledge_storage_dir).run(jid)
    assert out.status == "FAILED" and out.error_code == "MAX_ATTEMPTS_EXCEEDED" and site.requests == []
    assert job_row(jid)["status"] == "FAILED" and src_status(sid) == "FAILED"


# ------------------------------------------------------------------ idempotency / no duplicate ingestion
def test_recovered_crawl_never_duplicates_pages_documents_or_revisions(site, knowledge_storage_dir):
    site.add("/", plain("TestCo Home", [LONG * 2], links=["/a", "/b"]))
    site.add("/a", plain("A", [LONG * 2, "page a " * 30])).add("/b", plain("B", [LONG * 2, "page b " * 30]))
    sid = make_source()
    eng = make_engine(site, knowledge_storage_dir, inline=True)
    jid = make_job(sid, max_depth=1)
    eng.run(jid)
    before = (count(Document), count(WebPage), count(WebPageRevision), count(__import__("app.models.knowledge", fromlist=["IngestionJob"]).IngestionJob))
    # the worker "died" after doing the work: leave the job RUNNING with a dead heartbeat, then recover and re-run
    age_job(jid, status="RUNNING", heartbeat_ago=HOUR, lease="dead", attempts=1)
    assert sweep()[0][0]["action"] == "REQUEUED"
    out = eng.run(jid)
    after = (count(Document), count(WebPage), count(WebPageRevision), count(__import__("app.models.knowledge", fromlist=["IngestionJob"]).IngestionJob))
    assert out.status == "COMPLETED" and after == before and out.stats["pages_unchanged"] >= 3
    assert job_row(jid)["attempts"] == 2


def test_recovery_after_partial_progress_completes_the_remaining_pages_only(site, knowledge_storage_dir):
    site.add("/", plain("TestCo Home", [LONG * 2], links=["/a", "/b"]))
    site.add("/a", plain("A", [LONG * 2, "page a " * 30])).add("/b", plain("B", [LONG * 2, "page b " * 30]))
    sid = make_source()
    jid = make_job(sid, max_depth=0)
    make_engine(site, knowledge_storage_dir, inline=True).run(jid)               # first run only got the home page
    assert count(Document) == 1
    age_job(jid, status="RUNNING", heartbeat_ago=HOUR, attempts=1)
    with SyncSessionLocal() as s:                                                 # widen the plan, as a retried job would run
        s.execute(text("UPDATE crawl_jobs SET options = jsonb_set(options, '{max_depth}', '1')")); s.commit()
    sweep()
    make_engine(site, knowledge_storage_dir, inline=True).run(jid)
    got = {u.rsplit("/", 1)[-1] or "home": p.status for u, p in pages(sid).items()}
    assert count(Document) == 3 and got == {"home": "UNCHANGED", "a": "INGESTED", "b": "INGESTED"}   # home skipped, rest done
