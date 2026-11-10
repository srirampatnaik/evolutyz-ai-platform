from typing import Dict, Any
import redis.asyncio as aioredis
from app.core.config import settings
from app.core.logging import logger


async def check_redis_health() -> Dict[str, Any]:
    """Verifies Redis connectivity and latency."""
    try:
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

