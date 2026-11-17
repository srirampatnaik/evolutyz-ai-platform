"""Development-header authentication must fail closed.

Honoured only when DEV_AUTH_ENABLED is explicitly true AND ENVIRONMENT is development/testing.
"""
import pytest
from httpx import AsyncClient

from app.core.config import Settings, settings

URL = "/api/v1/brand/constitutions"
HEADERS = {"X-Dev-User-Id": "alice", "X-Dev-Roles": "brand_editor"}


def _fresh_settings(monkeypatch, **overrides) -> Settings:
    """Settings built without .env and without ambient ENVIRONMENT/DEV_AUTH_ENABLED variables."""
    monkeypatch.delenv("ENVIRONMENT", raising=False)
    monkeypatch.delenv("DEV_AUTH_ENABLED", raising=False)
    return Settings(_env_file=None, **overrides)


# ------------------------------------------------------------------ configuration defaults
def test_default_environment_is_production(monkeypatch):
    assert _fresh_settings(monkeypatch).ENVIRONMENT == "production"


def test_dev_auth_disabled_by_default(monkeypatch):
    s = _fresh_settings(monkeypatch)
    assert s.DEV_AUTH_ENABLED is False
    assert s.dev_auth_allowed is False


@pytest.mark.parametrize(
    "environment,enabled,allowed",
    [
        ("development", True, True),    # explicit opt-in works
        ("testing", True, True),        # testing works when opted in
        ("development", False, False),  # no opt-in -> off
        ("testing", False, False),
        ("production", True, False),    # production never allows it
        ("production", False, False),
        ("staging", True, False),
        ("Development", True, False),   # exact match only (fail closed)
        ("", True, False),
    ],
)
def test_dev_auth_allowed_matrix(monkeypatch, environment, enabled, allowed):
    s = _fresh_settings(monkeypatch, ENVIRONMENT=environment, DEV_AUTH_ENABLED=enabled)
    assert s.dev_auth_allowed is allowed


def test_env_vars_drive_settings(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("DEV_AUTH_ENABLED", "true")
    assert Settings(_env_file=None).dev_auth_allowed is True


# ------------------------------------------------------------------ request behaviour
@pytest.mark.parametrize(
    "environment,enabled,status",
    [
        ("production", False, 401),   # the default configuration
        ("production", True, 401),    # production always rejects dev headers
        ("staging", True, 401),
        ("testing", False, 401),      # testing without opt-in
        ("development", False, 401),  # development without opt-in
        ("development", True, 200),   # explicit dev opt-in
        ("testing", True, 200),       # testing opt-in
    ],
)
async def test_header_auth_by_configuration(async_client: AsyncClient, monkeypatch, environment, enabled, status):
    monkeypatch.setattr(settings, "ENVIRONMENT", environment)
    monkeypatch.setattr(settings, "DEV_AUTH_ENABLED", enabled)
    r = await async_client.get(URL, headers=HEADERS)
    assert r.status_code == status, r.text
    if status == 401:
        assert r.json()["code"] == "AUTHENTICATION_REQUIRED"


async def test_production_rejects_even_reviewer_headers_on_approve(async_client: AsyncClient, monkeypatch):
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    monkeypatch.setattr(settings, "DEV_AUTH_ENABLED", True)
    r = await async_client.post(
        f"{URL}/00000000-0000-0000-0000-000000000000/approve",
        headers={"X-Dev-User-Id": "rita", "X-Dev-Roles": "brand_reviewer"},
    )
    assert r.status_code == 401


@pytest.mark.parametrize(
    "headers,status",
    [
        ({}, 401),                                                         # nothing
        ({"X-Dev-Roles": "brand_editor"}, 401),                            # roles but no user
        ({"X-Dev-User-Id": "", "X-Dev-Roles": "brand_editor"}, 401),       # empty user
        ({"X-Dev-User-Id": "   ", "X-Dev-Roles": "brand_editor"}, 401),    # blank user
        ({"X-Dev-User-Id": "alice"}, 403),                                 # user but no roles
        ({"X-Dev-User-Id": "alice", "X-Dev-Roles": "admin,superuser"}, 403),  # unknown roles grant nothing
        ({"X-Dev-User-Id": "alice", "X-Dev-Roles": ""}, 403),
    ],
)
async def test_missing_or_invalid_headers_rejected(async_client: AsyncClient, headers, status):
    r = await async_client.get(URL, headers=headers)
    assert r.status_code == status, r.text


async def test_unknown_roles_are_ignored_but_valid_ones_kept(async_client: AsyncClient):
    r = await async_client.get(URL, headers={"X-Dev-User-Id": "alice", "X-Dev-Roles": "admin, brand_editor"})
    assert r.status_code == 200
