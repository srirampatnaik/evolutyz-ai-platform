"""Runtime privilege manifest for the three-role database model, plus a read-only catalog check.

Roles (see docs/database-roles.md):
  * ``evolutyz_owner``    NOLOGIN. Owns every application table, sequence and function.
  * ``evolutyz_migrator`` LOGIN. Runs Alembic; may ``SET ROLE evolutyz_owner`` but does not inherit it.
  * ``evolutyz_app``      LOGIN. Used by the backend, Celery worker and Celery Beat. Holds ONLY the privileges below.

The manifest is the single source of truth for what the runtime role may do. It is explicit on purpose:
new tables receive SELECT and INSERT by default (``ALTER DEFAULT PRIVILEGES``); UPDATE and DELETE are granted
table by table, by the migration that needs them, and recorded here. :func:`check_catalog` fails for an unknown
table or any privilege that differs from the manifest, so a forgotten grant (or an accidental broad one) is caught
in CI and at deploy time (``python -m app.database.privileges``).

Nothing in this module writes to the database and nothing it prints contains credentials.
"""
from __future__ import annotations

import os
import sys
from typing import Dict, FrozenSet, List

from sqlalchemy import text
from sqlalchemy.engine import Connection

OWNER_ROLE = "evolutyz_owner"
MIGRATOR_ROLE = "evolutyz_migrator"
APP_ROLE = "evolutyz_app"

TABLE_PRIVILEGE_NAMES = ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")
SEQUENCE_PRIVILEGE_NAMES = ("USAGE", "SELECT", "UPDATE")

_RW = frozenset({"SELECT", "INSERT"})
_RWU = frozenset({"SELECT", "INSERT", "UPDATE"})

# What ``evolutyz_app`` may do. Anything not listed here (TRUNCATE, TRIGGER, REFERENCES, ownership, DDL ...) is denied.
TABLE_PRIVILEGES: Dict[str, FrozenSet[str]] = {
    "alembic_version": frozenset(),                                    # migrations only; the runtime never needs it
    # Append-only audit trails: the runtime can add and read events, never change or remove them.
    "brand_constitution_events": _RW,
    "knowledge_source_events": _RW,
    # Ordinary state. UPDATE is needed for status changes and for SELECT ... FOR UPDATE row locks.
    "blog_generation_jobs": _RWU,                                      # job state machine; never DELETE
    "blog_drafts": _RWU,                                               # review decision = UPDATE; never DELETE
    # Invite-only authentication (0013). Never DELETE; the audit trail is append-only; the rate table is pruned.
    "users": _RWU,
    "auth_tokens": _RWU,                                               # single-use state: used_at / revoked_at
    "user_sessions": _RWU,                                             # revocation + last_seen
    "feedback_notes": _RW,                                              # reviewer notes (0015): append-only
    "auth_events": _RW,                                                # append-only audit
    "auth_rate_events": frozenset({"SELECT", "INSERT", "DELETE"}),     # sliding-window counters, pruned
    "usage_events": _RWU,                                              # quota ledger: released_at on refund only
    "evaluation_authorizations": _RWU,                                 # Early Access evaluation decisions (0014); revoke = UPDATE
    "brand_constitutions": _RWU,
    "claim_conflicts": _RWU,
    "crawl_jobs": _RWU,
    "documents": _RWU,
    "ingestion_jobs": _RWU,
    "knowledge_entities": _RWU,
    "knowledge_sources": _RWU,
    "web_page_revisions": _RWU,
    "web_pages": _RWU,
    # Re-ingestion replaces derived rows, so these two also need DELETE.
    "document_chunks": frozenset({"SELECT", "INSERT", "DELETE"}),
    "document_claims": frozenset({"SELECT", "INSERT", "UPDATE", "DELETE"}),
}

# Sequences are used through nextval() column defaults only: USAGE, never UPDATE (setval) or SELECT.
SEQUENCE_PRIVILEGES: Dict[str, FrozenSet[str]] = {
    "brand_constitution_events_seq_seq": frozenset({"USAGE"}),
    "knowledge_source_events_seq_seq": frozenset({"USAGE"}),
    "auth_rate_events_id_seq": frozenset({"USAGE"}),
}

APPEND_ONLY_TABLES = frozenset({"brand_constitution_events", "knowledge_source_events"})   # triggers; auth_events is append-only by grant only

# ``ALTER DEFAULT PRIVILEGES FOR ROLE evolutyz_owner IN SCHEMA public`` must grant exactly this (restrictive model).
EXPECTED_DEFAULT_ACL = frozenset({
    (OWNER_ROLE, "r", APP_ROLE, "SELECT"),
    (OWNER_ROLE, "r", APP_ROLE, "INSERT"),
    (OWNER_ROLE, "S", APP_ROLE, "USAGE"),
})

_NOT_EXTENSION_MEMBER = """NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.classid = '{cls}'::regclass
                           AND d.objid = {oid} AND d.deptype = 'e')"""


def check_catalog(conn: Connection) -> List[str]:
    """Compare the live catalog with the manifest. Returns human-readable problems (empty list = compliant)."""
    problems: List[str] = []
    names = [OWNER_ROLE, MIGRATOR_ROLE, APP_ROLE]

    # ---- roles ----------------------------------------------------------------------------------------------
    roles = {r.rolname: r for r in conn.execute(text(
        "SELECT rolname, rolsuper, rolcreaterole, rolcreatedb, rolreplication, rolbypassrls, rolcanlogin "
        "FROM pg_roles WHERE rolname = ANY(:n)"), {"n": names})}
    for role in names:
        if role not in roles:
            problems.append(f"role {role} does not exist (run the provisioning step first)")
    for role, r in roles.items():
        for attr in ("rolsuper", "rolcreaterole", "rolcreatedb", "rolreplication", "rolbypassrls"):
            if getattr(r, attr):
                problems.append(f"role {role} must not have {attr}")
        if r.rolcanlogin != (role != OWNER_ROLE):
            problems.append(f"role {role}: rolcanlogin must be {role != OWNER_ROLE}")
    memberships = conn.execute(text(
        "SELECT m.rolname AS member, g.rolname AS grp, am.inherit_option, am.set_option "
        "FROM pg_auth_members am JOIN pg_roles g ON g.oid = am.roleid JOIN pg_roles m ON m.oid = am.member "
        "WHERE m.rolname = ANY(:n) OR g.rolname = ANY(:n)"), {"n": names}).all()
    expected_membership = {(MIGRATOR_ROLE, OWNER_ROLE, False, True)}
    # ADMIN-OPTION-only grants (inherit = false AND set = false) to a role that is NOT one of ours confer no privilege at all: they
    # only let that role manage the evolutyz_* roles. That is what a CREATEROLE provisioning identity (Neon's project owner)
    # automatically holds on the roles it created, so they are not reported. Any inheriting / SET-able membership still is.
    actual_membership = {(m.member, m.grp, m.inherit_option, m.set_option) for m in memberships
                         if not (m.member not in names and not m.inherit_option and not m.set_option)}
    for extra in sorted(actual_membership - expected_membership, key=str):
        problems.append(f"unexpected role membership: {extra[0]} -> {extra[1]} (inherit={extra[2]}, set={extra[3]})")
    for missing in sorted(expected_membership - actual_membership, key=str):
        problems.append(f"missing role membership: {missing[0]} -> {missing[1]} must be WITH INHERIT FALSE, SET TRUE")
    if APP_ROLE in roles:
        for other in (OWNER_ROLE, MIGRATOR_ROLE):
            if other in roles and conn.execute(text("SELECT pg_has_role(:a, :b, 'USAGE') OR pg_has_role(:a, :b, 'MEMBER')"),
                                               {"a": APP_ROLE, "b": other}).scalar():
                problems.append(f"{APP_ROLE} can reach role {other}")
    if problems and APP_ROLE not in roles:
        return problems                                           # the rest needs the roles to exist

    # ---- relations in schema public --------------------------------------------------------------------------
    rels = conn.execute(text(
        "SELECT c.oid, c.relname, c.relkind, pg_get_userbyid(c.relowner) AS owner FROM pg_class c "
        "JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'public' "
        "AND c.relkind IN ('r','p','v','m','S','f') "
        "AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.classid = 'pg_class'::regclass AND d.objid = c.oid "
        "                AND d.deptype = 'e') ORDER BY c.relname")).all()
    tables = {r.relname: r for r in rels if r.relkind in ("r", "p")}
    sequences = {r.relname: r for r in rels if r.relkind == "S"}
    for r in rels:
        if r.relkind in ("v", "m", "f"):
            problems.append(f"unexpected {r.relkind!r} relation {r.relname}: add it to the privilege manifest design")
        if r.owner != OWNER_ROLE:
            problems.append(f"{r.relname} is owned by {r.owner}, expected {OWNER_ROLE}")
    for name in sorted(set(tables) - set(TABLE_PRIVILEGES)):
        problems.append(f"table {name} is not in the privilege manifest (add it with its explicit grants)")
    for name in sorted(set(TABLE_PRIVILEGES) - set(tables)):
        problems.append(f"manifest lists table {name}, which does not exist")
    for name in sorted(set(sequences) - set(SEQUENCE_PRIVILEGES)):
        problems.append(f"sequence {name} is not in the privilege manifest")
    for name in sorted(set(SEQUENCE_PRIVILEGES) - set(sequences)):
        problems.append(f"manifest lists sequence {name}, which does not exist")

    for name, rel in tables.items():
        expected = TABLE_PRIVILEGES.get(name)
        if expected is None:
            continue
        actual = {p for p in TABLE_PRIVILEGE_NAMES if conn.execute(
            text("SELECT has_table_privilege(:r, :o, :p)"), {"r": APP_ROLE, "o": rel.oid, "p": p}).scalar()}
        if actual != expected:
            problems.append(f"{name}: {APP_ROLE} has {sorted(actual)}, manifest says {sorted(expected)}")
        col_acls = conn.execute(text("SELECT count(*) FROM pg_attribute WHERE attrelid = :o AND attacl IS NOT NULL"),
                                {"o": rel.oid}).scalar()
        if col_acls:
            problems.append(f"{name}: column-level privileges exist; the manifest only allows table-level grants")
    for name, rel in sequences.items():
        expected = SEQUENCE_PRIVILEGES.get(name)
        if expected is None:
            continue
        actual = {p for p in SEQUENCE_PRIVILEGE_NAMES if conn.execute(
            text("SELECT has_sequence_privilege(:r, :o, :p)"), {"r": APP_ROLE, "o": rel.oid, "p": p}).scalar()}
        if actual != expected:
            problems.append(f"sequence {name}: {APP_ROLE} has {sorted(actual)}, manifest says {sorted(expected)}")

    # ---- functions and types ---------------------------------------------------------------------------------
    for fn in conn.execute(text(
            "SELECT p.oid::regprocedure::text AS sig, pg_get_userbyid(p.proowner) AS owner FROM pg_proc p "
            "JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname = 'public' "
            "AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.classid = 'pg_proc'::regclass AND d.objid = p.oid "
            "                AND d.deptype = 'e')")):
        if fn.owner != OWNER_ROLE:
            problems.append(f"function {fn.sig} is owned by {fn.owner}, expected {OWNER_ROLE}")
    for ty in conn.execute(text(
            "SELECT t.typname, pg_get_userbyid(t.typowner) AS owner FROM pg_type t "
            "JOIN pg_namespace n ON n.oid = t.typnamespace WHERE n.nspname = 'public' AND t.typtype IN ('e','d') "
            "AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.classid = 'pg_type'::regclass AND d.objid = t.oid "
            "                AND d.deptype = 'e')")):
        if ty.owner != OWNER_ROLE:
            problems.append(f"type {ty.typname} is owned by {ty.owner}, expected {OWNER_ROLE}")

    # ---- schema and database ---------------------------------------------------------------------------------
    def has(sql: str, **params) -> bool:
        return bool(conn.execute(text(sql), params).scalar())

    if has("SELECT has_schema_privilege(:r, 'public', 'CREATE')", r=APP_ROLE):
        problems.append(f"{APP_ROLE} can CREATE in schema public")
    if not has("SELECT has_schema_privilege(:r, 'public', 'USAGE')", r=APP_ROLE):
        problems.append(f"{APP_ROLE} lacks USAGE on schema public")
    if not has("SELECT has_schema_privilege(:r, 'public', 'CREATE')", r=OWNER_ROLE):
        problems.append(f"{OWNER_ROLE} cannot CREATE in schema public")
    if has("SELECT has_schema_privilege('public', 'public', 'CREATE')"):
        problems.append("PUBLIC can CREATE in schema public")
    for priv in ("CREATE", "TEMPORARY"):
        if has("SELECT has_database_privilege(:r, current_database(), :p)", r=APP_ROLE, p=priv):
            problems.append(f"{APP_ROLE} has {priv} on the database")
    for role in (APP_ROLE, MIGRATOR_ROLE):
        if not has("SELECT has_database_privilege(:r, current_database(), 'CONNECT')", r=role):
            problems.append(f"{role} cannot CONNECT to the database")

    # ---- default privileges (restrictive model) --------------------------------------------------------------
    actual_defaults = set()
    for row in conn.execute(text(
            "SELECT pg_get_userbyid(d.defaclrole) AS creator, d.defaclobjtype AS kind, "
            "       CASE WHEN a.grantee = 0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee) END AS grantee, "
            "       a.privilege_type AS priv "
            "FROM pg_default_acl d, LATERAL aclexplode(d.defaclacl) a "
            "WHERE d.defaclnamespace IN (0, 'public'::regnamespace)")):
        if row.creator == "cloud_admin" and row.grantee == "neon_superuser":
            continue                                                # Neon's own platform ACL on objects Neon creates; none of ours
        if row.grantee != row.creator:                              # the creator's own entry is implicit
            actual_defaults.add((row.creator, row.kind, row.grantee, row.priv))
    for extra in sorted(actual_defaults - EXPECTED_DEFAULT_ACL):
        problems.append(f"unexpected default privilege: {extra}")
    for missing in sorted(EXPECTED_DEFAULT_ACL - actual_defaults):
        problems.append(f"missing default privilege: {missing}")
    return problems


def main() -> int:
    """Deploy-time self-check: ``python -m app.database.privileges`` (run by the ``migrate`` service after Alembic)."""
    from sqlalchemy import create_engine

    url = os.environ.get("MIGRATION_DATABASE_URL")
    if not url:
        print("privilege check: MIGRATION_DATABASE_URL is not set", file=sys.stderr)
        return 2
    engine = create_engine(url)
    try:
        with engine.connect() as conn:
            problems = check_catalog(conn)
    finally:
        engine.dispose()
    if problems:
        print(f"privilege check FAILED ({len(problems)} problem(s)):", file=sys.stderr)
        for p in problems:
            print(f"  - {p}", file=sys.stderr)
        return 1
    print("privilege check passed: the catalog matches the runtime privilege manifest")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
