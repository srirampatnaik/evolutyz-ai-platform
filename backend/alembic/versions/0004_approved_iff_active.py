"""brand_constitutions: tighten invariant to is_active <=> status = 'APPROVED'

Revision ID: 0004_approved_iff_active
Revises: 0003_event_sequence
Create Date: 2026-11-17 10:05:00.000000

Under the lifecycle, a version becomes APPROVED and active in one UPDATE, and is moved to
ARCHIVED and inactive in one UPDATE when superseded; no APPROVED row is ever inactive. The old
constraint (`NOT is_active OR status = 'APPROVED'`) only enforced one direction.

Adding the new constraint validates existing rows and FAILS LOUDLY if any APPROVED row is
inactive (data that the lifecycle cannot produce) rather than silently altering approved data.
Valid approved and archived rows (including prior versions) satisfy it unchanged.
"""
from typing import Sequence, Union

from alembic import op

revision: str = "0004_approved_iff_active"
down_revision: Union[str, None] = "0003_event_sequence"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.drop_constraint("ck_brand_constitutions_active_is_approved", "brand_constitutions", type_="check")
    op.create_check_constraint(
        "ck_brand_constitutions_active_iff_approved", "brand_constitutions", "is_active = (status = 'APPROVED')"
    )


def downgrade() -> None:
    op.drop_constraint("ck_brand_constitutions_active_iff_approved", "brand_constitutions", type_="check")
    op.create_check_constraint(
        "ck_brand_constitutions_active_is_approved", "brand_constitutions", "NOT is_active OR status = 'APPROVED'"
    )
