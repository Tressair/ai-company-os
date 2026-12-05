"""brain hardening: content hash per knowledge doc (sync), claim-level labels per chunk

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-05
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0005'
down_revision: Union[str, None] = '0004'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('knowledge_docs', schema=None) as b:
        b.add_column(sa.Column('content_hash', sa.String(64), nullable=True))
    op.create_index('ix_knowledge_docs_content_hash', 'knowledge_docs', ['content_hash'])
    with op.batch_alter_table('knowledge_chunks', schema=None) as b:
        b.add_column(sa.Column('claims', sa.JSON(), nullable=True))
    # Existing rows keep content_hash = NULL: the next brain-sync / load-docs fills it in without
    # embedding anything again (the text itself is compared first). Existing chunks have claims = NULL
    # until `uv run python -m app.cli reindex` reads the inline markers again (local, no API cost).


def downgrade() -> None:
    with op.batch_alter_table('knowledge_chunks', schema=None) as b:
        b.drop_column('claims')
    op.drop_index('ix_knowledge_docs_content_hash', table_name='knowledge_docs')
    with op.batch_alter_table('knowledge_docs', schema=None) as b:
        b.drop_column('content_hash')
