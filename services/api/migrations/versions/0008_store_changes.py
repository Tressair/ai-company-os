"""store_changes: proposed TRESSAIR store changes and the gates' decisions (Milestone 7.5)

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-08
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0008'
down_revision: Union[str, None] = '0007'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'store_changes',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('source', sa.String(64), nullable=False),
        sa.Column('kind', sa.String(20), nullable=False),
        sa.Column('target', sa.String(200), nullable=False),
        sa.Column('summary', sa.Text(), nullable=False),
        sa.Column('change', sa.JSON(), nullable=False),
        sa.Column('before', sa.JSON(), nullable=True),
        sa.Column('gate', sa.String(20), nullable=False),
        sa.Column('status', sa.String(20), nullable=False),
        sa.Column('reason', sa.Text(), nullable=False),
        sa.Column('decided_by', sa.String(64), nullable=True),
        sa.Column('applied_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('error', sa.Text(), nullable=False),
    )
    op.create_index('ix_store_changes_created_at', 'store_changes', ['created_at'])
    op.create_index('ix_store_changes_kind', 'store_changes', ['kind'])
    op.create_index('ix_store_changes_status', 'store_changes', ['status'])


def downgrade() -> None:
    op.drop_index('ix_store_changes_status', 'store_changes')
    op.drop_index('ix_store_changes_kind', 'store_changes')
    op.drop_index('ix_store_changes_created_at', 'store_changes')
    op.drop_table('store_changes')
