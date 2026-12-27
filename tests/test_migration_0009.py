"""Phase 8, B3: migration 0009 backfills History from the journal and the deletion audit,
turns quarantine on, and downgrades cleanly. Runs on a temp SQLite file in tmp_path."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import sqlalchemy as sa
from alembic import command
from alembic.config import Config

MIGRATIONS = Path(__file__).resolve().parents[1] / "backend" / "mediamaster" / "migrations"


def _alembic(engine, target: str, down: bool = False) -> None:
    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS))
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        (command.downgrade if down else command.upgrade)(cfg, target)


def test_upgrade_backfills_then_downgrade_drops(tmp_path):
    from mediamaster.db import make_engine

    eng = make_engine(tmp_path / "mm.db")
    _alembic(eng, "0008")
    data = tmp_path / "data"
    movies = data / "Movies"
    movies.mkdir(parents=True)
    trashed_at = "2026-11-20"
    # A trashed copy that is still in the trash, and one whose trash copy is gone.
    still = data / ".mediamaster-trash" / trashed_at / "Movies" / "Kept (2000) copy" / "Kept (2000).mkv"
    still.parent.mkdir(parents=True)
    still.write_bytes(b"k" * 10)
    with eng.begin() as c:
        c.execute(sa.text("INSERT INTO library_root (category, path, organize_in_place, deletions_allowed, created_at) "
                          "VALUES ('movie', :p, 1, 1, '2026-11-01 00:00:00')"), {"p": str(movies)})
        rows = [
            ("b" * 32, "mkdir", "", f"{movies}/A (2001)", "done", None),
            ("b" * 32, "move", "/data/new/A.mkv", f"{movies}/A (2001)/A (2001).mkv", "done", None),
            ("b" * 32, "move", "/data/new/B.mkv", f"{movies}/B (2002)/B (2002).mkv", "failed", "nope"),
            ("dup-7-abcdefabcdef", "move", f"{movies}/K copy/K.en.srt", f"{movies}/K/K.en.srt", "done", None),
            # Older journals can lack undone_at even for a completed undo.
            ("c" * 32, "move", "/data/new/C.mkv", f"{movies}/C (2003)/C (2003).mkv", "undone", None),
        ]
        for batch, op, src, dst, status, err in rows:
            c.execute(sa.text("INSERT INTO journal_op (batch, op, src, dst, size, status, error, created_at) "
                              "VALUES (:b, :op, :s, :d, 5, :st, :e, '2026-11-20 10:00:00')"),
                      dict(b=batch, op=op, s=src, d=dst, st=status, e=err))
        audits = [  # group 7 has journal rows; group 9 does not
            (f"{movies}/Kept (2000) copy/Kept (2000).mkv", "trashed", 7, f"{trashed_at} 10:00:01"),
            (f"{movies}/Gone (2003) copy/Gone (2003).mkv", "trashed", 9, f"{trashed_at} 11:00:00"),
            (f"{movies}/Del (2004) copy/Del (2004).mkv", "deleted", 9, f"{trashed_at} 11:00:00"),
        ]
        for path, mode, gid, at in audits:
            c.execute(sa.text("INSERT INTO deletion_audit (at, path, size, hash, group_id, keeper_path, mode, kind, freed) "
                              "VALUES (:at, :p, 10, 'abc', :g, '/k', :m, 'video', 0)"),
                      dict(at=at, p=path, g=gid, m=mode))
        c.execute(sa.text("INSERT INTO setting (key, value, updated_at) VALUES ('duplicate_trash', 'false', '2026-11-01')"))

    _alembic(eng, "head")
    with eng.connect() as c:
        cs = c.execute(sa.text("SELECT batch, kind, trigger, title, counts, status, backfilled, reverted_at "
                               "FROM change_set ORDER BY id")).mappings().all()
        ops = c.execute(sa.text("SELECT batch, op, src, dst, status, hash FROM journal_op ORDER BY id")).mappings().all()
        trash_setting, updated_at = c.execute(sa.text(
            "SELECT value, updated_at FROM setting WHERE key='duplicate_trash'")).one()
    by_batch = {r["batch"]: r for r in cs}
    assert set(by_batch) == {"b" * 32, "c" * 32, "dup-7-abcdefabcdef", "dup-9-backfill"}
    for stamp in (by_batch["c" * 32]["reverted_at"], updated_at):
        parsed = datetime.fromisoformat(stamp)
        assert parsed.tzinfo == UTC
        assert stamp == parsed.isoformat(" ")
    assert all(r["backfilled"] for r in cs)
    sort = by_batch["b" * 32]
    assert sort["kind"] == "sort" and sort["status"] == "partial"
    n = json.loads(sort["counts"])
    assert n["moved"] == 1 and n["failed"] == 1 and n["folders_made"] == 1
    assert by_batch["dup-7-abcdefabcdef"]["kind"] == "duplicates"
    assert by_batch["dup-9-backfill"]["kind"] == "duplicates"
    added = [o for o in ops if o["op"] in ("quarantine", "delete")]
    kept = next(o for o in added if "Kept" in o["src"])
    assert kept["op"] == "quarantine" and kept["dst"] == str(still) and kept["batch"] == "dup-7-abcdefabcdef"
    gone = next(o for o in added if "Gone" in o["src"])
    assert gone["op"] == "delete" and gone["dst"] == "" and gone["batch"] == "dup-9-backfill"
    assert next(o for o in added if "Del (2004)" in o["src"])["op"] == "delete"
    assert all(o["hash"] == "abc" for o in added)
    assert json.loads(by_batch["dup-7-abcdefabcdef"]["counts"])["quarantined"] == 1
    assert trash_setting == "true"

    _alembic(eng, "0008", down=True)
    with eng.connect() as c:
        tables = set(sa.inspect(c).get_table_names())
        assert "change_set" not in tables
        cols = {col["name"] for col in sa.inspect(c).get_columns("journal_op")}
        assert "hash" not in cols and "undoes" not in cols
        left = c.execute(sa.text("SELECT op FROM journal_op ORDER BY id")).scalars().all()
    assert left == ["mkdir", "move", "move", "move", "move"]
    _alembic(eng, "head")  # and up again
    eng.dispose()
