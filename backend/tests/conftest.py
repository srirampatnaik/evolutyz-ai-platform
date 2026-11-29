import os
import pytest
import pytest_asyncio
from httpx import AsyncClient, ASGITransport
from sqlalchemy import text

os.environ["ENVIRONMENT"] = "testing"
from app.core.config import settings
settings.ENVIRONMENT = "testing"
# Dev header auth is opt-in (default off). Tests that exercise the brand API opt in explicitly here.
settings.DEV_AUTH_ENABLED = True

# --- Isolated test database + role separation --------------------------------------------------
# Tests never touch the development database: point settings at "<db>_test" BEFORE the app (and its engines) is
# imported. The suite runs with the application connected as the restricted runtime role (evolutyz_app). The test
# database is created and provisioned as the admin (superuser), migrated as evolutyz_migrator -> evolutyz_owner, and
# privileged cleanup uses the owner identity; none of that is available to the application under test.
# Credentials come from the external credentials file (tests/db_roles.py); host and database name from DATABASE_URL.
from tests import db_roles  # noqa: E402

_ids = db_roles.configure(settings.sync_database_uri)
TEST_DB_NAME = _ids.test_db
settings.DATABASE_URL = _ids.app_url().render_as_string(hide_password=False)
settings.ASYNC_DATABASE_URL = None
settings.MIGRATION_DATABASE_URL = _ids.migrator_url().render_as_string(hide_password=False)
settings.MIGRATION_ROLE = db_roles.OWNER_ROLE

from app.main import app  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def migrated_test_database():
    from alembic import command
    from alembic.config import Config

    db_roles.ensure_database(TEST_DB_NAME)
    db_roles.provision_database(TEST_DB_NAME)            # roles, extension, ownership, default privileges (same SQL as prod)
    cfg = Config(os.path.join(os.path.dirname(os.path.dirname(__file__)), "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(os.path.dirname(os.path.dirname(__file__)), "alembic"))
    command.upgrade(cfg, "head")                         # as evolutyz_migrator -> SET ROLE evolutyz_owner
    _assert_app_is_restricted()
    yield


def _assert_app_is_restricted() -> None:
    """Fail the whole run unless the application engine really is the restricted runtime role."""
    from sqlalchemy import create_engine as _create
    engine = _create(settings.sync_database_uri)
    try:
        with engine.connect() as conn:
            user, is_super = conn.execute(text(
                "SELECT current_user, (SELECT rolsuper FROM pg_roles WHERE rolname = current_user)")).one()
    finally:
        engine.dispose()
    if user != db_roles.APP_ROLE or is_super:
        raise pytest.UsageError("the application under test must connect as the non-superuser evolutyz_app")


@pytest_asyncio.fixture
async def async_client():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client


TRUNCATE_ALL = (
    "TRUNCATE feedback_notes, evaluation_authorizations, usage_events, auth_rate_events, auth_events, user_sessions, auth_tokens, users, "
    "blog_generation_jobs, blog_drafts, brand_constitution_events, brand_constitutions, knowledge_source_events, claim_conflicts, web_page_revisions, "
    "web_pages, crawl_jobs, ingestion_jobs, document_claims, document_chunks, documents, knowledge_entities, "
    "knowledge_sources CASCADE")


@pytest_asyncio.fixture(autouse=True)
async def clean_brand_tables(migrated_test_database):
    """Start every test with empty brand + knowledge tables. TRUNCATE (which bypasses the row-level immutability
    triggers) is a privileged operation the runtime role must not have, so it runs as the owner identity."""
    engine = db_roles.shared_owner_engine()

    def _truncate():
        with engine.begin() as conn:
            conn.execute(text(TRUNCATE_ALL))

    _truncate()
    yield
    _truncate()


@pytest_asyncio.fixture
async def db_session():
    from app.database.session import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        yield session


@pytest.fixture(autouse=True)
def knowledge_storage_dir(tmp_path, monkeypatch):
    """Originals go to a per-test temp dir, never to the real local storage directory."""
    monkeypatch.setattr(settings, "KNOWLEDGE_STORAGE_DIR", str(tmp_path / "knowledge-storage"))
    return tmp_path / "knowledge-storage"


@pytest.fixture(autouse=True)
def queued_jobs(monkeypatch):
    """Never touch the real broker/worker from tests: capture enqueued job ids instead."""
    import app.brain.knowledge.service as knowledge_service

    captured = []

    def fake_enqueue(job_id):
        captured.append(job_id)
        return f"test-task-{len(captured)}"

    monkeypatch.setattr(knowledge_service, "enqueue_ingestion_job", fake_enqueue)
    return captured


@pytest.fixture(autouse=True)
def crawl_queue(monkeypatch):
    """Capture crawl/reingest enqueues; tests never reach the real broker, worker or network."""
    import app.brain.knowledge.crawl_service as crawl_service

    captured = {"crawls": [], "reingests": []}

    def fake_crawl(job_id):
        captured["crawls"].append(job_id)
        return f"crawl-task-{len(captured['crawls'])}"

    def fake_reingest(page_id, force=False):
        captured["reingests"].append((page_id, force))
        return f"reingest-task-{len(captured['reingests'])}"

    monkeypatch.setattr(crawl_service, "enqueue_crawl_job", fake_crawl)
    monkeypatch.setattr(crawl_service, "enqueue_page_reingest", fake_reingest)
    return captured
