"""Phase 10 part 4: restore that follows the file, and the organization backup (plan §10.1).

Revision ID: 0014
Revises: 0013
Create Date: 2026-11-30

- `journal_op.superseded_by` (String(32), nullable): the batch of the restore that superseded a
  file-place row (plan §5.5). Status `superseded` is a value of the existing `status` column.
- The `setting` key `install_id` is not a migration; it is made on first need.

The downgrade drops `superseded_by`. Rows with status `superseded` keep that word, which the
Part 3 code reads as "not a file step" only through the Part 4 code, so a downgrade leaves them
as history rows (plan §10.1).
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("journal_op") as batch:
        batch.add_column(sa.Column("superseded_by", sa.String(32), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("journal_op") as batch:
        batch.drop_column("superseded_by")
