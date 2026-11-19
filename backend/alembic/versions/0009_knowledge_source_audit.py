"""knowledge_source_audit: append-only audit events for security-relevant source changes

Revision ID: 0009_knowledge_source_audit
Revises: 0008_knowledge_governance
Create Date: 2026-11-21 10:00:00.000000

Additive. Creates ``knowledge_source_events`` (no existing rows are touched, nothing is backfilled):
  * actor, timestamp, previous config, new config and a mandatory review comment per CRAWL_CONFIG_UPDATED event
  * ``seq`` comes from a database sequence, so event order is deterministic (created_at can tie in a transaction)
  * a BEFORE UPDATE OR DELETE trigger makes the table append-only
  * the FK to knowledge_sources is RESTRICT: a source with audit history cannot be deleted
TRUNCATE is deliberately not guarded (tests need it); production roles must not hold TRUNCATE on this table.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0009_knowledge_source_audit"
down_revision: Union[str, None] = "0008_knowledge_governance"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

SEQ = "knowledge_source_events_seq_seq"
GUARD_FN = "knowledge_source_events_append_only"
TRIGGER = "trg_knowledge_source_events_append_only"


def upgrade() -> None:
    op.execute(f"CREATE SEQUENCE {SEQ}")
    op.create_table(
        "knowledge_source_events",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("seq", sa.BigInteger, nullable=False, server_default=sa.text(f"nextval('{SEQ}')")),
        sa.Column("source_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("event_type", sa.String(40), nullable=False),
        sa.Column("actor_id", sa.String(100), nullable=False),
        sa.Column("previous_config", postgresql.JSONB, nullable=True),
        sa.Column("new_config", postgresql.JSONB, nullable=True),
        sa.Column("comment", sa.Text, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.ForeignKeyConstraint(["source_id"], ["knowledge_sources.id"], ondelete="RESTRICT"),
        sa.CheckConstraint("event_type IN ('CRAWL_CONFIG_UPDATED')", name="ck_knowledge_source_events_type"),
        sa.CheckConstraint(
            "event_type <> 'CRAWL_CONFIG_UPDATED' OR (comment IS NOT NULL AND length(btrim(comment)) > 0 "
            "AND new_config IS NOT NULL)",
            name="ck_knowledge_source_events_config_complete"),
    )
    op.execute(f"ALTER SEQUENCE {SEQ} OWNED BY knowledge_source_events.seq")
    op.create_index("ix_knowledge_source_events_source", "knowledge_source_events", ["source_id", "seq"])
    op.create_index("uq_knowledge_source_events_seq", "knowledge_source_events", ["seq"], unique=True)
    op.execute(f"""
CREATE OR REPLACE FUNCTION {GUARD_FN}() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'knowledge_source_events is append-only: % is not permitted', TG_OP;
END;
$$ LANGUAGE plpgsql;
""")
    op.execute(f"CREATE TRIGGER {TRIGGER} BEFORE UPDATE OR DELETE ON knowledge_source_events "
               f"FOR EACH ROW EXECUTE FUNCTION {GUARD_FN}();")


def downgrade() -> None:
    n = op.get_bind().execute(sa.text("SELECT count(*) FROM knowledge_source_events")).scalar()
    if n:
        raise RuntimeError(
            f"Refusing to downgrade 0009: {n} source audit event(s) exist. The audit trail is append-only; "
            "export it and remove it deliberately (TRUNCATE) before downgrading.")
    op.execute(f"DROP TRIGGER IF EXISTS {TRIGGER} ON knowledge_source_events")
    op.execute(f"DROP FUNCTION IF EXISTS {GUARD_FN}()")
    op.drop_index("uq_knowledge_source_events_seq", table_name="knowledge_source_events")
    op.drop_index("ix_knowledge_source_events_source", table_name="knowledge_source_events")
    op.drop_table("knowledge_source_events")
    op.execute(f"DROP SEQUENCE IF EXISTS {SEQ}")
