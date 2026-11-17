"""Database invariants and Alembic upgrade/downgrade behaviour (runs against the isolated test DB)."""
import os
import uuid

import pytest
from alembic import command
from alembic.config import Config
from httpx import AsyncClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.core.config import settings

BASE = "/api/v1/brand"
EDITOR = {"X-Dev-User-Id": "alice", "X-Dev-Roles": "brand_editor"}
REVIEWER = {"X-Dev-User-Id": "rita", "X-Dev-Roles": "brand_reviewer"}
SOURCES = [{"ref_id": "src-1", "title": "Placeholder source document"}]


async def make_approved(client, name="Test Brand", base=None):
    payload = {"scope": "corporate", "rules": {"company_identity": {"brand_name": name}}, "source_references": SOURCES}
    if base:
        payload["base_constitution_id"] = base
    c = (await client.post(f"{BASE}/constitutions", json=payload, headers=EDITOR)).json()
    await client.post(f"{BASE}/constitutions/{c['id']}/submit", headers=EDITOR)
    return (await client.post(f"{BASE}/constitutions/{c['id']}/approve", headers=REVIEWER)).json()


# ------------------------------------------------------------------ approved <=> active
async def test_approved_always_active_through_lifecycle(async_client: AsyncClient, db_session):
    v1 = await make_approved(async_client)
    v2 = await make_approved(async_client, "v2", base=v1["id"])
    rows = (await db_session.execute(text("SELECT version_number, status, is_active FROM brand_constitutions ORDER BY 1"))).all()
    assert [tuple(r) for r in rows] == [(1, "ARCHIVED", False), (2, "APPROVED", True)]
    assert v2["is_active"] is True


async def test_db_rejects_inactive_approved_and_active_non_approved(async_client: AsyncClient, db_session):
    v1 = await make_approved(async_client)
    with pytest.raises(DBAPIError) as exc:  # APPROVED but not active
        await db_session.execute(text("UPDATE brand_constitutions SET is_active = false WHERE id = :i"), {"i": v1["id"]})
    assert "ck_brand_constitutions_active_iff_approved" in str(exc.value)
    await db_session.rollback()

    draft = (await async_client.post(f"{BASE}/constitutions", json={"scope": "product:p1"}, headers=EDITOR)).json()
    with pytest.raises(DBAPIError):  # active but not approved
        await db_session.execute(text("UPDATE brand_constitutions SET is_active = true WHERE id = :i"), {"i": draft["id"]})
    await db_session.rollback()


# ------------------------------------------------------------------ migrations
def _alembic_cfg() -> Config:
    root = os.path.dirname(os.path.dirname(__file__))
    cfg = Config(os.path.join(root, "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(root, "alembic"))
    return cfg


def _insert_pre_0003_data(conn):
    """Two constitutions (APPROVED+active, ARCHIVED) and three events with out-of-order ids."""
    base = {"rules": "{}", "src": "[]"}
    for cid, ver, status, active in (("00000000-0000-0000-0000-0000000000a1", 1, "ARCHIVED", False),
                                     ("00000000-0000-0000-0000-0000000000a2", 2, "APPROVED", True)):
        conn.execute(
            text(
                "INSERT INTO brand_constitutions (id, scope_key, scope_type, version_number, status, is_active,"
                " rules, source_references, author_id, approved_at, effective_at)"
                " VALUES (:id, 'corporate', 'corporate', :v, :s, :a, CAST(:r AS jsonb), CAST(:src AS jsonb), 'u', now(), now())"
            ),
            {"id": cid, "v": ver, "s": status, "a": active, "r": base["rules"], "src": base["src"]},
        )
    # ids sort opposite to created_at, so ordering must come from created_at (then id)
    for eid, action, ts in (
        ("00000000-0000-0000-0000-0000000000c3", "CREATED", "2026-01-01 10:00:00+00"),
        ("00000000-0000-0000-0000-0000000000c2", "SUBMITTED", "2026-01-01 11:00:00+00"),
        ("00000000-0000-0000-0000-0000000000c1", "APPROVED", "2026-01-01 12:00:00+00"),
    ):
        conn.execute(
            text(
                "INSERT INTO brand_constitution_events (id, constitution_id, action, actor_id, created_at)"
                " VALUES (:id, '00000000-0000-0000-0000-0000000000a2', :a, 'u', :t)"
            ),
            {"id": eid, "a": action, "t": ts},
        )


def test_migration_roundtrip_preserves_existing_records():
    cfg = _alembic_cfg()
    engine = create_engine(settings.sync_database_uri)
    try:
        command.downgrade(cfg, "0002_brand_constitution")
        with engine.begin() as conn:
            cols = {r[0] for r in conn.execute(text(
                "SELECT column_name FROM information_schema.columns WHERE table_name='brand_constitution_events'"))}
            assert "seq" not in cols
            conn.execute(text("TRUNCATE brand_constitution_events, brand_constitutions CASCADE"))
            _insert_pre_0003_data(conn)

        command.upgrade(cfg, "head")

        with engine.begin() as conn:
            events = conn.execute(text("SELECT action, seq FROM brand_constitution_events ORDER BY seq")).all()
            assert [e[0] for e in events] == ["CREATED", "SUBMITTED", "APPROVED"]   # history order preserved
            assert [e[1] for e in events] == [1, 2, 3]
            consts = conn.execute(text("SELECT version_number, status, is_active FROM brand_constitutions ORDER BY 1")).all()
            assert [tuple(c) for c in consts] == [(1, "ARCHIVED", False), (2, "APPROVED", True)]  # still valid
            # new events continue after the backfilled ones
            conn.execute(text(
                "INSERT INTO brand_constitution_events (id, constitution_id, action, actor_id)"
                " VALUES (:i, '00000000-0000-0000-0000-0000000000a2', 'EDIT', 'u')"), {"i": str(uuid.uuid4())})
            assert conn.execute(text("SELECT max(seq) FROM brand_constitution_events")).scalar() == 4
            names = {r[0] for r in conn.execute(text(
                "SELECT conname FROM pg_constraint WHERE conrelid='brand_constitutions'::regclass AND contype='c'"))}
            assert "ck_brand_constitutions_active_iff_approved" in names
            assert "ck_brand_constitutions_active_is_approved" not in names
    finally:
        command.upgrade(cfg, "head")
        with engine.begin() as conn:
            conn.execute(text("TRUNCATE brand_constitution_events, brand_constitutions CASCADE"))
        engine.dispose()


def test_invariant_migration_fails_loudly_on_inconsistent_data():
    """An APPROVED+inactive row cannot be produced by the lifecycle; 0004 must refuse, not rewrite."""
    cfg = _alembic_cfg()
    engine = create_engine(settings.sync_database_uri)
    try:
        command.downgrade(cfg, "0003_event_sequence")
        with engine.begin() as conn:
            conn.execute(text("TRUNCATE brand_constitution_events, brand_constitutions CASCADE"))
            conn.execute(text(
                "INSERT INTO brand_constitutions (id, scope_key, scope_type, version_number, status, is_active,"
                " rules, source_references, author_id) VALUES (:i, 'corporate', 'corporate', 1, 'APPROVED', false,"
                " '{}'::jsonb, '[]'::jsonb, 'u')"), {"i": str(uuid.uuid4())})
        with pytest.raises(IntegrityError):
            command.upgrade(cfg, "head")
    finally:
        with engine.begin() as conn:
            conn.execute(text("TRUNCATE brand_constitution_events, brand_constitutions CASCADE"))
        command.upgrade(cfg, "head")
        engine.dispose()


def test_full_downgrade_to_base_and_back():
    cfg = _alembic_cfg()
    try:
        command.downgrade(cfg, "0001_initial_pgvector")
        engine = create_engine(settings.sync_database_uri)
        with engine.begin() as conn:
            tables = {r[0] for r in conn.execute(text("SELECT tablename FROM pg_tables WHERE schemaname='public'"))}
            assert "brand_constitutions" not in tables and "brand_constitution_events" not in tables
        engine.dispose()
    finally:
        command.upgrade(cfg, "head")
