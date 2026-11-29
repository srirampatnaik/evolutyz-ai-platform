from fastapi import APIRouter, Depends
from app.core.auth import Principal, Role, get_current_principal
from app.core.config import settings
from app.core.exceptions import AuthorizationError
from app.database.session import check_database_health
from app.services.redis_client import check_redis_health
from app.schemas.health import HealthResponse, DatabaseHealth, RedisHealth

router = APIRouter()


async def hosted_admin_guard(principal: Principal = Depends(get_current_principal)) -> None:
    """Hosted mode: the detailed report (database, extension versions) is for administrators, not for the public internet.
    The public liveness probe is the light ``/health`` in app/main.py, which never touches the database."""
    if Role.ADMIN not in principal.roles:
        raise AuthorizationError("Only administrators can read the detailed health report.")


@router.get("/health", response_model=HealthResponse)
async def get_health_v1() -> HealthResponse:
    """Detailed health check for API v1 checking DB, pgvector, and Redis."""
    db_health_raw = await check_database_health()
    redis_health_raw = await check_redis_health()

    db_health = DatabaseHealth(
        status=db_health_raw.get("status", "unknown"),
        pgvector_available=db_health_raw.get("pgvector_available", False),
        pgvector_version=db_health_raw.get("pgvector_version"),
        error=db_health_raw.get("error"),
    )

    redis_health = RedisHealth(
        status=redis_health_raw.get("status", "unknown"),
        redis_version=redis_health_raw.get("redis_version"),
        error=redis_health_raw.get("error"),
    )

    is_ok = (db_health.status == "connected") and (redis_health.status in ("connected", "disabled"))   # Redis is optional
    overall_status = "ok" if is_ok else "degraded"

    return HealthResponse(
        status=overall_status,
        project=settings.PROJECT_NAME,
        version=settings.VERSION,
        environment=settings.ENVIRONMENT,
        database=db_health,
        redis=redis_health,
    )

