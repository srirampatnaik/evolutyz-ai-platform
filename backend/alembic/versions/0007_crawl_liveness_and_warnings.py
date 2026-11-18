"""crawl_liveness_and_warnings: crawl-job heartbeat/lease/events and ingestion-job warnings

Revision ID: 0007_crawl_liveness_and_warnings
Revises: 0006_public_web_ingestion
Create Date: 2026-11-19 10:00:00.000000

Additive and backward compatible (existing rows get defaults):
  crawl_jobs.heartbeat_at   last liveness signal from the worker holding the lease
  crawl_jobs.lease_token    fencing token; cleared on recovery so a zombie worker cannot overwrite state
  crawl_jobs.max_attempts   cap on executions (claims), including recoveries and manual retries
  crawl_jobs.events         append-only JSONB log of recovery / retry events
  ingestion_jobs.warnings   non-fatal diagnostics on a job that still completed
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0007_crawl_liveness_and_warnings"
down_revision: Union[str, None] = "0006_public_web_ingestion"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("crawl_jobs", sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("crawl_jobs", sa.Column("lease_token", sa.String(36), nullable=True))
    op.add_column("crawl_jobs", sa.Column("max_attempts", sa.Integer, nullable=False, server_default=sa.text("3")))
    op.add_column("crawl_jobs", sa.Column("events", postgresql.JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")))
    op.create_check_constraint("ck_crawl_jobs_attempts", "crawl_jobs", "attempts >= 0 AND max_attempts >= 1")
    op.add_column("ingestion_jobs", sa.Column("warnings", postgresql.JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")))


def downgrade() -> None:
    op.drop_column("ingestion_jobs", "warnings")
    op.drop_constraint("ck_crawl_jobs_attempts", "crawl_jobs", type_="check")
    for col in ("events", "max_attempts", "lease_token", "heartbeat_at"):
        op.drop_column("crawl_jobs", col)
