import ssl
import uuid
from typing import Any, AsyncGenerator, Dict, Tuple

from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool, AsyncAdaptedQueuePool
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.config import settings
from app.core.logging import logger

# libpq connection-string options that asyncpg does not understand (it takes `ssl=` and connect kwargs instead).
_LIBPQ_ONLY = ("sslmode", "channel_binding", "sslnegotiation", "options", "target_session_attrs", "sslrootcert", "sslcert", "sslkey")
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "postgres"}


def _ssl_context(sslmode: str | None, host: str | None) -> ssl.SSLContext | None:
    """Hosted mode ALWAYS verifies the server certificate and host name (the URL cannot downgrade it). Elsewhere the libpq
    ``sslmode`` is honoured: require = encrypt without verification, verify-ca / verify-full = verify."""
    if settings.is_hosted:
        return ssl.create_default_context()
    mode = (sslmode or "").lower()
    if mode in ("", "disable", "allow", "prefer") and host in _LOCAL_HOSTS:
        return None
    if mode == "verify-full":
        return ssl.create_default_context()
    if mode == "verify-ca":
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        return ctx
    if mode == "require":
        ctx = ssl.create_default_context()
        ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
        return ctx
    return None


def build_async_engine_args(url_str: str) -> Tuple[str, Dict[str, Any]]:
    """Translate a libpq-style URL (as Neon prints it) into an SQLAlchemy asyncpg URL plus connect_args.

    * sslmode / channel_binding / ... are removed from the query and turned into an ``ssl`` context;
    * through a PgBouncer pooler (host contains ``-pooler``) prepared statements are switched off by default, because
      transaction pooling can hand a different server connection to the next statement. ``DB_PREPARED_STATEMENTS`` =
      on | off | auto overrides this (see docs/deployment/RENDER_NEON.md for the measured results)."""
    url = make_url(url_str)
    query = dict(url.query)
    sslmode = query.get("sslmode")
    for k in _LIBPQ_ONLY:
        query.pop(k, None)
    url = url.set(query=query)
    connect_args: Dict[str, Any] = {}
    ctx = _ssl_context(sslmode if isinstance(sslmode, str) else None, url.host)
    if ctx is not None:
        connect_args["ssl"] = ctx
    mode = settings.DB_PREPARED_STATEMENTS.lower()
    via_pooler = bool(url.host and "-pooler" in url.host)
    if mode == "off" or (mode == "auto" and via_pooler):
        connect_args.update(statement_cache_size=0, prepared_statement_cache_size=0,
                            prepared_statement_name_func=lambda: f"__asyncpg_{uuid.uuid4().hex}__")
    return url.render_as_string(hide_password=False), connect_args


_pool_size = settings.DB_POOL_SIZE if settings.DB_POOL_SIZE is not None else (3 if settings.is_hosted else 10)
_max_overflow = settings.DB_MAX_OVERFLOW if settings.DB_MAX_OVERFLOW is not None else (2 if settings.is_hosted else 20)
_async_url, _async_connect_args = build_async_engine_args(settings.async_database_uri)

# Use NullPool in testing or serverless environments to avoid event loop attachment conflicts
if settings.ENVIRONMENT == "testing":
    async_engine = create_async_engine(
        _async_url,
        poolclass=NullPool,
        echo=settings.DEBUG,
        connect_args=_async_connect_args,
    )
else:
    async_engine = create_async_engine(
        _async_url,
        pool_pre_ping=True,
        pool_size=_pool_size,
        max_overflow=_max_overflow,
        pool_recycle=settings.DB_POOL_RECYCLE_SECONDS,
        pool_timeout=settings.DB_POOL_TIMEOUT_SECONDS,
        echo=settings.DEBUG,
        connect_args=_async_connect_args,
    )

AsyncSessionLocal = async_sessionmaker(
    bind=async_engine,
    class_=AsyncSession,
    autocommit=False,
    autoflush=False,
    expire_on_commit=False,
)

# Sync Engine and Session for Alembic, Celery, and utility scripts
sync_engine = create_engine(          # lazy: no connection is opened until a script / task uses it
    settings.sync_database_uri,
    pool_pre_ping=True,
    pool_size=1 if settings.is_hosted else 5,
    max_overflow=1 if settings.is_hosted else 10,
    pool_recycle=settings.DB_POOL_RECYCLE_SECONDS,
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
