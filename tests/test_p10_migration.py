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


def test_0013_upgrade_and_downgrade(tmp_path):
    """Part 3 (0013): uids on every existing media row, folder roles from the routing rules, the
    lock table, and a downgrade that keeps history and the rows of the old shape."""
    import json as _json

    from mediamaster.db import make_engine

    eng = make_engine(tmp_path / "mm13.db")
    _alembic(eng, "0012")
    ts = "2026-11-20 10:00:00"
    with eng.begin() as c:
        c.execute(sa.text("INSERT INTO library_root (category, path, organize_in_place, deletions_allowed, created_at) "
                          "VALUES ('movie', '/m/Movies', 1, 0, :t), ('movie', '/m/Movies2', 1, 0, :t), "
                          "('tv', '/m/TV', 1, 0, :t), ('movie', '/m/Routed', 0, 0, :t)"), {"t": ts})
        c.execute(sa.text("INSERT INTO setting (key, value, updated_at) VALUES ('routing_rules', :v, :t)"),
                  {"v": _json.dumps([{"path": "/m/Routed", "category": "movie"}]), "t": ts})
        for i in range(3):
            c.execute(sa.text(
                "INSERT INTO media_file (path, unit_path, unit_kind, role, dev, inode, size, mtime, state, "
                "first_seen_at, last_seen_at, updated_at) VALUES (:p, :p, 'file', 'video', 1, :i, 5, 1.0, "
                "'ready', :t, :t, :t)"), {"p": f"/m/Movies/f{i}.mkv", "i": i, "t": ts})
        c.execute(sa.text("INSERT INTO journal_op (batch, op, src, dst, status, created_at) "
                          "VALUES ('b1', 'move', '/a', '/b', 'done', :t)"), {"t": ts})
        c.execute(sa.text("INSERT INTO change_set (batch, kind, trigger, title, counts, status, created_at, backfilled) "
                          "VALUES ('b1', 'sort', 'user', 'Sorted 1 file', '{}', 'done', :t, 0)"), {"t": ts})
    _alembic(eng, "head")
    assert {"lock"} <= _tables(eng)
    assert {"uid", "parent_uid"} <= _cols(eng, "media_file")
    assert {"uid", "dev", "inode", "fingerprint"} <= _cols(eng, "journal_op")
    assert {"origin", "new_titles"} <= _cols(eng, "library_root")
    assert _type_len(eng, "journal_op", "uid") == 40
    with eng.begin() as c:
        uids = [r[0] for r in c.execute(sa.text("SELECT uid FROM media_file"))]
        assert len(uids) == 3 and all(u and len(u) == 32 for u in uids) and len(set(uids)) == 3
        roles = {r[0]: (r[1], r[2]) for r in c.execute(sa.text(
            "SELECT path, origin, new_titles FROM library_root"))}
        assert roles["/m/Movies"] == ("folders", 1)
        assert roles["/m/Movies2"] == ("folders", 0)
        assert roles["/m/TV"] == ("folders", 1)
        assert roles["/m/Routed"] == ("routing", 0)
        c.execute(sa.text("INSERT INTO lock (path, kind, created_at) VALUES ('/m/Movies/f0.mkv', 'file', :t)"),
                  {"t": ts})
        c.execute(sa.text("INSERT INTO journal_op (batch, op, src, dst, status, created_at, uid, fingerprint) "
                          "VALUES ('b2', 'move', '/c', '/d', 'done', :t, 'abc', 'ff')"), {"t": ts})
    _alembic(eng, "0012", down=True)
    assert "lock" not in _tables(eng)
    assert not ({"uid", "parent_uid"} & _cols(eng, "media_file"))
    assert not ({"uid", "dev", "inode", "fingerprint"} & _cols(eng, "journal_op"))
    assert not ({"origin", "new_titles"} & _cols(eng, "library_root"))
    with eng.begin() as c:
        assert c.execute(sa.text("SELECT count(*) FROM media_file")).scalar() == 3
        assert c.execute(sa.text("SELECT count(*) FROM journal_op")).scalar() == 2
        assert c.execute(sa.text("SELECT title FROM change_set")).scalar() == "Sorted 1 file"
        assert c.execute(sa.text("SELECT count(*) FROM library_root")).scalar() == 4
    _alembic(eng, "head")
    assert "lock" in _tables(eng) and "uid" in _cols(eng, "media_file")


def test_0014_upgrade_and_downgrade(tmp_path):
    """Part 4 (0014): journal_op.superseded_by on a database with history and compress rows; the
    downgrade drops the column and keeps every row."""
    from mediamaster.db import make_engine

    eng = make_engine(tmp_path / "mm14.db")
    _alembic(eng, "0013")
    ts = "2026-11-20 10:00:00"
    with eng.begin() as c:
        c.execute(sa.text("INSERT INTO journal_op (batch, op, src, dst, status, created_at, uid) "
                          "VALUES ('b1', 'move', '/a', '/b', 'done', :t, 'u1'), "
                          "('b2', 'quarantine', '/b', '/q', 'done', :t, 'orig-u2'), "
                          "('b3', 'swap_in', '/x.part', '/x.mkv', 'done', :t, 'u2')"), {"t": ts})
        c.execute(sa.text("INSERT INTO change_set (batch, kind, trigger, title, counts, status, created_at, backfilled) "
                          "VALUES ('b1', 'sort', 'user', 'Sorted 1 file', '{}', 'done', :t, 0), "
                          "('b3', 'compress', 'user', 'Compressed 1 file', '{}', 'done', :t, 0)"), {"t": ts})
    _alembic(eng, "head")
    assert "superseded_by" in _cols(eng, "journal_op")
    with eng.begin() as c:
        assert c.execute(sa.text("SELECT count(*) FROM journal_op WHERE superseded_by IS NULL")).scalar() == 3
        c.execute(sa.text("UPDATE journal_op SET status = 'superseded', superseded_by = 'r1' WHERE batch = 'b1'"))
    _alembic(eng, "0013", down=True)
    assert "superseded_by" not in _cols(eng, "journal_op")
    with eng.begin() as c:
        assert c.execute(sa.text("SELECT count(*) FROM journal_op")).scalar() == 3
        assert c.execute(sa.text("SELECT status FROM journal_op WHERE batch = 'b1'")).scalar() == "superseded"
        assert c.execute(sa.text("SELECT uid FROM journal_op WHERE batch = 'b2'")).scalar() == "orig-u2"
        assert c.execute(sa.text("SELECT count(*) FROM change_set WHERE kind = 'compress'")).scalar() == 1
    _alembic(eng, "head")
    assert "superseded_by" in _cols(eng, "journal_op")


def test_0015_upgrade_and_downgrade(tmp_path):
    """Fix pass F (0015): watch_rule.last_scan_started_at, lock.note and the size index, on a database with watch
    rules, locks and media rows; the downgrade drops them and keeps every row."""
    from mediamaster.db import make_engine

    eng = make_engine(tmp_path / "mm15.db")
    _alembic(eng, "0014")
    ts = "2026-11-20 10:00:00"
    with eng.begin() as c:
        c.execute(sa.text("INSERT INTO watch_rule (path, category_hint, recursive, action_mode, include_extensions, "
                          "ignore_patterns, min_size_bytes, stability_seconds, rescan_minutes, enabled, created_at, "
                          "last_scan_at) VALUES ('/w/a', 'auto', 1, 'hardlink', '[]', '[]', 0, 0, 60, 1, :t, :t)"),
                  {"t": ts})
        c.execute(sa.text("INSERT INTO lock (path, kind, created_at) VALUES ('/w/a/f.mkv', 'file', :t)"), {"t": ts})
        c.execute(sa.text("INSERT INTO media_file (uid, path, unit_path, unit_kind, role, dev, inode, size, mtime, "
                          "state, first_seen_at, last_seen_at, updated_at) VALUES ('u1', '/w/a/f.mkv', '/w/a/f.mkv', "
                          "'file', 'video', 1, 2, 700, 1.0, 'classified', :t, :t, :t)"), {"t": ts})
    _alembic(eng, "head")
    assert "last_scan_started_at" in _cols(eng, "watch_rule") and "note" in _cols(eng, "lock")
    with eng.begin() as c:
        assert c.execute(sa.text("SELECT count(*) FROM watch_rule WHERE last_scan_started_at IS NULL")).scalar() == 1
        assert c.execute(sa.text("SELECT count(*) FROM lock WHERE note IS NULL")).scalar() == 1
        names = {r[1] for r in c.execute(sa.text("PRAGMA index_list('media_file')"))}
        assert "ix_media_file_size" in names
    _alembic(eng, "0014", down=True)
    assert "last_scan_started_at" not in _cols(eng, "watch_rule") and "note" not in _cols(eng, "lock")
    with eng.begin() as c:
        assert c.execute(sa.text("SELECT count(*) FROM watch_rule")).scalar() == 1
        assert c.execute(sa.text("SELECT count(*) FROM lock")).scalar() == 1
        assert c.execute(sa.text("SELECT count(*) FROM media_file")).scalar() == 1
        names = {r[1] for r in c.execute(sa.text("PRAGMA index_list('media_file')"))}
        assert "ix_media_file_size" not in names
    _alembic(eng, "head")
    assert "last_scan_started_at" in _cols(eng, "watch_rule")
