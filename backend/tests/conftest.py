import os
import pytest
import pytest_asyncio
from httpx import AsyncClient, ASGITransport
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

os.environ["ENVIRONMENT"] = "testing"
from app.core.config import settings
settings.ENVIRONMENT = "testing"
# Dev header auth is opt-in (default off). Tests that exercise the brand API opt in explicitly here.
settings.DEV_AUTH_ENABLED = True

# --- Isolated test database -------------------------------------------------------------------
# Tests never touch the development database: point settings at "<db>_test" BEFORE the app (and
# its engines) is imported. The database is created on demand and migrated with Alembic.
_base_url = make_url(settings.sync_database_uri)
TEST_DB_NAME = f"{_base_url.database}_test"
_test_url = _base_url.set(database=TEST_DB_NAME)
settings.DATABASE_URL = _test_url.render_as_string(hide_password=False)
settings.ASYNC_DATABASE_URL = None

from app.main import app  # noqa: E402


def _ensure_test_database() -> None:
    admin = create_engine(_base_url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        exists = conn.execute(text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": TEST_DB_NAME}).scalar()
        if not exists:
            conn.execute(text(f'CREATE DATABASE "{TEST_DB_NAME}"'))
    admin.dispose()


@pytest.fixture(scope="session", autouse=True)
def migrated_test_database():
    from alembic import command
    from alembic.config import Config

    _ensure_test_database()
    cfg = Config(os.path.join(os.path.dirname(os.path.dirname(__file__)), "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(os.path.dirname(os.path.dirname(__file__)), "alembic"))
    command.upgrade(cfg, "head")
    yield


@pytest_asyncio.fixture
async def async_client():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client


@pytest_asyncio.fixture(autouse=True)
async def clean_brand_tables(migrated_test_database):
    """Start every test with empty brand tables (TRUNCATE bypasses the row-level immutability trigger)."""
    from app.database.session import async_engine

    async def _truncate():
        async with async_engine.begin() as conn:
            await conn.execute(text("TRUNCATE brand_constitution_events, brand_constitutions CASCADE"))

    await _truncate()
    yield
    await _truncate()


@pytest_asyncio.fixture
async def db_session():
    from app.database.session import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        yield session
