"""passwordless private access links + minimal feedback notes

Revision ID: 0015_access_links_and_feedback
Revises: 0014_evaluation_authorizations
Create Date: 2026-11-29 09:00:00.000000

* auth_tokens gains two purposes: LINK_INVITE (new user, no password, roles fixed by the administrator) and ACCESS (a new
  single-use private link for an existing user). Same table, same hashing, expiry, single use and revocation as invites/resets.
* feedback_notes: one small table so reviewers can flag missing or wrong information ("this is not correct") without a feedback system.
Additive: existing rows stay valid. Runtime grants are recorded in app/database/privileges.py.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0015_access_links_and_feedback"
down_revision: Union[str, None] = "0014_evaluation_authorizations"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None
APP = "evolutyz_app"


def upgrade() -> None:
    op.drop_constraint("ck_auth_tokens_purpose", "auth_tokens", type_="check")
    op.create_check_constraint("ck_auth_tokens_purpose", "auth_tokens", "purpose IN ('INVITE', 'RESET', 'LINK_INVITE', 'ACCESS')")
    op.drop_constraint("ck_auth_tokens_invite_roles", "auth_tokens", type_="check")
    op.create_check_constraint("ck_auth_tokens_invite_roles", "auth_tokens",
                               "purpose NOT IN ('INVITE', 'LINK_INVITE') OR (roles IS NOT NULL AND jsonb_typeof(roles) = 'array')")
    op.drop_constraint("ck_auth_tokens_reset_user", "auth_tokens", type_="check")
    op.create_check_constraint("ck_auth_tokens_reset_user", "auth_tokens", "purpose NOT IN ('RESET', 'ACCESS') OR user_id IS NOT NULL")
    op.drop_index("ux_auth_tokens_open_invite", table_name="auth_tokens")
    op.create_index("ux_auth_tokens_open_invite", "auth_tokens", ["email"], unique=True,
                    postgresql_where=sa.text("purpose IN ('INVITE', 'LINK_INVITE') AND used_at IS NULL AND revoked_at IS NULL"))

    op.create_table(
        "feedback_notes",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("user_id", sa.String(254), nullable=False),
        sa.Column("context", sa.String(120), nullable=True),
        sa.Column("page", sa.String(200), nullable=True),
        sa.Column("message", sa.Text, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.CheckConstraint("length(btrim(message)) BETWEEN 3 AND 2000", name="ck_feedback_message_length"),
    )
    op.create_index("ix_feedback_created", "feedback_notes", ["created_at"])
    op.execute(f"GRANT SELECT, INSERT ON TABLE feedback_notes TO {APP}")


def downgrade() -> None:
    op.drop_table("feedback_notes")
    op.execute("DELETE FROM auth_tokens WHERE purpose IN ('LINK_INVITE', 'ACCESS')")
    op.drop_index("ux_auth_tokens_open_invite", table_name="auth_tokens")
    op.create_index("ux_auth_tokens_open_invite", "auth_tokens", ["email"], unique=True,
                    postgresql_where=sa.text("purpose = 'INVITE' AND used_at IS NULL AND revoked_at IS NULL"))
    op.drop_constraint("ck_auth_tokens_reset_user", "auth_tokens", type_="check")
    op.create_check_constraint("ck_auth_tokens_reset_user", "auth_tokens", "purpose <> 'RESET' OR user_id IS NOT NULL")
    op.drop_constraint("ck_auth_tokens_invite_roles", "auth_tokens", type_="check")
    op.create_check_constraint("ck_auth_tokens_invite_roles", "auth_tokens", "purpose <> 'INVITE' OR (roles IS NOT NULL AND jsonb_typeof(roles) = 'array')")
    op.drop_constraint("ck_auth_tokens_purpose", "auth_tokens", type_="check")
    op.create_check_constraint("ck_auth_tokens_purpose", "auth_tokens", "purpose IN ('INVITE', 'RESET')")
