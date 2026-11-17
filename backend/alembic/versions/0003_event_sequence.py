"""brand_constitution_events: deterministic ordering via a database sequence

Revision ID: 0003_event_sequence
Revises: 0002_brand_constitution
Create Date: 2026-11-17 10:00:00.000000

created_at uses now(), which is constant within a transaction, so events written together can
tie. `seq` is a sequence-generated BIGINT giving a total, monotonic order. Existing rows are
backfilled in (created_at, id) order so history is preserved.
"""
from typing import Sequence, Union

from alembic import op

revision: str = "0003_event_sequence"
down_revision: Union[str, None] = "0002_brand_constitution"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

SEQ = "brand_constitution_events_seq_seq"


def upgrade() -> None:
    op.execute(f"CREATE SEQUENCE {SEQ}")
    op.execute("ALTER TABLE brand_constitution_events ADD COLUMN seq BIGINT")
    op.execute(
        """
        UPDATE brand_constitution_events e
        SET seq = r.rn
        FROM (
            SELECT id, row_number() OVER (ORDER BY created_at, id) AS rn
            FROM brand_constitution_events
        ) r
        WHERE e.id = r.id
        """
    )
    op.execute(f"SELECT setval('{SEQ}', COALESCE((SELECT MAX(seq) FROM brand_constitution_events), 0) + 1, false)")
    op.execute(f"ALTER TABLE brand_constitution_events ALTER COLUMN seq SET DEFAULT nextval('{SEQ}')")
    op.execute("ALTER TABLE brand_constitution_events ALTER COLUMN seq SET NOT NULL")
    op.execute(f"ALTER SEQUENCE {SEQ} OWNED BY brand_constitution_events.seq")
    op.execute("CREATE UNIQUE INDEX uq_brand_constitution_events_seq ON brand_constitution_events (seq)")
    op.execute("DROP INDEX ix_brand_constitution_events_constitution")
    op.execute(
        "CREATE INDEX ix_brand_constitution_events_constitution ON brand_constitution_events (constitution_id, seq)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX ix_brand_constitution_events_constitution")
    op.execute(
        "CREATE INDEX ix_brand_constitution_events_constitution ON brand_constitution_events (constitution_id, created_at)"
    )
    op.execute("DROP INDEX uq_brand_constitution_events_seq")
    op.execute("ALTER TABLE brand_constitution_events DROP COLUMN seq")  # also drops the owned sequence
