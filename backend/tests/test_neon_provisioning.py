"""Neon-style provisioning WITHOUT a PostgreSQL superuser.

Neon never hands out a superuser: the project owner (``neon_owner``) is a CREATEROLE member of ``neon_superuser``. This test
simulates that identity locally (a plain LOGIN CREATEROLE CREATEDB role owning an empty database; the harness pre-creates the
``vector`` extension because that one step needs a superuser on a stock server but is allowed for the owner on Neon) and proves
that db/neon/provision_roles.sql + the normal migrations produce EXACTLY the same, privilege-checked role model."""
import secrets
import socket
import subprocess
import time
import uuid

import psycopg2
import pytest
from alembic import command
from sqlalchemy.engine import URL

from app.core.config import settings
from app.database import privileges as P
from tests import db_roles
from tests.db_roles import identities
from tests.test_runtime_privileges import alembic_cfg, catalog_problems, denied, one

NEON_SQL = db_roles.PROVISION_SQL.parent / "neon" / "provision_roles.sql"
IMAGE = "pgvector/pgvector:pg16"
LOCAL_APP_PW = secrets.token_hex(32)


def _run(conn, sql, *params):
    cur = conn.cursor()
    cur.execute(sql, params or None)
    return cur


def _docker(*args, check=True):
    return subprocess.run(["docker", *args], capture_output=True, text=True, check=check, timeout=120)


@pytest.fixture
def cluster():
    """A THROWAWAY PostgreSQL cluster (its own container and port): like a fresh Neon project it has none of the evolutyz_* roles,
    so the provisioning script runs from a clean slate. The developer's real database is never touched."""
    try:
        _docker("version", "--format", "{{.Server.Version}}")
    except Exception:
        pytest.skip("docker is not available")
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    admin_pw = secrets.token_hex(16)
    name = f"evolutyz-neon-sim-{uuid.uuid4().hex[:8]}"
    _docker("run", "-d", "--rm", "--name", name, "-p", f"127.0.0.1:{port}:5432", "-e", f"POSTGRES_PASSWORD={admin_pw}", IMAGE)
    try:
        for _ in range(60):
            try:
                c = psycopg2.connect(host="127.0.0.1", port=port, user="postgres", password=admin_pw, dbname="postgres", connect_timeout=2)
                c.close()
                break
            except psycopg2.Error:
                time.sleep(1)
        else:
            pytest.fail("the throw-away PostgreSQL did not start")
        yield {"port": port, "admin_pw": admin_pw, "container": name}
    finally:
        _docker("rm", "-f", name, check=False)


@pytest.fixture
def neon_like_database(cluster):
    suffix = uuid.uuid4().hex[:8]
    db, owner, pw = f"neondb_{suffix}", f"neon_owner_sim_{suffix}", secrets.token_hex(24)
    admin = psycopg2.connect(host="127.0.0.1", port=cluster["port"], user="postgres", password=cluster["admin_pw"], dbname="postgres")
    admin.autocommit = True
    _run(admin, f'CREATE ROLE "{owner}" LOGIN CREATEROLE CREATEDB PASSWORD %s', pw)               # like neon_owner: NOT a superuser
    _run(admin, f'CREATE DATABASE "{db}" OWNER "{owner}"')
    _run(admin, f'GRANT pg_read_all_data TO "{owner}"')            # neon_superuser carries pg_read_all_data: that is what lets Neon's owner pg_dump everything
    admin.close()
    a2 = psycopg2.connect(host="127.0.0.1", port=cluster["port"], user="postgres", password=cluster["admin_pw"], dbname=db)
    a2.autocommit = True
    _run(a2, "CREATE EXTENSION IF NOT EXISTS vector")                      # stand-in for Neon's owner-allowed CREATE EXTENSION
    a2.close()

    def connect(user, password, database=db):
        conn = psycopg2.connect(host="127.0.0.1", port=cluster["port"], user=user, password=password, dbname=database)
        conn.autocommit = True
        return conn

    return db, owner, pw, connect


def url_for(cluster, role, password, db):
    return URL.create("postgresql+psycopg2", username=role, password=password, host="127.0.0.1", port=cluster["port"], database=db)


def provision(db, owner, pw, connect):
    conn = connect(owner, pw, db)
    try:
        assert not one(conn, "SELECT rolsuper FROM pg_roles WHERE rolname = current_user")       # really NOT a superuser
        _run(conn, NEON_SQL.read_text())
        _run(conn, f"ALTER ROLE {P.MIGRATOR_ROLE} PASSWORD %s", MIGRATOR_PW)
        _run(conn, f"ALTER ROLE {P.APP_ROLE} PASSWORD %s", LOCAL_APP_PW)
    finally:
        conn.close()


MIGRATOR_PW = secrets.token_hex(32)


def test_neon_provisioning_yields_the_same_least_privilege_model(cluster, neon_like_database, monkeypatch):
    db, owner, pw, connect = neon_like_database
    provision(db, owner, pw, connect)
    provision(db, owner, pw, connect)                                                              # idempotent: a second run changes nothing
    mig = url_for(cluster, P.MIGRATOR_ROLE, MIGRATOR_PW, db)
    monkeypatch.setattr(settings, "MIGRATION_DATABASE_URL", mig.render_as_string(hide_password=False))
    command.upgrade(alembic_cfg(), "head")                                                         # as evolutyz_migrator -> SET ROLE evolutyz_owner
    assert catalog_problems(mig) == []                                                             # exactly the manifest: no extra grants anywhere

    app = connect(P.APP_ROLE, LOCAL_APP_PW)
    try:
        assert one(app, "SELECT rolsuper OR rolcreaterole OR rolcreatedb OR rolbypassrls OR rolreplication FROM pg_roles WHERE rolname = current_user") is False
        denied(app, "CREATE TABLE sneaky (id int)")
        denied(app, "DROP TABLE users")
        denied(app, "CREATE ROLE intruder")
        denied(app, "DELETE FROM users")
        denied(app, "TRUNCATE usage_events")
        denied(app, "UPDATE auth_events SET action = 'x'")                                         # audit trail is append-only by grant
        assert one(app, "SELECT count(*) FROM users") == 0                                         # but normal runtime access works
        assert one(app, "SELECT count(*) FROM pg_extension WHERE extname = 'vector'") == 1
    finally:
        app.close()


def test_the_provisioning_identity_does_not_keep_the_owner_role(cluster, neon_like_database):
    db, owner, pw, connect = neon_like_database
    provision(db, owner, pw, connect)
    admin = connect("postgres", cluster["admin_pw"])
    try:
        # the creator keeps ADMIN OPTION (it may manage the roles) but can neither inherit their privileges nor SET ROLE to them
        for role in (P.OWNER_ROLE, P.APP_ROLE, P.MIGRATOR_ROLE):
            assert one(admin, "SELECT pg_has_role(%s, %s, 'USAGE')", owner, role) is False
            assert one(admin, "SELECT pg_has_role(%s, %s, 'SET')", owner, role) is False
    finally:
        admin.close()


def test_a_neon_superuser_member_among_the_evolutyz_roles_is_refused(cluster, neon_like_database):
    db, owner, pw, connect = neon_like_database
    admin = connect("postgres", cluster["admin_pw"], "postgres")
    try:
        _run(admin, "CREATE ROLE neon_superuser NOLOGIN") if not one(admin, "SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'neon_superuser')") else None
        _run(admin, f'GRANT neon_superuser TO "{owner}" WITH ADMIN OPTION')
    finally:
        admin.close()
    provision(db, owner, pw, connect)                                                              # fine: roles are created with plain SQL
    admin = connect("postgres", cluster["admin_pw"], "postgres")
    try:
        _run(admin, f"GRANT neon_superuser TO {P.APP_ROLE}")                                       # someone later makes the runtime role a neon_superuser
    finally:
        admin.close()
    conn = connect(owner, pw)
    try:
        with pytest.raises(psycopg2.Error) as exc:
            _run(conn, NEON_SQL.read_text())
        assert "neon_superuser" in str(exc.value)                                                  # the re-run notices and refuses
    finally:
        conn.close()


def test_the_guard_refuses_a_role_that_cannot_create_roles(cluster, neon_like_database):
    db, owner, pw, connect = neon_like_database
    admin = connect("postgres", cluster["admin_pw"], "postgres")
    weak, wpw = f"weak_{uuid.uuid4().hex[:8]}", secrets.token_hex(16)
    try:
        _run(admin, f'CREATE ROLE "{weak}" LOGIN PASSWORD %s', wpw)
        _run(admin, f'GRANT ALL ON DATABASE "{db}" TO "{weak}"')
    finally:
        admin.close()
    conn = connect(weak, wpw)
    try:
        with pytest.raises(psycopg2.Error) as exc:
            _run(conn, NEON_SQL.read_text())
        assert "CREATEROLE" in str(exc.value)
    finally:
        conn.close()


def test_the_documented_backup_and_restore_procedure_round_trips(cluster, neon_like_database, monkeypatch):
    """docs/deployment/RENDER_NEON.md section 10: pg_dump as the owner -> provision an empty database -> pg_restore --no-owner ->
    provision again (moves ownership) -> the privilege check passes and the data is there."""
    db, owner, pw, connect = neon_like_database
    provision(db, owner, pw, connect)
    mig = url_for(cluster, P.MIGRATOR_ROLE, MIGRATOR_PW, db)
    monkeypatch.setattr(settings, "MIGRATION_DATABASE_URL", mig.render_as_string(hide_password=False))
    command.upgrade(alembic_cfg(), "head")
    app = connect(P.APP_ROLE, LOCAL_APP_PW)
    try:
        _run(app, "INSERT INTO auth_events (id, actor, action, target) VALUES (gen_random_uuid(), 'tester', 'BACKUP_PROBE', 'x')")
    finally:
        app.close()

    c = cluster["container"]
    dump = _docker("exec", "-e", f"PGPASSWORD={pw}", c, "sh", "-c", f"pg_dump -h 127.0.0.1 -U {owner} -Fc {db} > /tmp/b.dump && wc -c < /tmp/b.dump", check=False)
    assert dump.returncode == 0, dump.stderr[-500:]
    assert int(dump.stdout.strip()) > 1000

    db2 = db + "_r"
    admin = connect("postgres", cluster["admin_pw"], "postgres")
    try:
        _run(admin, f'CREATE DATABASE "{db2}" OWNER "{owner}"')
    finally:
        admin.close()
    a2 = connect("postgres", cluster["admin_pw"], db2)
    try:
        _run(a2, "CREATE EXTENSION IF NOT EXISTS vector")
    finally:
        a2.close()
    provision(db2, owner, pw, connect)                                                              # 1) roles first (empty database)
    restore = _docker("exec", "-e", f"PGPASSWORD={pw}", c, "sh", "-c",
                      f"pg_restore -l /tmp/b.dump | grep -v -E 'DEFAULT ACL|COMMENT - EXTENSION' > /tmp/b.list && "
                      f"pg_restore -h 127.0.0.1 -U {owner} --no-owner --exit-on-error -L /tmp/b.list -d {db2} /tmp/b.dump", check=False)
    assert restore.returncode == 0, restore.stderr[-500:]                                           # 2) restore keeps table ACLs, drops the old owner
    provision(db2, owner, pw, connect)                                                              # 3) provisioning again moves ownership to evolutyz_owner

    assert catalog_problems(url_for(cluster, P.MIGRATOR_ROLE, MIGRATOR_PW, db2)) == []              # 4) exactly the manifest again
    app2 = connect(P.APP_ROLE, LOCAL_APP_PW, db2)
    try:
        assert one(app2, "SELECT count(*) FROM auth_events WHERE action = 'BACKUP_PROBE'") == 1     # the data came back
        denied(app2, "CREATE TABLE sneaky (id int)")
    finally:
        app2.close()
