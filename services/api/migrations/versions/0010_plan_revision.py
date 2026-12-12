"""Founder-to-Execution Bridge: plans have a revision, and Start approves one revision once

`tasks.plan_revision` counts the founder's plan edits (1 = as the Director planned it).
`approvals.dedupe_key` is unique when set, so the same decision (for example "start revision 3 of
request 12") can be recorded only once, even when two Start calls race.

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-12
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0010'
down_revision: Union[str, None] = '0009'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("tasks") as batch:
        batch.add_column(sa.Column("plan_revision", sa.Integer(), nullable=False, server_default="1"))
    with op.batch_alter_table("approvals") as batch:
        batch.add_column(sa.Column("dedupe_key", sa.String(length=120), nullable=True))
        batch.create_unique_constraint("uq_approvals_dedupe_key", ["dedupe_key"])


def downgrade() -> None:
    with op.batch_alter_table("approvals") as batch:
        batch.drop_constraint("uq_approvals_dedupe_key", type_="unique")
        batch.drop_column("dedupe_key")
    with op.batch_alter_table("tasks") as batch:
        batch.drop_column("plan_revision")
