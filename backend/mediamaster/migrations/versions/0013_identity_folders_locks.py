"""Phase 10 part 3: file identity, folder roles and locks (plan §10.1, §5.1, §5.2, §7, §8.1).

Revision ID: 0013
Revises: 0012
Create Date: 2026-11-30

- `media_file.uid` (32 hex, unique) and `media_file.parent_uid` (a sidecar's video). Every existing
  row gets a uuid4 hex, row by row; no folder is walked.
- `journal_op`: `uid` (40 characters: `orig-` plus 32 hex), `dev`, `inode`, `fingerprint`, and the
  indexes `(uid, id)` and `(op, id)`. Legacy rows keep NULL here (no bulk backfill, plan §5.7).
- `lock`: the file and folder locks.
- `library_root.origin` (`folders` or `routing`) and `new_titles`. The routing destinations (the
  paths in the `routing_rules` setting) are `routing` with new_titles false. Of the other folders,
  the lowest id per category is new_titles true.

The downgrade drops the new columns and table. Uids are lost on downgrade (plan §10.1).
"""

from __future__ import annotations

import json
import uuid

import sqlalchemy as sa
from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def _routing_paths(conn) -> set[str]:
    row = conn.execute(sa.text("SELECT value FROM setting WHERE key = 'routing_rules'")).first()
    if row is None:
        return set()
    try:
        rules = json.loads(row[0]) or []
    except (TypeError, ValueError):
        return set()
    return {r.get("path") for r in rules if isinstance(r, dict) and r.get("path")}


def upgrade() -> None:
    with op.batch_alter_table("media_file") as batch:
        batch.add_column(sa.Column("uid", sa.String(32), nullable=True))
        batch.add_column(sa.Column("parent_uid", sa.String(32), nullable=True))
    conn = op.get_bind()
    ids = [r[0] for r in conn.execute(sa.text("SELECT id FROM media_file ORDER BY id"))]
    upd = sa.text("UPDATE media_file SET uid = :uid WHERE id = :id")
    for mid in ids:
        conn.execute(upd, {"uid": uuid.uuid4().hex, "id": mid})
    with op.batch_alter_table("media_file") as batch:
        batch.alter_column("uid", existing_type=sa.String(32), nullable=False)
        batch.create_unique_constraint("uq_media_file_uid", ["uid"])
        batch.create_index("ix_media_file_parent_uid", ["parent_uid"])

    with op.batch_alter_table("journal_op") as batch:
        batch.add_column(sa.Column("uid", sa.String(40), nullable=True))
        batch.add_column(sa.Column("dev", sa.Integer, nullable=True))
        batch.add_column(sa.Column("inode", sa.Integer, nullable=True))
        batch.add_column(sa.Column("fingerprint", sa.String(64), nullable=True))
    op.create_index("ix_journal_op_uid_id", "journal_op", ["uid", "id"])
    op.create_index("ix_journal_op_op_id", "journal_op", ["op", "id"])

    op.create_table(
        "lock",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("path", sa.Text, nullable=False, unique=True),
        sa.Column("kind", sa.String(6), nullable=False),
        sa.Column("dev", sa.Integer, nullable=True),
        sa.Column("inode", sa.Integer, nullable=True),
        sa.Column("uid", sa.String(32), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_lock_dev_inode", "lock", ["dev", "inode"])

    with op.batch_alter_table("library_root") as batch:
        batch.add_column(sa.Column("origin", sa.String(10), nullable=False, server_default="folders"))
        batch.add_column(sa.Column("new_titles", sa.Boolean, nullable=False, server_default=sa.false()))
    routing = _routing_paths(conn)
    rows = conn.execute(sa.text("SELECT id, category, path FROM library_root ORDER BY id")).all()
    first_seen: set[str] = set()
    for rid, cat, path in rows:
        if path in routing:
            origin, new_titles = "routing", False
        else:
            origin = "folders"
            new_titles = cat not in first_seen
            first_seen.add(cat)
        conn.execute(sa.text("UPDATE library_root SET origin = :o, new_titles = :n WHERE id = :id"),
                     {"o": origin, "n": bool(new_titles), "id": rid})


def downgrade() -> None:
    with op.batch_alter_table("library_root") as batch:
        batch.drop_column("new_titles")
        batch.drop_column("origin")
    op.drop_index("ix_lock_dev_inode", table_name="lock")
    op.drop_table("lock")
    op.drop_index("ix_journal_op_op_id", table_name="journal_op")
    op.drop_index("ix_journal_op_uid_id", table_name="journal_op")
    with op.batch_alter_table("journal_op") as batch:
        batch.drop_column("fingerprint")
        batch.drop_column("inode")
        batch.drop_column("dev")
        batch.drop_column("uid")
    with op.batch_alter_table("media_file") as batch:
        batch.drop_index("ix_media_file_parent_uid")
        batch.drop_constraint("uq_media_file_uid", type_="unique")
        batch.drop_column("parent_uid")
        batch.drop_column("uid")
