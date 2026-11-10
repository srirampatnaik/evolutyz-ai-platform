import pytest
from httpx import AsyncClient
from app.core.config import settings


@pytest.mark.asyncio
async def test_root_endpoint(async_client: AsyncClient):
    response = await async_client.get("/")
    assert response.status_code == 200
    data = response.json()
    assert data["name"] == settings.PROJECT_NAME
    assert data["version"] == settings.VERSION
    assert "documentation" in data
    assert data["health"] == "/health"


@pytest.mark.asyncio
async def test_root_health_endpoint(async_client: AsyncClient):
    response = await async_client.get("/health")
    assert response.status_code == 200
    data = response.json()
    assert "status" in data
    assert data["project"] == settings.PROJECT_NAME
    assert data["version"] == settings.VERSION
    assert "database" in data
    assert "redis" in data
    assert data["database"]["status"] == "connected"
    assert data["database"]["pgvector_available"] is True
    assert data["redis"]["status"] == "connected"
    assert data["status"] == "ok"


@pytest.mark.asyncio
async def test_api_v1_health_endpoint(async_client: AsyncClient):
    response = await async_client.get("/api/v1/health")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ok"
    assert data["project"] == settings.PROJECT_NAME
    assert data["version"] == settings.VERSION
    assert data["database"]["status"] == "connected"
    assert data["database"]["pgvector_available"] is True
    assert data["redis"]["status"] == "connected"


@pytest.mark.asyncio
async def test_openapi_schema(async_client: AsyncClient):
    response = await async_client.get("/api/v1/openapi.json")
    assert response.status_code == 200
    schema = response.json()
    assert schema["info"]["title"] == settings.PROJECT_NAME
    assert "/health" in schema["paths"]
    assert "/api/v1/health" in schema["paths"]
