from contextlib import asynccontextmanager
from typing import AsyncGenerator
from fastapi import FastAPI, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.core.config import settings
from app.core.logging import setup_logging, logger
from app.core.exceptions import EvolutyzBaseException
from app.api.v1.router import api_router
from app.api.v1.endpoints.health import get_health_v1


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    # Startup actions
    setup_logging()
    logger.info(f"Starting {settings.PROJECT_NAME} v{settings.VERSION} [{settings.ENVIRONMENT}, {settings.DEPLOYMENT_MODE}]")
    from app.blog.jobs.runner import get_job_runner
    runner = get_job_runner()
    if settings.is_hosted:
        await _assert_least_privilege_runtime()    # refuses to serve with an owner / migrator / superuser connection
    try:
        await runner.start()                       # lease-based recovery of interrupted jobs / images, then a LAZY sweeper
    except Exception as exc:                       # the API must still come up (e.g. before a migration was applied)
        logger.warning(f"[blog-job] start-up recovery skipped: {exc.__class__.__name__}")
    yield
    # Shutdown actions (SIGTERM): stop work, hand this instance's job leases back so a successor recovers them at once
    await runner.stop()
    logger.info(f"Shutting down {settings.PROJECT_NAME}")


async def _assert_least_privilege_runtime() -> None:
    """Hosted mode: the connection MUST be the restricted runtime role. A superuser, a role that can create roles / databases,
    or any member of the owner / migrator roles means owner credentials leaked onto the web service: refuse to start."""
    from sqlalchemy import text
    from app.database.privileges import MIGRATOR_ROLE, OWNER_ROLE
    from app.database.session import async_engine

    async with async_engine.connect() as conn:
        row = (await conn.execute(text(
            "SELECT current_user AS u, r.rolsuper, r.rolcreaterole, r.rolcreatedb, "
            "pg_has_role(current_user, :o, 'MEMBER') OR pg_has_role(current_user, :m, 'MEMBER') AS reaches_owner "
            "FROM pg_roles r WHERE r.rolname = current_user"), {"o": OWNER_ROLE, "m": MIGRATOR_ROLE})).mappings().one()
    if row["rolsuper"] or row["rolcreaterole"] or row["rolcreatedb"] or row["reaches_owner"] or row["u"] in (OWNER_ROLE, MIGRATOR_ROLE):
        raise RuntimeError("Refusing to start: the hosted service must connect as the restricted runtime role (evolutyz_app), "
                           "never as a superuser, owner, migrator or any role that can create roles or databases.")


_HOSTED = settings.is_hosted

app = FastAPI(
    title=settings.PROJECT_NAME,
    version=settings.VERSION,
    description="Centralized AI Platform for Evolutyz — Thin Agents, Fat Brain architecture.",
    # API documentation is never public in the hosted environment (it would advertise every endpoint to the internet).
    openapi_url=None if _HOSTED else f"{settings.API_V1_STR}/openapi.json",
    docs_url=None if _HOSTED else f"{settings.API_V1_STR}/docs",
    redoc_url=None if _HOSTED else f"{settings.API_V1_STR}/redoc",
    lifespan=lifespan,
)

# CORS configuration
if settings.BACKEND_CORS_ORIGINS and not settings.is_hosted:      # hosted: strictly same-origin, no CORS at all
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.BACKEND_CORS_ORIGINS,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )


# Global exception handlers
@app.exception_handler(EvolutyzBaseException)
async def evolutyz_exception_handler(request: Request, exc: EvolutyzBaseException):
    logger.error(f"Application error: {exc.message} - Details: {exc.details}")
    headers = {}
    retry = (exc.details or {}).get("retry_after_seconds") if isinstance(exc.details, dict) else None
    if exc.status_code == status.HTTP_429_TOO_MANY_REQUESTS and isinstance(retry, (int, float)):
        headers["Retry-After"] = str(int(retry))
    return JSONResponse(
        status_code=exc.status_code,
        content=exc.to_dict(),
        headers=headers or None,
    )


@app.exception_handler(Exception)
async def generic_exception_handler(request: Request, exc: Exception):
    logger.exception(f"Unhandled server error: {exc}")
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={"error": "An unexpected internal server error occurred."},
    )


# Root level health endpoint
@app.get("/health", tags=["Health"])
async def root_health():
    """Liveness check for root container / load balancer.

    Local: the full report (database, pgvector, Redis). Hosted: a LIGHT probe that never opens a database connection, so the
    platform's frequent health checks cannot keep a scale-to-zero database awake (Neon Free: 100 CU-hours per month)."""
    if settings.is_hosted:
        return {"status": "ok", "project": settings.PROJECT_NAME, "version": settings.VERSION}
    return await get_health_v1()


# Mount versioned API router
app.include_router(api_router, prefix=settings.API_V1_STR)


@app.get("/", tags=["Root"])
async def root():
    return {
        "name": settings.PROJECT_NAME,
        "version": settings.VERSION,
        "documentation": f"{settings.API_V1_STR}/docs",
        "health": "/health",
    }

