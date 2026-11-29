"""evaluation_authorizations: explicit, auditable "usable for Early Access evaluation only" decisions

Revision ID: 0014_evaluation_authorizations
Revises: 0013_auth_and_usage
Create Date: 2026-11-28 09:30:00.000000

Additive: one new table; NO existing table, constraint or trigger is touched, so the production governance rules
(document approval, usage permission, constitution approval) are unchanged.

An evaluation authorization says "an administrator explicitly allowed THIS public-sample document / THIS proposed
constitution to be used for Early Access evaluation drafts". It never changes approval_status, usage_permission or the
constitution status, and the database only accepts it for evaluation scopes (product:eval-*), so the official corporate
scope can never be authorized this way.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0014_evaluation_authorizations"
down_revision: Union[str, None] = "0013_auth_and_usage"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

APP = "evolutyz_app"


def upgrade() -> None:
    op.create_table(
        "evaluation_authorizations",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("scope_key", sa.String(100), nullable=False),
        sa.Column("subject_type", sa.String(20), nullable=False),
        sa.Column("subject_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("authorized_by", sa.String(254), nullable=False),
        sa.Column("note", sa.Text, nullable=False),
        sa.Column("authorized_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_by", sa.String(254), nullable=True),
        sa.CheckConstraint("subject_type IN ('DOCUMENT', 'CONSTITUTION')", name="ck_eval_auth_subject_type"),
        sa.CheckConstraint("scope_key LIKE 'product:eval-%'", name="ck_eval_auth_scope_is_evaluation"),
        sa.CheckConstraint("length(btrim(note)) > 0", name="ck_eval_auth_note"),
        sa.CheckConstraint("revoked_at IS NULL OR revoked_by IS NOT NULL", name="ck_eval_auth_revoke_recorded"),
    )
    op.create_index("ux_eval_auth_open_subject", "evaluation_authorizations", ["subject_type", "subject_id"], unique=True,
                    postgresql_where=sa.text("revoked_at IS NULL"))
    op.create_index("ix_eval_auth_scope", "evaluation_authorizations", ["scope_key", "subject_type"])
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON TABLE evaluation_authorizations TO {APP}")


def downgrade() -> None:
    op.drop_table("evaluation_authorizations")
