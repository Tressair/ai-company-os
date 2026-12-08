"""TRESSAIR connection is read and write (founder rule 2026-12-08: no read-only setups)

Data only: the seeded `tressair` project description and the seeded `n8n` integration mode still said
"read-only" on databases seeded before this change. Rows someone edited by hand are left alone.

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-08
"""
import json
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0009'
down_revision: Union[str, None] = '0008'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

OLD_DESC = "Existing AI-run business on n8n Cloud. Connected read-only; its own rules apply."
NEW_DESC = "Existing AI-run business on n8n Cloud. Connected with read and write access; its own rules apply."


def _mode(old: str, new: str) -> None:
    bind = op.get_bind()
    for row_id, config in bind.execute(sa.text("SELECT id, config FROM integrations WHERE name = 'n8n'")).all():
        cfg = json.loads(config) if isinstance(config, str) else dict(config or {})
        if cfg.get("mode") == old:
            cfg["mode"] = new
            bind.execute(sa.text("UPDATE integrations SET config = :c WHERE id = :i").bindparams(
                sa.bindparam("c", type_=sa.JSON)), {"c": cfg, "i": row_id})


def upgrade() -> None:
    op.get_bind().execute(sa.text("UPDATE projects SET description = :new WHERE key = 'tressair' AND description = :old"),
                          {"new": NEW_DESC, "old": OLD_DESC})
    _mode("read-only", "read-write")


def downgrade() -> None:
    op.get_bind().execute(sa.text("UPDATE projects SET description = :old WHERE key = 'tressair' AND description = :new"),
                          {"new": NEW_DESC, "old": OLD_DESC})
    _mode("read-write", "read-only")
