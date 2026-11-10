from celery import Celery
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

if __name__ == "__main__":
    celery_app.start()

