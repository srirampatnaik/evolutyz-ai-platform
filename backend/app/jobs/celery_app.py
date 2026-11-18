from celery import Celery
from celery.signals import worker_ready
from app.core.config import settings

celery_app = Celery(
    "evolutyz_worker",
    broker=settings.celery_broker,
    backend=settings.celery_backend,
    include=["app.jobs.tasks"],
)

celery_app.conf.update(
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    timezone="UTC",
    enable_utc=True,
    task_track_started=True,
    task_time_limit=300,
    task_soft_time_limit=270,
    worker_prefetch_multiplier=1,
)

MIN_SWEEP_SECONDS = 30.0   # floor: a misconfigured tiny interval must never hammer the database


def build_beat_schedule(sweep_seconds: float) -> dict:
    """Periodic schedule, executed by the dedicated ``celery_beat`` service (docker-compose.yml).

    ``expires`` equals the interval: if no worker is available, a queued sweep is discarded when the next one is
    due instead of piling up. The task is idempotent and race-free (one conditional UPDATE per job), so an
    accidental second Beat instance or a delayed duplicate would be harmless, but only ONE Beat should run."""
    interval = max(MIN_SWEEP_SECONDS, float(sweep_seconds))
    return {
        "recover-stale-crawls": {
            "task": "app.jobs.tasks.recover_stale_crawls",
            "schedule": interval,
            "options": {"expires": interval},
        },
    }


celery_app.conf.beat_schedule = build_beat_schedule(settings.CRAWL_RECOVERY_SWEEP_SECONDS)

# A sweep also runs once on every worker start-up (see worker_ready below), and a stale crawl is abandoned on the
# next start request, so recovery does not depend on Beat alone.


@worker_ready.connect
def _recover_on_worker_start(**_kwargs) -> None:  # pragma: no cover - exercised on real worker start
    """A worker that was killed mid-crawl leaves its job RUNNING; after restart, recover anything stale."""
    try:
        from app.brain.crawler.recovery import recover_stale_crawl_jobs

        recover_stale_crawl_jobs()
    except Exception as exc:   # never prevent the worker from starting
        from app.core.logging import logger

        logger.warning(f"[crawler] start-up stale-job recovery skipped: {exc.__class__.__name__}")


if __name__ == "__main__":
    celery_app.start()

