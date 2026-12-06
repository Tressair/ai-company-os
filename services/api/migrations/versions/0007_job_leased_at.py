"""jobs.leased_at: when the current lease began, so the health check can spot a job held too long

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-06
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0007'
down_revision: Union[str, None] = '0006'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # One nullable column: existing rows are not touched. A job leased before this migration has no
    # leased_at and is not checked until its next claim.
    op.add_column('jobs', sa.Column('leased_at', sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column('jobs', 'leased_at')
