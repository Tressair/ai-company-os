"""second brain: note labels, vault link, knowledge chunks with embeddings (pgvector)

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-05
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector

revision: str = '0004'
down_revision: Union[str, None] = '0003'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    pg = op.get_bind().dialect.name == "postgresql"
    if pg:
        op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    with op.batch_alter_table('knowledge_docs', schema=None) as b:
        b.add_column(sa.Column('kind', sa.String(30), nullable=False, server_default='note'))
        b.add_column(sa.Column('status', sa.String(20), nullable=False, server_default='assumption'))
        b.add_column(sa.Column('verified_by', sa.String(100), nullable=True))
        b.add_column(sa.Column('source_path', sa.String(500), nullable=True))
        b.create_unique_constraint('uq_knowledge_docs_source_path', ['source_path'])
    # Existing rows were written or approved by the founder (docs, founder rules): verified.
    op.execute("UPDATE knowledge_docs SET status='verified', verified_by='founder', "
               "kind = CASE WHEN title LIKE 'doc:%' THEN 'doc' ELSE 'rule' END")
    op.create_table(
        'knowledge_chunks',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('doc_id', sa.Integer(), sa.ForeignKey('knowledge_docs.id', ondelete='CASCADE'), nullable=False),
        sa.Column('idx', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('heading', sa.String(300), nullable=False, server_default=''),
        sa.Column('text', sa.Text(), nullable=False, server_default=''),
        sa.Column('embedding', Vector(384) if pg else sa.JSON(), nullable=True),
    )
    op.create_index('ix_knowledge_chunks_doc_id', 'knowledge_chunks', ['doc_id'])
    if pg:
        op.execute("CREATE INDEX ix_knowledge_chunks_embedding ON knowledge_chunks "
                   "USING hnsw (embedding vector_cosine_ops)")


def downgrade() -> None:
    op.drop_table('knowledge_chunks')
    with op.batch_alter_table('knowledge_docs', schema=None) as b:
        b.drop_constraint('uq_knowledge_docs_source_path', type_='unique')
        b.drop_column('source_path')
        b.drop_column('verified_by')
        b.drop_column('status')
        b.drop_column('kind')
