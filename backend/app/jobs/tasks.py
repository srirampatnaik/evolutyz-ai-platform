import time
from app.jobs.celery_app import celery_app
from app.core.logging import logger


@celery_app.task(name="app.jobs.tasks.health_ping", bind=True)
def health_ping(self, payload: str = "ping") -> dict:
    """Sample background task to verify Celery worker functionality."""
    logger.info(f"[Celery Task {self.request.id}] Processing health_ping with payload: {payload}")
    return {
        "task_id": self.request.id,
        "payload": payload,
        "reply": f"pong: {payload}",
        "timestamp": time.time(),
        "status": "success",
    }

