"""users, auth tokens, sessions, auth audit, auth rate events, usage events (invite-only auth + usage protection)

Revision ID: 0013_auth_and_usage
Revises: 0012_blog_generation_jobs
Create Date: 2026-11-28 09:00:00.000000

Additive: new tables only. Applied ONLY to test / scratch databases until the hosted database setup is approved.
Runtime grants (recorded in app/database/privileges.py):
  * users, auth_tokens, user_sessions, usage_events : SELECT, INSERT, UPDATE (never DELETE)
  * auth_events                                      : SELECT, INSERT (append-only audit)
  * auth_rate_events                                 : SELECT, INSERT, DELETE (sliding-window pruning)
Secrets: only SHA-256 digests of invite / reset / session tokens are stored; password hashes are Argon2id.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0013_auth_and_usage"
down_revision: Union[str, None] = "0012_blog_generation_jobs"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

APP = "evolutyz_app"


def _id() -> sa.Column:
    return sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True)


def _ts(name: str, nullable: bool = False, default: bool = True) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable,
                     server_default=sa.text("now()") if default and not nullable else None)


def upgrade() -> None:
    op.create_table(
        "users",
        _id(),
        sa.Column("email", sa.String(254), nullable=False),
        sa.Column("display_name", sa.String(120), nullable=False),
        sa.Column("password_hash", sa.Text, nullable=False),
        sa.Column("roles", postgresql.JSONB, nullable=False),
        sa.Column("is_active", sa.Boolean, nullable=False, server_default=sa.text("true")),
        sa.Column("disabled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("disabled_by", sa.String(254), nullable=True),
        sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("password_changed_at", sa.DateTime(timezone=True), nullable=True),
        _ts("created_at"), _ts("updated_at"),
        sa.CheckConstraint("email = lower(email)", name="ck_users_email_lower"),
        sa.CheckConstraint("jsonb_typeof(roles) = 'array'", name="ck_users_roles_array"),
        sa.CheckConstraint("is_active OR disabled_at IS NOT NULL", name="ck_users_disabled_recorded"),
    )
    op.create_index("ux_users_email", "users", ["email"], unique=True)

    op.create_table(
        "auth_tokens",
        _id(),
        sa.Column("purpose", sa.String(20), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("email", sa.String(254), nullable=False),
        sa.Column("display_name", sa.String(120), nullable=True),
        sa.Column("roles", postgresql.JSONB, nullable=True),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=True),
        sa.Column("created_by", sa.String(254), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_by", sa.String(254), nullable=True),
        _ts("created_at"),
        sa.CheckConstraint("purpose IN ('INVITE', 'RESET')", name="ck_auth_tokens_purpose"),
        sa.CheckConstraint("purpose <> 'INVITE' OR (roles IS NOT NULL AND jsonb_typeof(roles) = 'array')", name="ck_auth_tokens_invite_roles"),
        sa.CheckConstraint("purpose <> 'RESET' OR user_id IS NOT NULL", name="ck_auth_tokens_reset_user"),
    )
    op.create_index("ux_auth_tokens_hash", "auth_tokens", ["token_hash"], unique=True)
    # at most one OPEN invite per e-mail address (revoke the old one to re-issue)
    op.create_index("ux_auth_tokens_open_invite", "auth_tokens", ["email"], unique=True,
                    postgresql_where=sa.text("purpose = 'INVITE' AND used_at IS NULL AND revoked_at IS NULL"))
    op.create_index("ix_auth_tokens_user", "auth_tokens", ["user_id"])

    op.create_table(
        "user_sessions",
        _id(),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("created_ip", sa.String(64), nullable=True),
        sa.Column("user_agent", sa.String(200), nullable=True),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_reason", sa.String(60), nullable=True),
        _ts("created_at"),
    )
    op.create_index("ux_user_sessions_hash", "user_sessions", ["token_hash"], unique=True)
    op.create_index("ix_user_sessions_user", "user_sessions", ["user_id", "revoked_at"])

    op.create_table(
        "auth_events",
        _id(),
        sa.Column("actor", sa.String(254), nullable=True),
        sa.Column("action", sa.String(60), nullable=False),
        sa.Column("target", sa.String(254), nullable=True),
        sa.Column("detail", postgresql.JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("ip", sa.String(64), nullable=True),
        _ts("created_at"),
    )
    op.create_index("ix_auth_events_created", "auth_events", ["created_at"])

    op.create_table(
        "auth_rate_events",
        sa.Column("id", sa.BigInteger, sa.Identity(always=False), primary_key=True),
        sa.Column("bucket", sa.String(40), nullable=False),
        sa.Column("subject", sa.String(300), nullable=False),
        _ts("created_at"),
    )
    op.create_index("ix_auth_rate_events_lookup", "auth_rate_events", ["bucket", "subject", "created_at"])

    op.create_table(
        "usage_events",
        _id(),
        sa.Column("user_id", sa.String(254), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("units", sa.Integer, nullable=False, server_default=sa.text("1")),
        sa.Column("ref", sa.String(100), nullable=True),
        sa.Column("released_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("release_reason", sa.String(60), nullable=True),
        _ts("created_at"),
        sa.CheckConstraint("kind IN ('JOB', 'IMAGE_JOB', 'REWRITE', 'IMAGE_RETRY', 'DRAFT_DIRECT')", name="ck_usage_events_kind"),
        sa.CheckConstraint("units >= 1", name="ck_usage_events_units"),
    )
    op.create_index("ix_usage_events_user_kind_time", "usage_events", ["user_id", "kind", "created_at"])
    op.create_index("ix_usage_events_kind_time", "usage_events", ["kind", "created_at"])

    for table, privs in (("users", "SELECT, INSERT, UPDATE"), ("auth_tokens", "SELECT, INSERT, UPDATE"),
                         ("user_sessions", "SELECT, INSERT, UPDATE"), ("usage_events", "SELECT, INSERT, UPDATE"),
                         ("auth_events", "SELECT, INSERT"), ("auth_rate_events", "SELECT, INSERT, DELETE")):
        op.execute(f"GRANT {privs} ON TABLE {table} TO {APP}")


def downgrade() -> None:
    for t in ("usage_events", "auth_rate_events", "auth_events", "user_sessions", "auth_tokens", "users"):
        op.drop_table(t)
