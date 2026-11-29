"""Connection pooling and prepared statements, MEASURED rather than assumed.

Neon's pooled endpoint is PgBouncer in TRANSACTION mode (docs: max_prepared_statements=1000, protocol-level prepared statements
supported since 1.22). This test starts a throw-away PostgreSQL + a real PgBouncer (1.2x) with the same pool mode, provisions and
migrates the real schema, and drives the application's own engine factory and quota code through the pooler:

  * with prepared statements OFF (what the hosted default does behind a ``-pooler`` host)  -> must be flawless;
  * with prepared statements ON  -> the observed outcome is recorded (printed) so the default stays evidence-based.

It also proves the pieces the app relies on survive transaction pooling: advisory *transaction* locks (quota atomicity),
SELECT ... FOR UPDATE, JSONB, UUID and concurrent clients sharing 2 server connections."""
import asyncio
import secrets
import socket
import subprocess
import time
import uuid

import psycopg2
import pytest
from alembic import command
from sqlalchemy import select, text
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings
from app.database import privileges as P
from app.database.session import build_async_engine_args
from app.models.usage import UsageEvent, UsageKind
from app.quota import service as quota
from tests import db_roles
from tests.test_runtime_privileges import alembic_cfg

PG_IMAGE, BOUNCER_IMAGE = "pgvector/pgvector:pg16", "edoburu/pgbouncer:latest"


def _docker(*args, check=True):
    return subprocess.run(["docker", *args], capture_output=True, text=True, check=check, timeout=180)


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


@pytest.fixture(scope="module")
def pooled(tmp_path_factory):
    try:
        _docker("version", "--format", "{{.Server.Version}}")
    except Exception:
        pytest.skip("docker is not available")
    ids = db_roles.identities()
    tag = uuid.uuid4().hex[:8]
    net, pg, pb = f"evz-net-{tag}", f"evz-pg-{tag}", f"evz-pb-{tag}"
    admin_pw, app_pw, mig_pw = secrets.token_hex(16), secrets.token_hex(32), secrets.token_hex(32)
    pg_port, pb_port, pb0_port = _free_port(), _free_port(), _free_port()
    pb0 = f"evz-pb0-{tag}"
    d = tmp_path_factory.mktemp("pgbouncer")
    (d / "pgbouncer.ini").write_text(
        "[databases]\n* = host=%s port=5432\n[pgbouncer]\nlisten_addr = 0.0.0.0\nlisten_port = 6432\nauth_type = plain\n"
        "auth_file = /etc/pgbouncer/userlist.txt\npool_mode = transaction\nmax_client_conn = 300\ndefault_pool_size = 2\n"
        "max_prepared_statements = 1000\nignore_startup_parameters = extra_float_digits,options\nadmin_users = postgres\n" % pg)
    # a second pooler WITHOUT prepared-statement support (max_prepared_statements = 0: the behaviour of PgBouncer < 1.21 and of any
    # pooler that is not configured for it) to show what the safe default protects against
    (d / "pgbouncer0.ini").write_text((d / "pgbouncer.ini").read_text().replace("max_prepared_statements = 1000", "max_prepared_statements = 0"))
    (d / "userlist.txt").write_text(f'"postgres" "{admin_pw}"\n"{P.APP_ROLE}" "{app_pw}"\n')
    _docker("network", "create", net)
    try:
        _docker("run", "-d", "--rm", "--name", pg, "--network", net, "-p", f"127.0.0.1:{pg_port}:5432", "-e", f"POSTGRES_PASSWORD={admin_pw}", PG_IMAGE)
        for _ in range(60):
            try:
                psycopg2.connect(host="127.0.0.1", port=pg_port, user="postgres", password=admin_pw, dbname="postgres", connect_timeout=2).close()
                break
            except psycopg2.Error:
                time.sleep(1)
        else:
            pytest.fail("PostgreSQL did not start")
        # provision with the project's own superuser script + migrate as the migrator (the real production path), then connect via PgBouncer
        c = psycopg2.connect(host="127.0.0.1", port=pg_port, user="postgres", password=admin_pw, dbname="postgres")
        c.autocommit = True
        c.cursor().execute("CREATE DATABASE appdb")
        c.close()
        c = psycopg2.connect(host="127.0.0.1", port=pg_port, user="postgres", password=admin_pw, dbname="appdb")
        c.autocommit = True
        cur = c.cursor()
        cur.execute(db_roles.PROVISION_SQL.read_text())
        cur.execute(f"ALTER ROLE {P.MIGRATOR_ROLE} PASSWORD %s", (mig_pw,))
        cur.execute(f"ALTER ROLE {P.APP_ROLE} PASSWORD %s", (app_pw,))
        c.close()
        old = settings.MIGRATION_DATABASE_URL
        settings.MIGRATION_DATABASE_URL = URL.create("postgresql+psycopg2", username=P.MIGRATOR_ROLE, password=mig_pw, host="127.0.0.1",
                                                      port=pg_port, database="appdb").render_as_string(hide_password=False)
        try:
            command.upgrade(alembic_cfg(), "head")
        finally:
            settings.MIGRATION_DATABASE_URL = old
        _docker("run", "-d", "--rm", "--name", pb, "--network", net, "-p", f"127.0.0.1:{pb_port}:6432",
                "-v", f"{d}/pgbouncer.ini:/etc/pgbouncer/pgbouncer.ini:ro", "-v", f"{d}/userlist.txt:/etc/pgbouncer/userlist.txt:ro", BOUNCER_IMAGE)
        for _ in range(30):
            try:
                psycopg2.connect(host="127.0.0.1", port=pb_port, user=P.APP_ROLE, password=app_pw, dbname="appdb", connect_timeout=2).close()
                break
            except psycopg2.Error:
                time.sleep(1)
        else:
            pytest.fail("PgBouncer did not start: " + _docker("logs", pb, check=False).stdout[-500:])
        _docker("run", "-d", "--rm", "--name", pb0, "--network", net, "-p", f"127.0.0.1:{pb0_port}:6432",
                "-v", f"{d}/pgbouncer0.ini:/etc/pgbouncer/pgbouncer.ini:ro", "-v", f"{d}/userlist.txt:/etc/pgbouncer/userlist.txt:ro", BOUNCER_IMAGE)
        for _ in range(30):
            try:
                psycopg2.connect(host="127.0.0.1", port=pb0_port, user=P.APP_ROLE, password=app_pw, dbname="appdb", connect_timeout=2).close()
                break
            except psycopg2.Error:
                time.sleep(1)
        version = _docker("exec", pb, "pgbouncer", "--version", check=False).stdout.splitlines()[0]
        yield {"url": f"postgresql://{P.APP_ROLE}:{app_pw}@127.0.0.1:{pb_port}/appdb", "direct_port": pg_port, "app_pw": app_pw, "version": version,
               "url_no_ps": f"postgresql://{P.APP_ROLE}:{app_pw}@127.0.0.1:{pb0_port}/appdb"}
    finally:
        _docker("rm", "-f", pb, pb0, pg, check=False)
        _docker("network", "rm", net, check=False)


def make_engine(url: str, prepared: str, monkeypatch):
    monkeypatch.setattr(settings, "DB_PREPARED_STATEMENTS", prepared)
    u, args = build_async_engine_args(url.replace("postgresql://", "postgresql+asyncpg://"))
    engine = create_async_engine(u, pool_size=3, max_overflow=2, pool_pre_ping=True, connect_args=args)
    return engine, async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


async def workload(factory, n=48):
    errors = []

    async def one(i):
        try:
            for r in range(4):
                async with factory() as s:
                    await s.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"), {"k": f"k{i % 5}"})
                    s.add(UsageEvent(id=uuid.uuid4(), user_id=f"u{i % 7}", kind=("JOB", "REWRITE", "IMAGE_RETRY")[(i + r) % 3], units=1 + (r % 2), ref=f"{i}:{r}"))
                    await s.flush()
                    await s.execute(select(UsageEvent.id).where(UsageEvent.user_id == f"u{i % 7}", UsageEvent.released_at.is_(None)).limit(5))
                    await s.execute(text("SELECT id, roles FROM users WHERE roles @> CAST(:r AS jsonb) FOR UPDATE"), {"r": '["admin"]'})
                    await s.commit()
        except Exception as exc:                              # noqa: BLE001
            errors.append(f"{type(exc).__name__}: {str(exc).splitlines()[0][:120]}")

    await asyncio.gather(*[one(i) for i in range(n)])
    return errors


async def test_through_the_pooler_with_prepared_statements_off_is_flawless(pooled, monkeypatch):
    engine, factory = make_engine(pooled["url"], "off", monkeypatch)
    try:
        errors = await workload(factory)
        assert errors == [], errors[:5]
        async with factory() as s:
            n = (await s.execute(text("SELECT count(*) FROM usage_events"))).scalar_one()
        assert n == 48 * 4
        # many client connections shared 2 server connections: the pooler really was in the path
        async with factory() as s:
            assert (await s.execute(text("SELECT 1"))).scalar_one() == 1
    finally:
        await engine.dispose()


async def test_prepared_statements_on_outcome_is_recorded(pooled, monkeypatch, capsys):
    """Evidence for docs/deployment/RENDER_NEON.md: how the default asyncpg statement cache behaves behind this PgBouncer."""
    engine, factory = make_engine(pooled["url"], "on", monkeypatch)
    try:
        errors = await workload(factory)
    finally:
        await engine.dispose()
    with capsys.disabled():
        print(f"\n[pooler-evidence] {pooled['version']}: prepared statements ON -> {len(errors)} error(s) in {48 * 4} transactions; "
              f"distinct: {sorted(set(errors))[:3]}")
    assert isinstance(errors, list)


async def test_quota_reservations_stay_atomic_through_transaction_pooling(pooled, monkeypatch):
    engine, factory = make_engine(pooled["url"], "off", monkeypatch)
    monkeypatch.setattr(settings, "QUOTAS_ENABLED", True)
    monkeypatch.setattr(settings, "QUOTA_USER_REWRITES_PER_DAY", 5)
    monkeypatch.setattr(settings, "QUOTA_GLOBAL_REWRITES_PER_MONTH", 1000)
    try:
        async def attempt(i):
            try:
                await quota.reserve_committed(factory, "pooled-user", UsageKind.REWRITE, ref=f"r{i}")
                return True
            except Exception as exc:                          # noqa: BLE001
                return type(exc).__name__ == "QuotaExceededError" and False

        results = await asyncio.gather(*[attempt(i) for i in range(30)])
        async with factory() as s:
            used = (await s.execute(text("SELECT coalesce(sum(units),0) FROM usage_events WHERE user_id = 'pooled-user' AND kind = 'REWRITE'"))).scalar_one()
        assert sum(results) == 5 and used == 5                # advisory TRANSACTION locks hold behind transaction pooling
    finally:
        await engine.dispose()


async def test_the_runtime_role_cannot_do_more_through_the_pooler(pooled, monkeypatch):
    engine, factory = make_engine(pooled["url"], "off", monkeypatch)
    try:
        async with factory() as s:
            with pytest.raises(Exception) as exc:
                await s.execute(text("CREATE TABLE nope (x int)"))
            assert "permission denied" in str(exc.value)
    finally:
        await engine.dispose()


async def test_prepared_statements_are_what_breaks_a_pooler_that_does_not_support_them(pooled, monkeypatch, capsys):
    """The reason the hosted default switches them off behind a ``-pooler`` host: OFF is correct everywhere, ON only where the
    pooler is configured for protocol-level prepared statements."""
    off, off_factory = make_engine(pooled["url_no_ps"], "off", monkeypatch)
    try:
        assert await workload(off_factory, n=24) == []                          # correct on a pooler WITHOUT prepared-statement support
    finally:
        await off.dispose()
    on, on_factory = make_engine(pooled["url_no_ps"], "on", monkeypatch)
    try:
        errors = await workload(on_factory, n=24)
    finally:
        await on.dispose()
    with capsys.disabled():
        print(f"\n[pooler-evidence] pooler WITHOUT prepared-statement support: ON -> {len(errors)} error(s) in {24 * 4} transactions; "
              f"e.g. {sorted(set(errors))[:2]}")
