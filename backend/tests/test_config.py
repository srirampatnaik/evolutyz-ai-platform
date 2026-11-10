import pytest
from app.core.config import Settings


def test_settings_defaults():
    test_settings = Settings(
        _env_file=None,
        DATABASE_URL=None,
        ASYNC_DATABASE_URL=None,
        POSTGRES_USER="testuser",
        POSTGRES_PASSWORD="testpass",
        POSTGRES_SERVER="db.example.com",
        POSTGRES_PORT=5432,
        POSTGRES_DB="testdb",
        REDIS_URL="redis://redis.example.com:6379/1",
    )
    assert test_settings.PROJECT_NAME == "Evolutyz AI Marketing Platform"
    assert "postgresql+psycopg2://testuser:testpass@db.example.com:5432/testdb" == test_settings.sync_database_uri
    assert "postgresql+asyncpg://testuser:testpass@db.example.com:5432/testdb" == test_settings.async_database_uri
    assert test_settings.celery_broker == "redis://redis.example.com:6379/1"
    assert test_settings.celery_backend == "redis://redis.example.com:6379/1"


def test_cors_origins_parsing():
    test_settings = Settings(
        BACKEND_CORS_ORIGINS=["http://localhost:3000", "http://example.com"]
    )
    assert len(test_settings.BACKEND_CORS_ORIGINS) == 2
    assert "http://localhost:3000" in test_settings.BACKEND_CORS_ORIGINS
