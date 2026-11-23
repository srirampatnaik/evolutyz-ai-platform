"""Celery Beat integration: schedule definition, real-scheduler dispatch, and docker-compose service rules."""
import os
from datetime import timedelta

import pytest
import yaml
from celery.beat import Scheduler

from app.core.config import settings
from app.jobs.celery_app import MIN_SWEEP_SECONDS, build_beat_schedule, celery_app
from app.jobs.tasks import recover_stale_crawls
from tests.crawl_helpers import age_job, job_row, make_job, make_source

TASK = "app.jobs.tasks.recover_stale_crawls"
ENTRY = "recover-stale-crawls"
HOUR = 3600
COMPOSE = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "docker-compose.yml")


# ------------------------------------------------------------------ schedule definition
def test_periodic_schedule_is_configured_for_the_recovery_task():
    entry = celery_app.conf.beat_schedule[ENTRY]
    assert entry["task"] == TASK and TASK in celery_app.tasks                      # points at a REGISTERED task
    assert entry["schedule"] == max(MIN_SWEEP_SECONDS, float(settings.CRAWL_RECOVERY_SWEEP_SECONDS))
    assert entry["options"] == {"expires": entry["schedule"]}                       # stale sweeps never pile up
    assert list(celery_app.conf.beat_schedule) == [ENTRY]                           # nothing else is scheduled
    assert celery_app.conf.timezone == "UTC" and celery_app.conf.enable_utc


def test_default_interval_is_five_minutes_which_is_well_inside_the_staleness_windows():
    assert settings.CRAWL_RECOVERY_SWEEP_SECONDS == 300
    assert settings.CRAWL_RECOVERY_SWEEP_SECONDS < settings.CRAWL_HEARTBEAT_TIMEOUT_SECONDS * 2   # a dead job is recovered promptly


@pytest.mark.parametrize("configured,effective", [(300, 300.0), (60, 60.0), (30, 30.0), (5, 30.0), (0, 30.0), (-10, 30.0)])
def test_interval_has_a_safety_floor(configured, effective):
    entry = build_beat_schedule(configured)[ENTRY]
    assert entry["schedule"] == effective and entry["options"]["expires"] == effective


# ------------------------------------------------------------------ the REAL Celery scheduler picks it up and runs it
def test_celery_scheduler_loads_the_entry_and_it_becomes_due_after_the_interval():
    sched = Scheduler(app=celery_app)
    assert list(sched.schedule) == [ENTRY]
    entry = sched.schedule[ENTRY]
    assert entry.task == TASK and entry.options["expires"] == celery_app.conf.beat_schedule[ENTRY]["schedule"]
    assert entry.is_due().is_due is False                                              # not due the instant Beat starts
    entry.last_run_at = entry.last_run_at - timedelta(seconds=celery_app.conf.beat_schedule[ENTRY]["schedule"] + 1)
    assert entry.is_due().is_due is True


def test_due_entry_dispatches_the_task_which_really_recovers_a_stale_crawl(monkeypatch):
    """Beat -> task dispatch (with the configured expiry) -> task execution -> a dead job is re-queued."""
    import app.brain.crawler.queue as queue_mod

    requeued, dispatched = [], []
    monkeypatch.setattr(queue_mod, "enqueue_crawl_job", lambda j: requeued.append(j) or "t")   # never reach a real broker
    real_apply_async = recover_stale_crawls.apply_async

    def run_inline(args=None, kwargs=None, **options):
        dispatched.append(options)
        return recover_stale_crawls.apply()                                            # what the worker would execute

    monkeypatch.setattr(recover_stale_crawls, "apply_async", run_inline)
    sid = make_source()
    stale, healthy = make_job(sid), make_job(make_source(scope="product:healthy"))
    age_job(stale, status="RUNNING", heartbeat_ago=HOUR, lease="dead-worker", attempts=1)
    age_job(healthy, status="RUNNING", heartbeat_ago=3, lease="alive", attempts=1)

    sched = Scheduler(app=celery_app)
    entry = sched.schedule[ENTRY]
    entry.last_run_at = entry.last_run_at - timedelta(hours=1)
    assert entry.is_due().is_due
    sched.apply_entry(sched.reserve(entry))                                             # what Beat's tick does for a due entry

    assert dispatched and dispatched[0]["expires"] == celery_app.conf.beat_schedule[ENTRY]["schedule"]
    assert dispatched[0]["headers"] == {"celery_beat_task": True}
    assert requeued == [stale]                                                          # only the stale job was recovered
    assert job_row(stale)["status"] == "QUEUED" and [e["type"] for e in job_row(stale)["events"]] == ["RECOVERED_STALE"]
    assert job_row(healthy)["status"] == "RUNNING" and job_row(healthy)["lease_token"] == "alive"
    assert sched.schedule[ENTRY].is_due().is_due is False                              # and it is rescheduled


def test_task_is_safe_to_run_repeatedly_or_twice_at_once(monkeypatch):
    """Even if two Beats (or a delayed duplicate) fired, the sweep recovers each job exactly once."""
    import app.brain.crawler.queue as queue_mod

    queued = []
    monkeypatch.setattr(queue_mod, "enqueue_crawl_job", lambda j: queued.append(j) or "t")
    jid = make_job(make_source())
    age_job(jid, status="RUNNING", heartbeat_ago=HOUR, attempts=1)
    first = recover_stale_crawls.apply().get()
    second = recover_stale_crawls.apply().get()
    assert first == {"recovered": [{"job_id": str(jid), "action": "REQUEUED"}]} and second == {"recovered": []}
    assert queued == [jid]


def test_worker_and_beat_use_the_same_celery_app_and_task_registry():
    assert celery_app.main == "evolutyz_worker" and "app.jobs.tasks" in celery_app.conf.include
    names = set(celery_app.tasks)
    assert {TASK, "app.jobs.tasks.crawl_source", "app.jobs.tasks.ingest_document",
            "app.jobs.tasks.reingest_web_page"} <= names                                # nothing existing was lost


# ------------------------------------------------------------------ docker-compose: one dedicated Beat service
@pytest.fixture(scope="module")
def compose():
    with open(COMPOSE) as fh:
        return yaml.safe_load(fh)["services"]


def env_map(service):
    return dict(item.split("=", 1) for item in service["environment"])


def test_a_dedicated_celery_beat_service_exists_and_runs_beat_for_our_app(compose):
    beat = compose["celery_beat"]
    cmd = beat["command"]
    assert "celery -A app.jobs.celery_app.celery_app beat" in cmd
    assert "--schedule=/tmp/" in cmd and "--pidfile=" in cmd                           # no state/pid files in the image tree
    assert beat["restart"] == "unless-stopped"


def test_exactly_one_beat_is_intended_to_run(compose):
    beat_services = [n for n, s in compose.items() if " beat" in str(s.get("command", "")) or "--beat" in str(s.get("command", ""))
                     or " -B" in str(s.get("command", ""))]
    assert beat_services == ["celery_beat"]                                            # the worker does NOT embed beat (no -B)
    assert " -B" not in compose["celery_worker"]["command"] and "--beat" not in compose["celery_worker"]["command"]
    beat = compose["celery_beat"]
    assert beat["container_name"] == "evolutyz-celery-beat"                            # fixed name => Compose refuses --scale
    assert "deploy" not in beat and "ports" not in beat and "scale" not in beat        # no replicas, nothing to load-balance


def test_beat_shares_the_workers_broker_redis_and_app_configuration(compose):
    worker_env, beat_env = env_map(compose["celery_worker"]), env_map(compose["celery_beat"])
    for key in ("CELERY_BROKER_URL", "CELERY_RESULT_BACKEND", "REDIS_URL", "DATABASE_URL", "ENVIRONMENT"):
        assert beat_env[key] == worker_env[key], key                                    # same broker => same queue the worker reads
    assert beat_env["CELERY_BROKER_URL"] == "redis://redis:6379/0"                      # the compose Redis service, not localhost
    assert beat_env["CRAWL_RECOVERY_SWEEP_SECONDS"] == "${CRAWL_RECOVERY_SWEEP_SECONDS:-300}"
    assert compose["celery_beat"]["build"] == compose["celery_worker"]["build"]         # same image => same task registry
    assert compose["celery_beat"]["networks"] == ["evolutyz-network"]
    # the worker alone is dual-homed (it brokers the isolated renderer's requests); Beat must never join the render network
    assert compose["celery_worker"]["networks"] == ["evolutyz-network", "render-net"]


def test_beat_waits_for_redis_and_has_least_privilege(compose):
    beat = compose["celery_beat"]
    assert beat["depends_on"]["redis"]["condition"] == "service_healthy"
    assert "volumes" not in beat                                                        # it only publishes messages: no file storage
    env = env_map(beat)
    assert not any(k.endswith("_API_KEY") or "SECRET" in k for k in env)                # no provider secrets


def test_existing_services_are_unchanged_by_the_beat_addition(compose):
    # db_provision and migrate: one-shot role/migration jobs (A.1); renderer: the isolated JavaScript renderer (Phase B)
    assert set(compose) == {"postgres", "redis", "db_provision", "migrate", "backend", "celery_worker", "celery_beat", "frontend", "renderer"}
    assert compose["celery_worker"]["command"] == "celery -A app.jobs.celery_app.celery_app worker --loglevel=info"
    assert "evolutyz_knowledge_data:/app/var/knowledge" in compose["celery_worker"]["volumes"]
    assert "evolutyz_knowledge_data:/app/var/knowledge" in compose["backend"]["volumes"]
