"""Phase 8: History (change_set), journal hash / undoes, backfill, quarantine on

Revision ID: 0009
Revises: 0008
Create Date: 2026-11-29

Backfill (never revertible, labelled "Recorded before history existed"):
- one change_set per existing journal_op batch: `dup-…` is a duplicates change, anything
  else a sort;
- one more change_set (batch `dup-<group>-backfill`) per deletion_audit group with no
  journal rows;
- one journal row per past deletion: `quarantine` when the trashed file is still in the
  trash at the path the old trash mode used (X, or X.1, X.1.2 … when a name was taken that
  day, as the pre-Phase-8 `_trash_target` named them), each file claimed by one row only;
  otherwise `delete`.
Quarantine (setting duplicate_trash) is switched on for existing installs.
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None

OLD_OPS = ("move", "copy", "hardlink", "symlink", "mkdir", "rmdir", "nfo")
TRASH_DIR = ".mediamaster-trash"


def _counts(rows) -> dict:
    n = dict(moved=0, copied=0, linked=0, quarantined=0, deleted=0, restored=0, folders_made=0,
             folders_removed=0, failed=0)
    key = {"move": "moved", "copy": "copied", "hardlink": "linked", "symlink": "linked",
           "quarantine": "quarantined", "delete": "deleted", "restore": "restored",
           "mkdir": "folders_made", "rmdir": "folders_removed"}
    for r in rows:
        if r["status"] == "failed":
            n["failed"] += 1
        elif r["op"] in key and r["status"] in ("done", "undone", "undoing"):
            n[key[r["op"]]] += 1
    return n


def _status(rows) -> str:
    failed = sum(1 for r in rows if r["status"] == "failed")
    ok = sum(1 for r in rows if r["status"] != "failed")
    if failed and ok:
        return "partial"
    return "failed" if failed else "done"


def _plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def _trash_path(path: str, roots: list[str], day: str) -> str | None:
    best = None
    for r in roots:
        if path.startswith(r.rstrip("/") + "/") and (best is None or len(r) > len(best)):
            best = r
    if best is None:
        return None
    parent = os.path.dirname(best.rstrip("/"))
    return os.path.join(parent, TRASH_DIR, day, os.path.relpath(path, parent))


def _trash_candidates(base: str, limit: int = 64):
    """The names the pre-Phase-8 executor tried in turn (`_trash_target`): X, then
    stem.1.suffix, then (from that name) stem.1.2.suffix, and so on."""
    t = base
    yield t
    for n in range(1, limit):
        d, name = os.path.split(t)
        stem, suffix = os.path.splitext(name)
        t = os.path.join(d, f"{stem}.{n}{suffix}")
        yield t


def _claim(base: str, size, claimed: set[str]) -> str | None:
    """The trash file for this deletion: the first unclaimed one of the same size, else the
    first unclaimed one (in the order the old executor named them); None when none is left."""
    free = [t for t in _trash_candidates(base) if t not in claimed and os.path.lexists(t)]
    if not free:
        return None
    pick = free[0]
    if size is not None:
        for t in free:
            try:
                if os.path.islink(t) or os.path.getsize(t) == size:
                    pick = t
                    break
            except OSError:
                continue
    claimed.add(pick)
    return pick


def upgrade() -> None:
    with op.batch_alter_table("journal_op") as b:
        b.add_column(sa.Column("hash", sa.String(64), nullable=True))
        b.add_column(sa.Column("undoes", sa.Integer, nullable=True))
    op.create_index("ix_journal_op_undoes", "journal_op", ["undoes"])
    op.create_table(
        "change_set",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("batch", sa.String(32), nullable=False, unique=True),
        sa.Column("kind", sa.String(12), nullable=False),
        sa.Column("trigger", sa.String(12), nullable=False),
        sa.Column("title", sa.Text, nullable=False),
        sa.Column("counts", sa.Text, nullable=False, server_default="{}"),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reverted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reverted_by", sa.Integer, sa.ForeignKey("change_set.id", ondelete="SET NULL"),
                  nullable=True),
        sa.Column("backfilled", sa.Boolean, nullable=False, server_default=sa.false()),
    )
    op.create_index("ix_change_set_created_at", "change_set", ["created_at"])
    _backfill(op.get_bind())


def _sqlite_now() -> str:
    # Match the old sqlite3 adapter for untyped SQL binds, including the UTC offset.
    return datetime.now(UTC).isoformat(" ")


def _backfill(conn) -> None:
    roots = [r[0] for r in conn.execute(sa.text("SELECT path FROM library_root"))]
    # Past deletions become journal rows: in the group's existing dup- batch, else in a new one.
    audits = conn.execute(sa.text(
        "SELECT id, at, path, size, hash, group_id, mode FROM deletion_audit ORDER BY id")).mappings().all()
    claimed: set[str] = set()
    for a in audits:
        gid = a["group_id"]
        batch = conn.execute(sa.text(
            "SELECT batch FROM journal_op WHERE batch LIKE :p ORDER BY id DESC LIMIT 1"),
            {"p": f"dup-{gid if gid is not None else 'none'}-%"}).scalar()
        if batch is None:
            batch = f"dup-{gid if gid is not None else 'none'}-backfill"
        at = str(a["at"] or "")
        day = at[:10]
        dst = ""
        kind = "delete"
        if a["mode"] == "trashed" and day:
            base = _trash_path(a["path"], roots, day)
            t = _claim(base, a["size"], claimed) if base is not None else None
            if t is not None:
                kind, dst = "quarantine", t
        fid = conn.execute(sa.text("SELECT id FROM media_file WHERE path = :p"), {"p": a["path"]}).scalar()
        conn.execute(sa.text(
            "INSERT INTO journal_op (batch, media_file_id, op, src, dst, size, status, created_at, hash) "
            "VALUES (:b, :f, :op, :s, :d, :size, 'done', :at, :h)"),
            dict(b=batch, f=fid, op=kind, s=a["path"], d=dst, size=a["size"], at=a["at"], h=a["hash"] or None))
    # One change per batch.
    batches = [r[0] for r in conn.execute(sa.text(
        "SELECT batch FROM journal_op GROUP BY batch ORDER BY MIN(id)"))]
    for batch in batches:
        rows = conn.execute(sa.text(
            "SELECT op, status, media_file_id, created_at, undone_at FROM journal_op WHERE batch = :b"),
            {"b": batch}).mappings().all()
        n = _counts(rows)
        if batch.startswith("dup-"):
            kind = "duplicates"
            gone = n["quarantined"] + n["deleted"]
            title = f"Removed {_plural(gone, 'duplicate copy', 'duplicate copies')}"
        else:
            kind = "sort"
            files = sum(1 for r in rows if r["op"] in ("move", "copy", "hardlink", "symlink")
                        and r["status"] != "failed")
            title = f"Sorted {_plural(files, 'file', 'files')}"
        file_ops = [r for r in rows if r["op"] in ("move", "copy", "hardlink", "symlink", "quarantine")
                    and r["status"] != "failed"]
        reverted = None
        if file_ops and all(r["status"] == "undone" for r in file_ops):
            reverted = max((r["undone_at"] for r in file_ops if r["undone_at"]), default=None) or \
                _sqlite_now()
        created = min((r["created_at"] for r in rows if r["created_at"]), default=None)
        finished = max((r["created_at"] for r in rows if r["created_at"]), default=None)
        conn.execute(sa.text(
            "INSERT INTO change_set (batch, kind, trigger, title, counts, status, created_at, finished_at, "
            "reverted_at, backfilled) VALUES (:b, :k, 'user', :t, :c, :s, :ca, :fa, :ra, 1)"),
            dict(b=batch, k=kind, t=title, c=json.dumps(n), s=_status(rows), ca=created, fa=finished,
                 ra=reverted))
    # Quarantine is on from now on (C1), for existing installs too.
    exists = conn.execute(sa.text("SELECT 1 FROM setting WHERE key = 'duplicate_trash'")).scalar()
    now = _sqlite_now()
    if exists:
        conn.execute(sa.text("UPDATE setting SET value = 'true', updated_at = :n WHERE key = 'duplicate_trash'"),
                     {"n": now})
    else:
        conn.execute(sa.text("INSERT INTO setting (key, value, updated_at) VALUES ('duplicate_trash', 'true', :n)"),
                     {"n": now})


def downgrade() -> None:
    conn = op.get_bind()
    marks = ", ".join(f"'{o}'" for o in OLD_OPS)
    conn.execute(sa.text(f"DELETE FROM journal_op WHERE op NOT IN ({marks}) OR undoes IS NOT NULL"))
    op.drop_index("ix_change_set_created_at", "change_set")
    op.drop_table("change_set")
    op.drop_index("ix_journal_op_undoes", "journal_op")
    with op.batch_alter_table("journal_op") as b:
        b.drop_column("undoes")
        b.drop_column("hash")
