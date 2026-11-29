"""Phase 10 part 2: migration 0012 (activity tables and columns) upgrades and downgrades on a
database that has jobs, routing folders and history. Temp SQLite file in tmp_path."""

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


def _type_len(eng, table: str, col: str) -> int | None:
    for c in sa.inspect(eng).get_columns(table):
        if c["name"] == col:
            return getattr(c["type"], "length", None)
    return None


NEW_JOB_COLS = {"title", "who", "phase", "params", "result", "reason", "current_path", "total_items",
                "done_items", "total_bytes", "done_bytes", "pos_bytes", "total_known", "seen_items",
                "rate_bps", "eta_seconds", "change_batch", "queue_pos", "can_pause", "can_stop", "seq",
                "started_at", "updated_at"}


def test_0012_upgrade_and_downgrade(tmp_path):
    from mediamaster.db import make_engine

    eng = make_engine(tmp_path / "mm.db")
    _alembic(eng, "0011")
    with eng.begin() as c:
        c.execute(sa.text("INSERT INTO job (kind, status, detail, created_at) "
                          "VALUES ('scan', 'finished', 'old scan', '2026-11-20 10:00:00')"))
        c.execute(sa.text("INSERT INTO library_root (category, path, organize_in_place, deletions_allowed, created_at) "
                          "VALUES ('movie', '/m/Movies', 1, 0, '2026-11-20 10:00:00')"))
        c.execute(sa.text("INSERT INTO journal_op (batch, op, src, dst, size, status, created_at) "
                          "VALUES ('b1', 'move', '/a', '/b', 5, 'done', '2026-11-20 10:00:00')"))
        c.execute(sa.text("INSERT INTO change_set (batch, kind, trigger, title, counts, status, created_at, backfilled) "
                          "VALUES ('b1', 'sort', 'user', 'Sorted 1 file', '{}', 'done', '2026-11-20 10:00:00', 0)"))
    _alembic(eng, "head")
    assert {"job_item", "size_total"} <= _tables(eng)
    assert NEW_JOB_COLS <= _cols(eng, "job")
    assert _type_len(eng, "job", "kind") == 24
    assert _type_len(eng, "job", "status") == 12
    with eng.begin() as c:
        # the old row survives, with defaults in the new columns
        row = c.execute(sa.text("SELECT kind, status, detail, total_known, can_pause FROM job")).one()
        assert row[0] == "scan" and row[1] == "finished" and row[2] == "old scan"
        assert row[3] in (0, False) and row[4] in (0, False)
        c.execute(sa.text("INSERT INTO job (kind, status, created_at, title, who, total_items, seq) "
                          "VALUES ('duplicates_remove', 'paused', '2026-11-29 10:00:00', 'x', 'you', 3, 1)"))
        c.execute(sa.text("INSERT INTO job_item (job_id, seq, path, size, state, bytes_done) "
                          "VALUES ((SELECT max(id) FROM job), 0, '/m/a.mkv', 9, 'pending', 0)"))
        c.execute(sa.text("INSERT INTO size_total (scope, key, files, bytes, other_files, other_bytes) "
                          "VALUES ('folder', 'lr:1', 2, 20, 0, 0)"))
        # the unique (job_id, seq) index and the cascade are in place
        try:
            c.execute(sa.text("INSERT INTO job_item (job_id, seq, path, size, state, bytes_done) "
                              "VALUES ((SELECT max(id) FROM job), 0, '/m/b.mkv', 1, 'pending', 0)"))
            raised = False
        except sa.exc.IntegrityError:
            raised = True
        assert raised
    _alembic(eng, "0011", down=True)
    assert "job_item" not in _tables(eng) and "size_total" not in _tables(eng)
    assert not (NEW_JOB_COLS & _cols(eng, "job"))
    with eng.begin() as c:
        assert c.execute(sa.text("SELECT kind, status, detail FROM job WHERE detail = 'old scan'")).one()[0:2] == ("scan", "finished")
        assert c.execute(sa.text("SELECT path FROM library_root")).scalar() == "/m/Movies"
        assert c.execute(sa.text("SELECT count(*) FROM journal_op WHERE undone_at IS NULL")).scalar() == 1
        assert c.execute(sa.text("SELECT title FROM change_set")).scalar() == "Sorted 1 file"
    _alembic(eng, "head")
    assert {"job_item", "size_total"} <= _tables(eng)
