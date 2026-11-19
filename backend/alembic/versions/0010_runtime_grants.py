"""runtime_grants: explicit privileges for the restricted runtime role (evolutyz_app)

Revision ID: 0010_runtime_grants
Revises: 0009_knowledge_source_audit
Create Date: 2026-11-22 10:00:00.000000

Phase A.1 (database role separation). Grants only; no schema or data change.

Prerequisite: the roles must have been provisioned (db/provision_roles.sql, run by the ``db_provision`` compose
service) and this migration must run as ``evolutyz_owner`` (``evolutyz_migrator`` + ``SET ROLE``, see
alembic/env.py). It FAILS CLEARLY, and does not silently skip anything, when:
  * a required role does not exist,
  * ``evolutyz_app`` is a member of another role, or
  * an application table / sequence is not owned by ``evolutyz_owner`` (a GRANT by a non-owner would only emit a
    warning and leave the table without grants).

Restrictive model: new tables get SELECT + INSERT through ``ALTER DEFAULT PRIVILEGES`` (set up by provisioning);
UPDATE and DELETE are granted here explicitly. The two audit tables stay SELECT + INSERT only, so the runtime can
neither change nor delete audit history, nor TRUNCATE it, alter it, or touch its trigger (it does not own it).
The grants are written out in full (a frozen snapshot of backend/app/database/privileges.py at this revision); later
migrations grant for the tables they add.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0010_runtime_grants"
down_revision: Union[str, None] = "0009_knowledge_source_audit"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

OWNER, MIGRATOR, APP = "evolutyz_owner", "evolutyz_migrator", "evolutyz_app"

# table -> privileges for the runtime role at this revision
TABLES = {
    "alembic_version": (),
    "brand_constitution_events": ("SELECT", "INSERT"),
    "knowledge_source_events": ("SELECT", "INSERT"),
    "brand_constitutions": ("SELECT", "INSERT", "UPDATE"),
    "claim_conflicts": ("SELECT", "INSERT", "UPDATE"),
    "crawl_jobs": ("SELECT", "INSERT", "UPDATE"),
    "documents": ("SELECT", "INSERT", "UPDATE"),
    "ingestion_jobs": ("SELECT", "INSERT", "UPDATE"),
    "knowledge_entities": ("SELECT", "INSERT", "UPDATE"),
    "knowledge_sources": ("SELECT", "INSERT", "UPDATE"),
    "web_page_revisions": ("SELECT", "INSERT", "UPDATE"),
    "web_pages": ("SELECT", "INSERT", "UPDATE"),
    "document_chunks": ("SELECT", "INSERT", "DELETE"),
    "document_claims": ("SELECT", "INSERT", "UPDATE", "DELETE"),
}
SEQUENCES = ("brand_constitution_events_seq_seq", "knowledge_source_events_seq_seq")
ALL_TABLE_PRIVILEGES = ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")


def _require_provisioned(bind) -> None:
    missing = [r for r in (OWNER, MIGRATOR, APP)
               if not bind.execute(sa.text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": r}).scalar()]
    if missing:
        raise RuntimeError(
            f"Migration 0010 requires the database roles to be provisioned first (missing: {', '.join(missing)}). "
            "Run db/provision_roles.sql as a superuser (docker compose: the db_provision service) before Alembic.")
    member_of = bind.execute(sa.text(
        "SELECT g.rolname FROM pg_auth_members am JOIN pg_roles g ON g.oid = am.roleid "
        "WHERE am.member = CAST(:a AS regrole)"), {"a": APP}).scalars().all()
    if member_of:
        raise RuntimeError(f"{APP} must not be a member of any role (found: {', '.join(member_of)}); "
                           "re-run db/provision_roles.sql")
    not_owned = bind.execute(sa.text(
        "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'public' AND c.relkind IN ('r','p','S') AND c.relowner <> CAST(:o AS regrole) "
        "AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.classid = 'pg_class'::regclass AND d.objid = c.oid "
        "                AND d.deptype = 'e') ORDER BY c.relname"), {"o": OWNER}).scalars().all()
    if not_owned:
        raise RuntimeError(
            f"Not owned by {OWNER}: {', '.join(not_owned)}. Ownership has not been transferred: run "
            "db/provision_roles.sql (the db_provision service) before Alembic, and run Alembic as "
            f"{MIGRATOR} with MIGRATION_ROLE={OWNER}.")


def upgrade() -> None:
    bind = op.get_bind()
    _require_provisioned(bind)

    # Start from nothing, then grant exactly the manifest (works for fresh databases, where the default privileges
    # already granted SELECT + INSERT, and for pre-existing ones, where they did not).
    for table in TABLES:
        op.execute(f'REVOKE ALL ON TABLE "{table}" FROM {APP}')
    for seq in SEQUENCES:
        op.execute(f'REVOKE ALL ON SEQUENCE "{seq}" FROM {APP}')
    for table, privileges in TABLES.items():
        if privileges:
            op.execute(f'GRANT {", ".join(privileges)} ON TABLE "{table}" TO {APP}')
    for seq in SEQUENCES:
        op.execute(f'GRANT USAGE ON SEQUENCE "{seq}" TO {APP}')

    # Verify: a GRANT that could not be applied only warns, so prove the end state instead of trusting it.
    for table, privileges in TABLES.items():
        for priv in ALL_TABLE_PRIVILEGES:
            has = bind.execute(sa.text("SELECT has_table_privilege(:r, :t, :p)"),
                               {"r": APP, "t": f'public."{table}"', "p": priv}).scalar()
            if has != (priv in privileges):
                raise RuntimeError(f"0010 self-check failed: {APP} {'has' if has else 'lacks'} {priv} on {table}")
    for seq in SEQUENCES:
        for priv in ("USAGE", "SELECT", "UPDATE"):
            has = bind.execute(sa.text("SELECT has_sequence_privilege(:r, :s, :p)"),
                               {"r": APP, "s": f'public."{seq}"', "p": priv}).scalar()
            if has != (priv == "USAGE"):
                raise RuntimeError(f"0010 self-check failed: {APP} {'has' if has else 'lacks'} {priv} on {seq}")


def downgrade() -> None:
    # Returns the runtime role to the restrictive default (SELECT + INSERT). Roles and ownership are not undone here.
    for table in TABLES:
        if table != "alembic_version":
            op.execute(f'REVOKE UPDATE, DELETE ON TABLE "{table}" FROM {APP}')
