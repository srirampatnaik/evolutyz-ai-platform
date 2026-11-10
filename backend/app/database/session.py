from typing import AsyncGenerator, Dict, Any
from sqlalchemy import text
from sqlalchemy.pool import NullPool, AsyncAdaptedQueuePool
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.config import settings
from app.core.logging import logger

# Use NullPool in testing or serverless environments to avoid event loop attachment conflicts
if settings.ENVIRONMENT == "testing":
    async_engine = create_async_engine(
        settings.async_database_uri,
        poolclass=NullPool,
        echo=settings.DEBUG,
    )
else:
    async_engine = create_async_engine(
        settings.async_database_uri,
        pool_pre_ping=True,
        pool_size=10,
        max_overflow=20,
        echo=settings.DEBUG,
    )

AsyncSessionLocal = async_sessionmaker(
    bind=async_engine,
    class_=AsyncSession,
    autocommit=False,
    autoflush=False,
    expire_on_commit=False,
)

# Sync Engine and Session for Alembic, Celery, and utility scripts
sync_engine = create_engine(
    settings.sync_database_uri,
    pool_pre_ping=True,
    pool_size=5,
    max_overflow=10,
    echo=settings.DEBUG,
)

SyncSessionLocal = sessionmaker(
    bind=sync_engine,
    autocommit=False,
    autoflush=False,
)


async def get_async_db() -> AsyncGenerator[AsyncSession, None]:
    """Dependency that yields an async database session per request."""
    async with AsyncSessionLocal() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()


async def check_database_health() -> Dict[str, Any]:
    """Verifies database connectivity and pgvector extension status."""
    try:
        async with async_engine.connect() as conn:
            # Check basic connection
            res = await conn.execute(text("SELECT 1"))
            scalar = res.scalar()

            # Check pgvector extension
            ext_res = await conn.execute(
                text("SELECT extname, extversion FROM pg_extension WHERE extname = 'vector'")
            )
            row = ext_res.mappings().first()

            if row:
                pgvector_installed = True
                pgvector_version = row["extversion"]
            else:
                pgvector_installed = False
                pgvector_version = None

            return {
                "status": "connected" if scalar == 1 else "unhealthy",
                "pgvector_available": pgvector_installed,
                "pgvector_version": pgvector_version,
            }
    except Exception as exc:
        logger.warning(f"Database health check failed: {exc}")
        return {
            "status": "disconnected",
            "error": str(exc),
            "pgvector_available": False,
            "pgvector_version": None,
        }
