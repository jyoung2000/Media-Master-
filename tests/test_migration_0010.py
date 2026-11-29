"""Phase 9: migration 0010 adds compress_jobs, compress_candidates and journal_op.unit, and
downgrades cleanly; rows in other tables survive both ways. Temp SQLite file in tmp_path."""

from __future__ import annotations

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


def _tables(eng) -> set[str]:
    return set(sa.inspect(eng).get_table_names())


def _cols(eng, table: str) -> set[str]:
    return {c["name"] for c in sa.inspect(eng).get_columns(table)}


def test_upgrade_creates_tables_and_column_downgrade_drops_them(tmp_path):
    from mediamaster.db import make_engine

    eng = make_engine(tmp_path / "mm.db")
    _alembic(eng, "0009")
    with eng.begin() as c:
        c.execute(sa.text("INSERT INTO journal_op (batch, op, src, dst, size, status, created_at) "
                          "VALUES ('b1', 'move', '/a', '/b', 5, 'done', '2026-11-20 10:00:00')"))
        c.execute(sa.text("INSERT INTO change_set (batch, kind, trigger, title, counts, status, created_at, backfilled) "
                          "VALUES ('b1', 'sort', 'user', 'Sorted 1 file', '{}', 'done', '2026-11-20 10:00:00', 0)"))
        c.execute(sa.text("INSERT INTO setting (key, value, updated_at) VALUES ('history_keep', '7', '2026-11-20')"))
    assert "compress_jobs" not in _tables(eng) and "unit" not in _cols(eng, "journal_op")
    _alembic(eng, "head")
    assert {"compress_jobs", "compress_candidates"} <= _tables(eng)
    assert "unit" in _cols(eng, "journal_op")
    assert {"id", "kind", "candidate_id", "path", "out_path", "part_path", "status", "encoder", "preset",
            "src_codec", "src_bytes", "out_bytes", "src_mtime", "fps", "progress", "eta_seconds", "created_at",
            "started_at", "finished_at", "purged_at", "error", "batch", "change_id", "op_id"} <= _cols(eng, "compress_jobs")
    assert {"id", "kind", "path", "root_id", "size", "mtime", "container", "codec", "pix_fmt", "width", "height",
            "duration", "bitrate", "verdict", "reason_code", "reason", "out_ext", "last_status", "last_size",
            "last_mtime", "last_error", "test", "scanned_at", "gone"} <= _cols(eng, "compress_candidates")
    idx = {i["name"] for i in sa.inspect(eng).get_indexes("journal_op")}
    assert "ix_journal_op_unit" in idx
    with eng.begin() as c:
        c.execute(sa.text("INSERT INTO compress_jobs (kind, candidate_id, path, out_path, status, created_at) "
                          "VALUES ('video', 1, '/m/a.mkv', '/m/a.mkv', 'done', '2026-11-29 10:00:00')"))
        c.execute(sa.text("UPDATE journal_op SET unit = 1"))
        assert c.execute(sa.text("SELECT batch, op, unit FROM journal_op")).one() == ("b1", "move", 1)
        assert c.execute(sa.text("SELECT title FROM change_set")).scalar() == "Sorted 1 file"
    _alembic(eng, "0009", down=True)
    assert "compress_jobs" not in _tables(eng) and "compress_candidates" not in _tables(eng)
    assert "unit" not in _cols(eng, "journal_op")
    with eng.connect() as c:
        assert c.execute(sa.text("SELECT batch, op, src, dst FROM journal_op")).one() == ("b1", "move", "/a", "/b")
        assert c.execute(sa.text("SELECT value FROM setting WHERE key='history_keep'")).scalar() == "7"
        assert c.execute(sa.text("SELECT count(*) FROM change_set")).scalar() == 1
