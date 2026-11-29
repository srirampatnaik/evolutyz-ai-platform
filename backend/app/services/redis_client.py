from typing import Dict, Any
from app.core.config import settings
from app.core.logging import logger


async def check_redis_health() -> Dict[str, Any]:
    """Verifies Redis connectivity and latency. Redis is OPTIONAL: with REDIS_URL empty (the hosted Blog Agent, which needs
    neither Redis nor Celery) it is reported as "disabled" and the ``redis`` package is never imported."""
    if not (settings.REDIS_URL or "").strip():
        return {"status": "disabled", "redis_version": None}
    try:
        import redis.asyncio as aioredis       # lazy: not installed in the hosted image
        client = aioredis.from_url(
            settings.REDIS_URL,
            socket_timeout=2.0,
            socket_connect_timeout=2.0,
        )
        ping_response = await client.ping()
        info = await client.info(section="server")
        redis_version = info.get("redis_version", "unknown")
        await client.aclose()

        return {
            "status": "connected" if ping_response else "unhealthy",
            "redis_version": redis_version,
        }
    except Exception as exc:
        logger.warning(f"Redis health check failed: {exc}")
        return {
            "status": "disconnected",
            "error": str(exc),
            "redis_version": None,
        }

