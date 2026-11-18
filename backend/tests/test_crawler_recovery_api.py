"""Fix 1 (API): POST /crawl-jobs/{id}/retry, stale-aware start, authorization, sweeper task."""
import asyncio
import uuid

import pytest
from httpx import AsyncClient

from app.core.config import settings
from app.database.session import SyncSessionLocal
from sqlalchemy import text
from tests.crawl_helpers import age_job, job_row, make_job, make_source
from tests.knowledge_helpers import BASE, EDITOR, EDITOR2, REVIEWER

HOUR = 3600
SRC = {"title": "Company site", "source_type": "COMPANY_WEBSITE", "scope": "corporate",
       "source_url": "https://www.testco.example/", "access_classification": "PUBLIC"}


async def approved_source(client, **over):
    s = (await client.post(f"{BASE}/sources", json={**SRC, **over}, headers=EDITOR)).json()
    assert (await client.post(f"{BASE}/sources/{s['id']}/approve", headers=REVIEWER)).status_code == 200
    return uuid.UUID(s["id"])


def failed_job(sid, **kw):
    jid = make_job(sid)
    age_job(jid, status="FAILED", **kw)
    with SyncSessionLocal() as s:
        s.execute(text("UPDATE crawl_jobs SET error_code='CRAWL_ABORTED', finished_at=now() WHERE id=:i"), {"i": jid}); s.commit()
    return jid


async def retry(client, jid, headers=EDITOR):
    return await client.post(f"{BASE}/crawl-jobs/{jid}/retry", headers=headers)


# ------------------------------------------------------------------ retry: eligible
async def test_retry_a_failed_job_requeues_it_and_records_the_event(async_client: AsyncClient, crawl_queue):
    sid = await approved_source(async_client)
    jid = failed_job(sid, attempts=1)
    r = await retry(async_client, jid)
    assert r.status_code == 202, r.text
    body = r.json()
    assert body["status"] == "QUEUED" and body["attempts"] == 1 and body["max_attempts"] == settings.CRAWL_MAX_ATTEMPTS
    assert body["error_code"] is None and body["finished_at"] is None and body["stale"] is False
    ev = body["events"][0]
    assert ev["type"] == "RETRIED" and ev["by"] == "erin" and ev["previous_status"] == "FAILED" and ev["previous_error"] == "CRAWL_ABORTED"
    assert crawl_queue["crawls"] == [jid]
    row = job_row(jid)
    assert row["celery_task_id"] == "crawl-task-1" and row["lease_token"] is None
    assert (await async_client.get(f"{BASE}/sources/{sid}", headers=EDITOR)).json()["crawl_status"] == "QUEUED"


async def test_retry_a_stale_running_job(async_client: AsyncClient, crawl_queue):
    sid = await approved_source(async_client)
    jid = make_job(sid)
    age_job(jid, status="RUNNING", started_ago=2 * HOUR, heartbeat_ago=HOUR, lease="dead", attempts=1)
    got = (await async_client.get(f"{BASE}/crawl-jobs/{jid}", headers=EDITOR)).json()
    assert got["stale"] is True and got["heartbeat_at"] is not None and got["status"] == "RUNNING"
    r = await retry(async_client, jid)
    assert r.status_code == 202 and r.json()["status"] == "QUEUED" and r.json()["events"][0]["previous_status"] == "RUNNING"
    assert job_row(jid)["lease_token"] is None                                      # zombie worker fenced


async def test_retry_a_stale_queued_job_lost_message(async_client: AsyncClient, crawl_queue):
    sid = await approved_source(async_client)
    jid = make_job(sid)
    age_job(jid, queued_ago=settings.CRAWL_QUEUE_TIMEOUT_SECONDS + 60)
    assert (await retry(async_client, jid)).status_code == 202 and crawl_queue["crawls"] == [jid]


# ------------------------------------------------------------------ retry: refused
async def test_healthy_active_job_cannot_be_retried(async_client: AsyncClient, crawl_queue):
    sid = await approved_source(async_client)
    jid = make_job(sid)
    age_job(jid, status="RUNNING", started_ago=3 * HOUR, heartbeat_ago=3, lease="alive", attempts=1)   # long-running but beating
    r = await retry(async_client, jid)
    assert r.status_code == 409 and r.json()["details"]["code"] == "CRAWL_JOB_ACTIVE" and crawl_queue["crawls"] == []
    assert job_row(jid)["lease_token"] == "alive" and job_row(jid)["events"] == []
    fresh = make_job(await approved_source(async_client, title="Other", source_url="https://www.other-site.example/"))
    assert (await retry(async_client, fresh)).status_code == 409                    # fresh QUEUED job is healthy too


@pytest.mark.parametrize("status", ["COMPLETED", "COMPLETED_WITH_ERRORS"])
async def test_finished_jobs_cannot_be_retried(async_client: AsyncClient, status):
    sid = await approved_source(async_client)
    jid = make_job(sid)
    age_job(jid, status=status)
    r = await retry(async_client, jid)
    assert r.status_code == 409 and r.json()["details"]["code"] == "JOB_NOT_RETRYABLE"


async def test_retry_limit_is_enforced(async_client: AsyncClient, crawl_queue):
    sid = await approved_source(async_client)
    jid = failed_job(sid, attempts=settings.CRAWL_MAX_ATTEMPTS)
    r = await retry(async_client, jid)
    assert r.status_code == 409 and r.json()["details"]["code"] == "CRAWL_RETRY_LIMIT" and crawl_queue["crawls"] == []
    assert job_row(jid)["status"] == "FAILED"


async def test_stale_job_out_of_attempts_is_failed_not_called_healthy(async_client: AsyncClient, crawl_queue):
    sid = await approved_source(async_client)
    jid = make_job(sid)
    age_job(jid, status="RUNNING", heartbeat_ago=HOUR, lease="dead", attempts=settings.CRAWL_MAX_ATTEMPTS)
    r = await retry(async_client, jid)
    assert r.status_code == 409 and r.json()["details"]["code"] == "CRAWL_RETRY_LIMIT" and crawl_queue["crawls"] == []
    row = job_row(jid)
    assert row["status"] == "FAILED" and row["error_code"] == "MAX_ATTEMPTS_EXCEEDED" and row["lease_token"] is None
    assert row["events"][-1]["type"] == "MAX_ATTEMPTS_EXCEEDED"


async def test_only_one_active_crawl_per_source_even_on_retry(async_client: AsyncClient, crawl_queue):
    sid = await approved_source(async_client)
    old = failed_job(sid, attempts=1)
    new = (await async_client.post(f"{BASE}/sources/{sid}/crawl", headers=EDITOR)).json()     # a new crawl is active now
    r = await retry(async_client, old)
    assert r.status_code == 409 and r.json()["details"]["code"] == "CRAWL_ALREADY_ACTIVE"
    assert job_row(old)["status"] == "FAILED" and job_row(uuid.UUID(new["id"]))["status"] == "QUEUED"


async def test_concurrent_retries_queue_the_job_once(async_client: AsyncClient, crawl_queue):
    sid = await approved_source(async_client)
    jid = failed_job(sid, attempts=1)
    results = await asyncio.gather(*[retry(async_client, jid) for _ in range(5)])
    codes = sorted(r.status_code for r in results)
    assert codes == [202, 409, 409, 409, 409], codes
    assert crawl_queue["crawls"] == [jid] and len(job_row(jid)["events"]) == 1        # one enqueue, one event


async def test_retry_rechecks_permissions(async_client: AsyncClient):
    li = await approved_source(async_client, title="LinkedIn", source_type="SOCIAL_CONTENT",
                               source_url="https://www.linkedin.com/company/evolutyz-corp/")
    r = await retry(async_client, failed_job(li, attempts=1))
    assert r.status_code == 403 and r.json()["details"]["code"] == "APPROVED_ACCESS_ONLY"      # never fetched, even on retry
    unapproved = make_source(approved=False, scope="product:u")
    assert (await retry(async_client, failed_job(unapproved, attempts=1))).status_code == 403


async def test_retry_queue_outage_is_recorded(async_client: AsyncClient, monkeypatch):
    import app.brain.knowledge.crawl_service as cs

    def broken(job_id):
        raise ConnectionError("down")

    monkeypatch.setattr(cs, "enqueue_crawl_job", broken)
    sid = await approved_source(async_client)
    jid = failed_job(sid, attempts=1)
    r = await retry(async_client, jid)
    assert r.status_code == 202 and r.json()["status"] == "FAILED" and r.json()["error_code"] == "QUEUE_UNAVAILABLE"
    assert [e["type"] for e in r.json()["events"]] == ["RETRIED", "QUEUE_UNAVAILABLE"]


# ------------------------------------------------------------------ authorization / visibility
async def test_retry_authorization(async_client: AsyncClient):
    sid = await approved_source(async_client)
    jid = failed_job(sid, attempts=1)
    assert (await async_client.post(f"{BASE}/crawl-jobs/{jid}/retry")).status_code == 401
    assert (await retry(async_client, jid, headers=REVIEWER)).status_code == 403             # reviewers cannot trigger crawls
    brand = {"X-Dev-User-Id": "bob", "X-Dev-Roles": "brand_editor"}
    assert (await retry(async_client, jid, headers=brand)).status_code == 403
    assert (await retry(async_client, uuid.uuid4())).status_code == 404


async def test_retry_hidden_for_restricted_sources(async_client: AsyncClient):
    sid = await approved_source(async_client, access_classification="RESTRICTED")            # created by erin
    jid = failed_job(sid, attempts=1)
    assert (await retry(async_client, jid, headers=EDITOR2)).status_code == 404
    assert (await retry(async_client, jid)).status_code == 202


async def test_production_rejects_dev_headers_on_retry(async_client, monkeypatch):
    sid = await approved_source(async_client)
    jid = failed_job(sid, attempts=1)
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    assert (await retry(async_client, jid)).status_code == 401


# ------------------------------------------------------------------ start_crawl and stale jobs
async def test_starting_a_crawl_replaces_a_stale_active_job(async_client: AsyncClient, crawl_queue):
    sid = await approved_source(async_client)
    stuck = make_job(sid)
    age_job(stuck, status="RUNNING", started_ago=2 * HOUR, heartbeat_ago=HOUR, lease="dead", attempts=1)
    r = await async_client.post(f"{BASE}/sources/{sid}/crawl", headers=EDITOR)
    assert r.status_code == 202 and r.json()["id"] != str(stuck) and r.json()["status"] == "QUEUED"   # source is not locked out
    old = job_row(stuck)
    assert old["status"] == "FAILED" and old["error_code"] == "STALE_ABANDONED" and old["lease_token"] is None
    assert old["events"][0]["type"] == "ABANDONED_STALE" and old["events"][0]["by"] == "erin"


async def test_starting_a_crawl_is_still_refused_while_a_healthy_one_runs(async_client: AsyncClient):
    sid = await approved_source(async_client)
    running = make_job(sid)
    age_job(running, status="RUNNING", started_ago=5 * HOUR, heartbeat_ago=4, lease="alive", attempts=1)
    r = await async_client.post(f"{BASE}/sources/{sid}/crawl", headers=EDITOR)
    assert r.status_code == 409 and r.json()["details"]["job_id"] == str(running)
    assert job_row(running)["status"] == "RUNNING"


async def test_new_crawl_jobs_record_the_attempt_cap(async_client: AsyncClient):
    sid = await approved_source(async_client)
    body = (await async_client.post(f"{BASE}/sources/{sid}/crawl", headers=EDITOR)).json()
    assert body["max_attempts"] == settings.CRAWL_MAX_ATTEMPTS and body["events"] == [] and body["stale"] is False


# ------------------------------------------------------------------ sweeper task
def test_sweeper_task_and_schedule(monkeypatch):
    import app.brain.crawler.queue as queue_mod
    from app.jobs.celery_app import celery_app
    from app.jobs.tasks import recover_stale_crawls

    assert "app.jobs.tasks.recover_stale_crawls" in celery_app.tasks
    assert celery_app.conf.beat_schedule["recover-stale-crawls"]["task"] == "app.jobs.tasks.recover_stale_crawls"
    queued = []
    monkeypatch.setattr(queue_mod, "enqueue_crawl_job", lambda j: queued.append(j) or "t")
    sid = make_source()
    jid = make_job(sid)
    age_job(jid, status="RUNNING", heartbeat_ago=HOUR, attempts=1)
    result = recover_stale_crawls.apply().get()
    assert result == {"recovered": [{"job_id": str(jid), "action": "REQUEUED"}]} and queued == [jid]
    assert recover_stale_crawls.apply().get() == {"recovered": []}                      # idempotent: nothing left to do


def test_worker_start_hook_is_registered_and_never_blocks_start(monkeypatch):
    from celery.signals import worker_ready

    import app.jobs.celery_app as celery_mod
    import app.brain.crawler.recovery as rec

    assert any(getattr(r(), "__name__", "") == "_recover_on_worker_start" for _, r in worker_ready.receivers if r())
    monkeypatch.setattr(rec, "recover_stale_crawl_jobs", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("db down")))
    celery_mod._recover_on_worker_start()                                                # must swallow the error
