"""Phase A.1: database role separation. The application runs as ``evolutyz_app``; these tests prove what that role
can and cannot do, that the three-role model is intact, and that migrations behave under the migrator/owner identity.

Never asserts on a message that could contain a credential, and never prints one.
"""
import importlib.util
import os
import uuid
from pathlib import Path

import psycopg2
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from app.core.config import settings
from app.database import privileges as P
from app.models.knowledge import KnowledgeSource
from tests import db_roles
from tests.crawl_helpers import make_source
from tests.db_roles import identities, new_owner_engine

APP, OWNER, MIGRATOR = P.APP_ROLE, P.OWNER_ROLE, P.MIGRATOR_ROLE
BACKEND_ROOT = Path(__file__).resolve().parents[1]
INSUFFICIENT_PRIVILEGE = "42501"
AUDIT_TABLES = sorted(P.APPEND_ONLY_TABLES)


# ---------------------------------------------------------------------------------------------------- helpers
@pytest.fixture
def app_conn():
    """A raw autocommit connection to the test database as the restricted runtime role (no txn to abort)."""
    conn = identities().connect(identities().app_url())
    yield conn
    conn.close()


def denied(conn, statement: str) -> None:
    """The statement must fail with 'insufficient privilege' (42501), proving the privilege (not the trigger) stops it."""
    cur = conn.cursor()
    try:
        cur.execute(statement)
    except psycopg2.Error as error:
        assert error.pgcode == INSUFFICIENT_PRIVILEGE, f"expected 42501 but got {error.pgcode} for: {statement[:70]}"
        return
    pytest.fail(f"statement unexpectedly SUCCEEDED as {APP}: {statement[:70]}")


def one(conn, statement: str, *params):
    cur = conn.cursor()
    cur.execute(statement, params or None)
    return cur.fetchone()[0]


def alembic_cfg() -> Config:
    cfg = Config(str(BACKEND_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_ROOT / "alembic"))
    return cfg


def catalog_problems(url) -> list:
    engine = create_engine(url)
    try:
        with engine.connect() as conn:
            return P.check_catalog(conn)
    finally:
        engine.dispose()


# ------------------------------------------------------------------------------- 1. who the application is
def test_application_connects_as_the_restricted_runtime_role():
    engine = create_engine(settings.sync_database_uri)
    try:
        with engine.connect() as conn:
            row = conn.execute(text(
                "SELECT current_user, session_user, r.rolsuper, r.rolcreaterole, r.rolcreatedb, r.rolreplication, "
                "r.rolbypassrls FROM pg_roles r WHERE r.rolname = current_user")).one()
    finally:
        engine.dispose()
    assert (row[0], row[1]) == (APP, APP)
    assert not any(row[2:]), "the runtime role must have no SUPERUSER/CREATEROLE/CREATEDB/REPLICATION/BYPASSRLS"


def test_the_async_engine_also_connects_as_the_runtime_role():
    import asyncio
    from sqlalchemy.ext.asyncio import create_async_engine

    async def who():
        engine = create_async_engine(settings.async_database_uri)
        try:
            async with engine.connect() as conn:
                return (await conn.execute(text("SELECT current_user"))).scalar()
        finally:
            await engine.dispose()

    assert asyncio.run(who()) == APP


def test_runtime_role_cannot_assume_the_owner_or_migrator_role(app_conn):
    denied(app_conn, f"SET ROLE {OWNER}")
    denied(app_conn, f"SET ROLE {MIGRATOR}")
    denied(app_conn, f"SET SESSION AUTHORIZATION {OWNER}")
    assert one(app_conn, "SELECT count(*) FROM pg_auth_members WHERE member = %s::regrole", APP) == 0
    for other in (OWNER, MIGRATOR):
        assert one(app_conn, "SELECT pg_has_role(%s, %s, 'USAGE') OR pg_has_role(%s, %s, 'MEMBER')", APP, other, APP, other) is False


def test_role_model_matches_the_design():
    with db_roles.connection(identities().app_url()) as conn:
        cur = conn.cursor()
        cur.execute("SELECT rolname, rolcanlogin, rolsuper, rolcreaterole, rolcreatedb, rolreplication, rolbypassrls "
                    "FROM pg_roles WHERE rolname IN (%s, %s, %s) ORDER BY rolname", (OWNER, MIGRATOR, APP))
        rows = {r[0]: r[1:] for r in cur.fetchall()}
        assert rows[OWNER] == (False, False, False, False, False, False), "owner must be NOLOGIN and unprivileged"
        assert rows[MIGRATOR] == (True, False, False, False, False, False)
        assert rows[APP] == (True, False, False, False, False, False)
        cur.execute("SELECT m.rolname, g.rolname, am.inherit_option, am.set_option FROM pg_auth_members am "
                    "JOIN pg_roles m ON m.oid = am.member JOIN pg_roles g ON g.oid = am.roleid "
                    "WHERE m.rolname IN (%s, %s, %s) OR g.rolname IN (%s, %s, %s)", (OWNER, MIGRATOR, APP) * 2)
        assert cur.fetchall() == [(MIGRATOR, OWNER, False, True)], "only migrator -> owner (SET, no INHERIT) may exist"


def test_migrator_does_not_inherit_owner_privileges_until_it_assumes_the_role():
    conn = identities().connect(identities().migrator_url())
    try:
        denied(conn, "SELECT 1 FROM public.knowledge_sources LIMIT 1")   # no USAGE on the schema, no table privileges
        denied(conn, "TRUNCATE public.knowledge_source_events")
        denied(conn, "CREATE TABLE public.tamper (id int)")
        cur = conn.cursor()
        cur.execute(f'SET ROLE "{OWNER}"')
        cur.execute("SELECT 1 FROM public.knowledge_sources LIMIT 1")     # allowed once it explicitly assumes the owner
    finally:
        conn.close()


# ---------------------------------------------------------- 2. the audit tables: read and add, nothing else
def test_runtime_role_can_insert_and_read_audit_events(app_conn):
    sid = make_source()                                              # the application path (evolutyz_app)
    cur = app_conn.cursor()
    cur.execute("INSERT INTO knowledge_source_events (id, source_id, event_type, actor_id, previous_config, new_config, comment) "
                "VALUES (gen_random_uuid(), %s, 'CRAWL_CONFIG_UPDATED', 'rhea', NULL, '{}'::jsonb, 'reviewed')", (str(sid),))
    cur.execute("SELECT count(*), min(seq) IS NOT NULL FROM knowledge_source_events WHERE source_id = %s", (str(sid),))
    assert cur.fetchone() == (1, True), "INSERT + SELECT work and the sequence default (USAGE) is usable"


@pytest.mark.parametrize("table", AUDIT_TABLES)
def test_runtime_role_cannot_modify_or_remove_audit_history_or_the_table(app_conn, table):
    for statement in (
        f"UPDATE {table} SET id = id WHERE false",                   # the privilege check precedes any row or trigger
        f"DELETE FROM {table} WHERE false",
        f"TRUNCATE {table}",
        f"ALTER TABLE {table} ADD COLUMN tamper int",
        f"ALTER TABLE {table} DISABLE TRIGGER ALL",
        f"ALTER TABLE {table} OWNER TO {APP}",
        f"ALTER TABLE {table} RENAME TO {table}_x",
        f"ALTER TABLE {table} DROP CONSTRAINT {table}_pkey CASCADE",
        f"DROP TABLE {table}",
        f"COMMENT ON TABLE {table} IS 'x'",
        f"CREATE INDEX tamper_idx ON {table} (id)",
        f"CREATE TRIGGER tamper BEFORE INSERT ON {table} FOR EACH ROW EXECUTE FUNCTION knowledge_source_events_append_only()",
        f"CREATE POLICY tamper ON {table} USING (true)",
    ):
        denied(app_conn, statement)
    privs = {p for p in P.TABLE_PRIVILEGE_NAMES if one(app_conn, "SELECT has_table_privilege(%s, %s, %s)", APP, table, p)}
    assert privs == {"SELECT", "INSERT"}


def test_runtime_role_cannot_disable_replace_or_bypass_the_append_only_trigger(app_conn):
    for statement in (
        "ALTER TABLE knowledge_source_events DISABLE TRIGGER trg_knowledge_source_events_append_only",
        "DROP TRIGGER trg_knowledge_source_events_append_only ON knowledge_source_events",
        "CREATE OR REPLACE FUNCTION knowledge_source_events_append_only() RETURNS trigger AS $$ BEGIN RETURN NEW; END $$ LANGUAGE plpgsql",
        "DROP FUNCTION knowledge_source_events_append_only()",
        f"ALTER FUNCTION knowledge_source_events_append_only() OWNER TO {APP}",
        "SET session_replication_role = replica",                    # the superuser-only switch that skips ordinary triggers
        "SET session_replication_role TO 'replica'",
        "UPDATE pg_catalog.pg_trigger SET tgenabled = 'D' WHERE tgname = 'trg_knowledge_source_events_append_only'",
        "ALTER TABLE brand_constitutions DISABLE TRIGGER trg_brand_constitutions_immutable",
        "DROP TRIGGER trg_brand_constitutions_immutable ON brand_constitutions",
    ):
        denied(app_conn, statement)
    enabled = one(app_conn, "SELECT tgenabled FROM pg_trigger WHERE tgname = 'trg_knowledge_source_events_append_only'")
    assert enabled == "O", "the append-only trigger is still enabled after every attempt"
    assert one(app_conn, "SELECT pg_get_userbyid(proowner) FROM pg_proc WHERE proname = 'knowledge_source_events_append_only'") == OWNER


def test_runtime_role_cannot_tamper_with_the_audit_sequence(app_conn):
    denied(app_conn, "SELECT setval('knowledge_source_events_seq_seq', 1)")
    denied(app_conn, "ALTER SEQUENCE knowledge_source_events_seq_seq RESTART WITH 1")
    denied(app_conn, "ALTER SEQUENCE knowledge_source_events_seq_seq OWNER TO " + APP)
    assert one(app_conn, "SELECT nextval('knowledge_source_events_seq_seq') > 0") is True      # USAGE still works


def test_the_trigger_still_blocks_even_the_owner():
    """Defence in depth: the owner identity (privileged, but not a superuser) is also stopped by the trigger."""
    sid = make_source()
    engine = new_owner_engine()
    try:
        with engine.begin() as conn:
            conn.execute(text("INSERT INTO knowledge_source_events (id, source_id, event_type, actor_id, new_config, comment) "
                              "VALUES (gen_random_uuid(), :s, 'CRAWL_CONFIG_UPDATED', 'rhea', '{}'::jsonb, 'ok')"), {"s": str(sid)})
        for statement in ("UPDATE knowledge_source_events SET comment = 'x'", "DELETE FROM knowledge_source_events"):
            with pytest.raises(Exception, match="append-only"):
                with engine.begin() as conn:
                    conn.execute(text(statement))
    finally:
        engine.dispose()


# ------------------------------------------------------- 3. nothing else the runtime role must never be able to do
def test_runtime_role_cannot_change_schema_roles_or_server(app_conn):
    for statement in (
        "CREATE TABLE tamper (id int)", "CREATE TEMP TABLE tamper (id int)", "CREATE SCHEMA tamper",
        "CREATE FUNCTION tamper() RETURNS int AS 'SELECT 1' LANGUAGE sql", "CREATE EXTENSION pg_trgm",
        "CREATE ROLE tamper", f"ALTER ROLE {APP} SUPERUSER", f"ALTER ROLE {APP} CREATEDB", "CREATE DATABASE tamper",
        "ALTER SYSTEM SET log_statement = 'all'", "COPY documents TO PROGRAM 'true'",
        "COPY documents TO '/tmp/evolutyz_tamper'", "DROP TABLE documents", "ALTER TABLE documents ADD COLUMN tamper int",
        "TRUNCATE documents", "DELETE FROM knowledge_sources WHERE false", "SELECT 1 FROM alembic_version",
        "UPDATE alembic_version SET version_num = version_num",
    ):
        denied(app_conn, statement)


def test_runtime_role_cannot_grant_itself_more(app_conn):
    cur = app_conn.cursor()
    for grant in ("GRANT UPDATE, DELETE, TRUNCATE ON knowledge_source_events TO " + APP,
                  "GRANT ALL ON brand_constitution_events TO " + APP, "GRANT ALL ON ALL TABLES IN SCHEMA public TO " + APP):
        try:
            cur.execute(grant)              # PostgreSQL only WARNS ("no privileges were granted") when a grant option is missing
        except psycopg2.Error as error:
            assert error.pgcode == INSUFFICIENT_PRIVILEGE
    for table in AUDIT_TABLES:
        for priv in ("UPDATE", "DELETE", "TRUNCATE", "TRIGGER", "REFERENCES"):
            assert one(app_conn, "SELECT has_table_privilege(%s, %s, %s)", APP, table, priv) is False
    assert catalog_problems(identities().app_url()) == []


def test_ordinary_application_crud_still_works(app_conn):
    sid = make_source()
    cur = app_conn.cursor()
    cur.execute("UPDATE knowledge_sources SET title = 'renamed' WHERE id = %s", (str(sid),))
    assert cur.rowcount == 1
    cur.execute("SELECT title FROM knowledge_sources WHERE id = %s FOR UPDATE", (str(sid),))   # row locks need UPDATE
    assert cur.fetchone() == ("renamed",)
    for table, privileges in P.TABLE_PRIVILEGES.items():
        if "SELECT" in privileges:
            cur.execute(f"SELECT count(*) FROM {table}")
    denied(app_conn, "DELETE FROM knowledge_sources")                 # source rows are never deleted by the runtime


# ------------------------------------------------------------------ 4. the manifest and the catalog
def test_catalog_matches_the_manifest_exactly():
    assert catalog_problems(identities().app_url()) == []


def test_default_privileges_for_new_tables_and_sequences_are_restrictive_and_unknown_tables_are_flagged():
    owner = new_owner_engine()
    try:
        with owner.begin() as conn:
            conn.execute(text("CREATE TABLE a1_probe (id serial PRIMARY KEY, v text)"))
        try:
            with db_roles.connection(identities().app_url()) as conn:
                got = {p for p in P.TABLE_PRIVILEGE_NAMES if one(conn, "SELECT has_table_privilege(%s, 'a1_probe', %s)", APP, p)}
                assert got == {"SELECT", "INSERT"}, "new tables get SELECT + INSERT only"
                assert one(conn, "SELECT has_sequence_privilege(%s, 'a1_probe_id_seq', 'USAGE')", APP) is True
                assert one(conn, "SELECT has_sequence_privilege(%s, 'a1_probe_id_seq', 'UPDATE')", APP) is False
                assert one(conn, "SELECT pg_get_userbyid(relowner) FROM pg_class WHERE relname = 'a1_probe'") == OWNER
            problems = catalog_problems(identities().app_url())
            assert any("a1_probe" in p and "not in the privilege manifest" in p for p in problems)
        finally:
            with owner.begin() as conn:
                conn.execute(text("DROP TABLE IF EXISTS a1_probe"))
    finally:
        owner.dispose()
    assert catalog_problems(identities().app_url()) == []


@pytest.mark.parametrize("grant,revoke,needle", [
    ("GRANT UPDATE ON knowledge_source_events TO evolutyz_app", "REVOKE UPDATE ON knowledge_source_events FROM evolutyz_app", "knowledge_source_events"),
    ("GRANT TRUNCATE ON documents TO evolutyz_app", "REVOKE TRUNCATE ON documents FROM evolutyz_app", "documents"),
    ("GRANT DELETE ON brand_constitution_events TO evolutyz_app", "REVOKE DELETE ON brand_constitution_events FROM evolutyz_app", "brand_constitution_events"),
    ("GRANT SELECT ON alembic_version TO evolutyz_app", "REVOKE SELECT ON alembic_version FROM evolutyz_app", "alembic_version"),
    ("GRANT UPDATE ON SEQUENCE knowledge_source_events_seq_seq TO evolutyz_app", "REVOKE UPDATE ON SEQUENCE knowledge_source_events_seq_seq FROM evolutyz_app", "knowledge_source_events_seq_seq"),
    ("GRANT CREATE ON SCHEMA public TO evolutyz_app", "REVOKE CREATE ON SCHEMA public FROM evolutyz_app", "CREATE in schema public"),
    ("GRANT evolutyz_owner TO evolutyz_app", "REVOKE evolutyz_owner FROM evolutyz_app", "membership"),
    ("GRANT UPDATE (comment) ON knowledge_source_events TO evolutyz_app", "REVOKE UPDATE (comment) ON knowledge_source_events FROM evolutyz_app", "column-level"),
])
def test_any_unexpected_privilege_fails_the_catalog_check(grant, revoke, needle):
    admin = identities().connect(identities().admin_url(identities().test_db))
    try:
        cur = admin.cursor()
        cur.execute(grant)
        try:
            problems = catalog_problems(identities().app_url())
            assert problems and any(needle in p for p in problems), problems
        finally:
            cur.execute(revoke)
    finally:
        admin.close()
    assert catalog_problems(identities().app_url()) == []


def test_privilege_self_check_cli_passes_and_prints_no_credentials(monkeypatch, capsys):
    monkeypatch.setenv("MIGRATION_DATABASE_URL", settings.MIGRATION_DATABASE_URL)
    assert P.main() == 0
    captured = capsys.readouterr()
    secret_values = [identities().password(k) for k in db_roles.CRED_NAMES]
    assert not any(v in captured.out or v in captured.err for v in secret_values)


# ---------------------------------------------------------------- 5. migrations under the migrator/owner identity
def test_migrations_refuse_a_superuser_the_runtime_role_and_a_missing_url(monkeypatch):
    ids = identities()
    monkeypatch.setattr(settings, "MIGRATION_DATABASE_URL", ids.admin_url(ids.test_db).render_as_string(hide_password=False))
    with pytest.raises(RuntimeError, match="Refusing to run migrations as the superuser"):
        command.upgrade(alembic_cfg(), "head")
    monkeypatch.setattr(settings, "MIGRATION_DATABASE_URL", ids.app_url().render_as_string(hide_password=False))
    with pytest.raises(Exception):                                   # the runtime role cannot SET ROLE to the owner
        command.upgrade(alembic_cfg(), "head")
    monkeypatch.setattr(settings, "MIGRATION_DATABASE_URL", None)
    with pytest.raises(RuntimeError, match="MIGRATION_DATABASE_URL is not set"):
        command.upgrade(alembic_cfg(), "head")


def test_migration_0010_fails_clearly_when_the_roles_are_not_provisioned():
    spec = importlib.util.spec_from_file_location("m0010", BACKEND_ROOT / "alembic" / "versions" / "0010_runtime_grants.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    class NoRoles:
        def execute(self, *_a, **_k):
            class R:
                def scalar(self_inner):
                    return None
            return R()

    with pytest.raises(RuntimeError, match="roles to be provisioned first"):
        module._require_provisioned(NoRoles())


def _fresh_name(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


def test_a_fresh_database_provisions_migrates_and_matches_the_manifest(monkeypatch):
    ids, name = identities(), _fresh_name("evolutyz_a1_fresh")
    db_roles.ensure_database(name)
    try:
        db_roles.provision_database(name)
        monkeypatch.setattr(settings, "MIGRATION_DATABASE_URL", ids.migrator_url(name).render_as_string(hide_password=False))
        command.upgrade(alembic_cfg(), "head")                       # extension was pre-created by provisioning
        assert catalog_problems(ids.migrator_url(name)) == []
        with db_roles.connection(ids.app_url(name)) as conn:                 # the runtime role works on the freshly built database
            assert one(conn, "SELECT count(*) FROM knowledge_sources") == 0
        assert catalog_problems(ids.app_url(name)) == []
    finally:
        db_roles.drop_database(name)


def test_a_legacy_database_owned_by_the_superuser_is_converted_without_losing_data(monkeypatch):
    """Mirrors the live cutover: a database built before role separation (everything owned by the superuser) with data in
    it. Migrating before provisioning must fail clearly; provisioning must transfer ownership, keep the data, and be
    idempotent (re-running it must not strip the grants made by migration 0010)."""
    ids, name = identities(), _fresh_name("evolutyz_a1_legacy")
    db_roles.ensure_database(name)
    admin_engine = None
    try:
        # 1. legacy state: superuser builds the schema up to 0009 and data exists
        monkeypatch.setenv("MIGRATION_ALLOW_SUPERUSER", "1")
        monkeypatch.setattr(settings, "MIGRATION_ROLE", None)
        monkeypatch.setattr(settings, "MIGRATION_DATABASE_URL", ids.admin_url(name).render_as_string(hide_password=False))
        command.upgrade(alembic_cfg(), "0009_knowledge_source_audit")
        monkeypatch.delenv("MIGRATION_ALLOW_SUPERUSER")
        monkeypatch.setattr(settings, "MIGRATION_ROLE", OWNER)
        admin_engine = create_engine(ids.admin_url(name))
        with Session(admin_engine) as s:
            src = KnowledgeSource(title="legacy", source_type="COMPANY_WEBSITE", source_url="https://legacy.example/",
                                  scope_key="corporate", scope_type="corporate", access_classification="PUBLIC",
                                  approval_status="APPROVED", created_by="erin", trust_class="OFFICIAL_COMPANY",
                                  domain="legacy.example", crawl_policy="AUTO")
            s.add(src)
            s.commit()
            source_id = str(src.id)
        with admin_engine.begin() as conn:
            conn.execute(text("INSERT INTO knowledge_source_events (id, source_id, event_type, actor_id, new_config, comment) "
                              "VALUES (gen_random_uuid(), :s, 'CRAWL_CONFIG_UPDATED', 'rhea', '{}'::jsonb, 'legacy event')"),
                         {"s": source_id})
            owners = {r[0] for r in conn.execute(text(
                "SELECT pg_get_userbyid(relowner) FROM pg_class WHERE relnamespace = 'public'::regnamespace "
                "AND relkind IN ('r','S')"))}
        assert owners == {ids.admin_user}, "precondition: everything is owned by the superuser"

        # 2. migrating as migrator -> owner BEFORE provisioning fails clearly (and changes nothing)
        monkeypatch.setattr(settings, "MIGRATION_DATABASE_URL", ids.migrator_url(name).render_as_string(hide_password=False))
        with pytest.raises(RuntimeError, match="has not been provisioned"):
            command.upgrade(alembic_cfg(), "head")

        # 3. provision (ownership transfer), then break ownership of one table: migration 0010 must refuse
        db_roles.provision_database(name)
        with admin_engine.begin() as conn:
            conn.execute(text(f"ALTER TABLE documents OWNER TO {ids.admin_user}"))
        with pytest.raises(RuntimeError, match=f"Not owned by {OWNER}: documents"):
            command.upgrade(alembic_cfg(), "head")

        # 4. provisioning is idempotent and repairs it; the migration then succeeds; the catalog matches the manifest
        db_roles.provision_database(name)
        command.upgrade(alembic_cfg(), "head")
        assert catalog_problems(ids.migrator_url(name)) == []
        db_roles.provision_database(name)                            # re-running must NOT strip migration 0010's grants
        assert catalog_problems(ids.migrator_url(name)) == []

        # 5. data survived; the runtime role can use it but still cannot touch the audit trail
        with db_roles.connection(ids.app_url(name)) as conn:
            assert one(conn, "SELECT count(*) FROM knowledge_sources WHERE id = %s", source_id) == 1
            assert one(conn, "SELECT count(*) FROM knowledge_source_events WHERE comment = 'legacy event'") == 1
            denied(conn, "UPDATE knowledge_source_events SET comment = 'x'")
            denied(conn, "DELETE FROM knowledge_source_events")
            denied(conn, "TRUNCATE knowledge_source_events")
    finally:
        if admin_engine is not None:
            admin_engine.dispose()
        db_roles.drop_database(name)


def test_migration_0010_downgrade_returns_the_runtime_role_to_select_and_insert(monkeypatch):
    ids, name = identities(), _fresh_name("evolutyz_a1_down")
    db_roles.ensure_database(name)
    try:
        db_roles.provision_database(name)
        monkeypatch.setattr(settings, "MIGRATION_DATABASE_URL", ids.migrator_url(name).render_as_string(hide_password=False))
        command.upgrade(alembic_cfg(), "head")
        command.downgrade(alembic_cfg(), "0009_knowledge_source_audit")
        with db_roles.connection(ids.app_url(name)) as conn:
            for table in P.TABLE_PRIVILEGES:
                if table not in ("alembic_version", "blog_drafts", "blog_generation_jobs", "users", "auth_tokens", "user_sessions", "auth_events",
                                 "auth_rate_events", "usage_events", "evaluation_authorizations", "feedback_notes"):   # created by 0011-0014, gone after this downgrade
                    assert one(conn, "SELECT has_table_privilege(%s, %s, 'UPDATE')", APP, table) is False
                    assert one(conn, "SELECT has_table_privilege(%s, %s, 'DELETE')", APP, table) is False
        command.upgrade(alembic_cfg(), "head")
        assert catalog_problems(ids.migrator_url(name)) == []
    finally:
        db_roles.drop_database(name)
