"""Phase 10 part 4, fix pass F: the scan's start time, the lock note, and an index on the file size.

Revision ID: 0015
Revises: 0014
Create Date: 2026-11-30

- `watch_rule.last_scan_started_at` (timezone-aware datetime, nullable): when the last *completed* scan of
  the folder started. A scan that was stopped or failed sets neither this nor `last_scan_at`. A restore
  counts a folder as scanned since a time only when this start time is at or after it (review 4, R4-I2).
- `lock.note` (text, nullable): the note the UI shows for a lock that was placed because the locked file
  may be one of several copies (plan §8.1, fix pass F rule 1B).
- `ix_media_file_size`: the candidates of a same-content search are chosen by size (plan §5.3 step 3,
  fix pass F). This index is a deviation from plan §10.1, recorded in session-notes.md.
- fix pass G (rule L2): `lock.may_be_of` (the uid of the locked row this lock says it may copy, nullable) and the
  table `lock_dismissed` (locked uid, copy uid): a "may be the locked file" lock the user removed is never added again.

The downgrade drops the index, the table and the columns; no row of a media file is removed.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("watch_rule") as batch:
        batch.add_column(sa.Column("last_scan_started_at", sa.DateTime(timezone=True), nullable=True))
    with op.batch_alter_table("lock") as batch:
        batch.add_column(sa.Column("note", sa.Text(), nullable=True))
        batch.add_column(sa.Column("may_be_of", sa.String(32), nullable=True))
    op.create_index("ix_media_file_size", "media_file", ["size"])
    op.create_table(
        "lock_dismissed",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("locked_uid", sa.String(32), nullable=False),
        sa.Column("copy_uid", sa.String(32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("locked_uid", "copy_uid", name="ux_lock_dismissed_pair"),
    )


def downgrade() -> None:
    op.drop_table("lock_dismissed")
    op.drop_index("ix_media_file_size", table_name="media_file")
    with op.batch_alter_table("lock") as batch:
        batch.drop_column("may_be_of")
        batch.drop_column("note")
    with op.batch_alter_table("watch_rule") as batch:
        batch.drop_column("last_scan_started_at")
