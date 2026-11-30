"""Phase 10 part 2: live folder sizes (plan §4, prompt §6.3). Fixtures are the e2e staging tree
(generated files) in tmp_path; the app is the real one with the synthetic metadata world."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from organize_util import empty_dirs, make_client, run, say_so, set_folders, setup_admin, tree
from test_organize_e2e import _make_fixtures


def _walk(root: Path) -> tuple[int, int]:
    files = size = 0
    for dirpath, _d, names in os.walk(root):
        for n in names:
            p = os.path.join(dirpath, n)
            if os.path.islink(p) or not os.path.isfile(p):
                continue
            files += 1
            size += os.path.getsize(p)
    return files, size


def _rows() -> dict:
    from mediamaster.db import new_session
    from mediamaster import sizes

    with new_session() as db:
        return {(r["scope"], r["key"]): r for r in sizes.snapshot(db)}


def _lr_key(path: Path) -> str:
    from mediamaster.db import new_session
    from mediamaster.models import LibraryRoot

    with new_session() as db:
        rid = next(r.id for r in db.query(LibraryRoot).all() if r.path == str(path))
    return f"lr:{rid}"


def _scan(c, folder_rule_id: int, confirm_empty: bool = False) -> None:
    """Scan one folder rule and every library folder's rule (each library folder reconciles too).
    R6-I4: a folder left empty is asked about first (409 needs_confirm); `confirm_empty` is the user's answer."""
    q = "&confirm_empty=true" if confirm_empty else ""
    r = c.post(f"/api/v1/watch-rules/{folder_rule_id}/scan?wait=true{q}")
    assert r.status_code == 202, r.text
    for lib in c.get("/api/v1/libraries").json()["libraries"]:
        r = c.post(f"/api/v1/watch-rules/{lib['scan_rule_id']}/scan?wait=true{q}")
        assert r.status_code == 202, r.text


def _scan_empty_asks_first(c) -> int:
    """The user empties library folders by hand and scans: each scan of an emptied folder asks first (409
    needs_confirm). Returns how many library scans asked."""
    asked = 0
    for lib in c.get("/api/v1/libraries").json()["libraries"]:
        r = c.post(f"/api/v1/watch-rules/{lib['scan_rule_id']}/scan?wait=true")
        if r.status_code == 409:
            assert r.json()["detail"] == "needs_confirm" and "is not there or is empty" in r.json()["question"], r.text
            asked += 1
        else:
            assert r.status_code == 202, r.text
    return asked
    return asked


def _assert_match_walk(lib_dirs: dict[str, Path]) -> None:
    rows = _rows()
    for key, folder in lib_dirs.items():
        row = rows[("folder", key)]
        f, b = _walk(folder)
        assert row["files"] + row["other_files"] == f, (key, row, f)
        assert row["bytes"] + row["other_bytes"] == b, (key, row, b)
        assert row["checked_at"] is not None


@pytest.fixture
def world_client(config_dir, monkeypatch):
    from organize_util import load_anime

    c, world = make_client(monkeypatch)
    with c:
        setup_admin(c)
        load_anime(c)
        yield c, world


def test_scripted_series_equals_fresh_walk(world_client, tmp_path):
    """Sort, undo and sort again, with a scan after each step: the incremental totals (before the
    scan) equal what the scan's walk reconciles them to, and both equal a fresh walk of each folder,
    to the byte. Quarantine has no folder of its own in this series (it has its own test)."""
    c, _world = world_client
    mf = _make_fixtures()
    mf.build(tmp_path / "tree", video=False)
    staging, lib = tmp_path / "tree" / "staging", tmp_path / "lib"
    f = set_folders(c, lib / "Movies", lib / "TV", lib / "Anime", staging)
    lib_dirs = {_lr_key(lib / "Movies"): lib / "Movies", _lr_key(lib / "TV"): lib / "TV",
                _lr_key(lib / "Anime"): lib / "Anime", f"wr:{f['new_rule_id']}": staging}
    _scan(c, f["new_rule_id"])
    run(c)
    _scan(c, f["new_rule_id"])
    _assert_match_walk(lib_dirs)

    # sort: the hook moves the totals before any scan; the scan agrees with them
    before_hook = _rows()
    r = say_so(c, "/api/v1/plans/apply", json={})
    assert r.status_code == 200 and r.json()["failed"] == 0, r.text
    hook = {k: (v["files"], v["bytes"]) for k, v in _rows().items() if k[0] == "folder"}
    assert hook != {k: (v["files"], v["bytes"]) for k, v in before_hook.items() if k[0] == "folder"}
    _scan(c, f["new_rule_id"])
    reconciled = {k: (v["files"], v["bytes"]) for k, v in _rows().items() if k[0] == "folder"}
    for k, v in hook.items():
        if k[1] in lib_dirs:
            assert reconciled[k] == v, (k, v, reconciled[k])
    _assert_match_walk(lib_dirs)

    # undo the batch: the library is empty again and every total follows
    j = c.get("/api/v1/journal?limit=1").json()["items"][0]
    r = say_so(c, f"/api/v1/journal/{j['id']}/undo?whole_batch=true")
    assert r.status_code == 200 and r.json()["errors"] == [], r.text
    assert tree(lib) == [] and empty_dirs(lib) == ["Anime", "Movies", "TV"]
    hook = {k: (v["files"], v["bytes"]) for k, v in _rows().items() if k[0] == "folder"}
    # fix pass I (R7-I2): the app's own undo removed the copies and marked their rows gone, so the emptied folder holds
    # no live row and nothing is asked. The 409 is only for a folder something outside the app emptied (tests of fix H).
    assert _scan_empty_asks_first(c) == 0
    _scan(c, f["new_rule_id"])  # the totals follow
    for k, v in hook.items():
        assert {kk: (vv["files"], vv["bytes"]) for kk, vv in _rows().items()}[k] == v
    _assert_match_walk(lib_dirs)
    assert _rows()[("library", "movie")]["files"] == 0

    # the same batch again: totals are right after the second sort too
    r = say_so(c, "/api/v1/plans/apply", json={})
    assert r.status_code == 200 and r.json()["failed"] == 0, r.text
    _scan(c, f["new_rule_id"])
    _assert_match_walk(lib_dirs)
    total = _rows()[("all", "")]
    assert total["files"] == sum(_rows()[("folder", k)]["files"] for k in lib_dirs if k.startswith("lr:")) + \
        _rows()[("folder", f"wr:{f['new_rule_id']}")]["files"]


def test_behind_the_back_wrong_until_scan(world_client, tmp_path):
    c, _world = world_client
    mf = _make_fixtures()
    mf.build(tmp_path / "tree", video=False)
    staging, lib = tmp_path / "tree" / "staging", tmp_path / "lib"
    f = set_folders(c, lib / "Movies", lib / "TV", lib / "Anime", staging)
    _scan(c, f["new_rule_id"])
    run(c)
    r = say_so(c, "/api/v1/plans/apply", json={})
    assert r.status_code == 200, r.text
    _scan(c, f["new_rule_id"])
    key = _lr_key(lib / "TV")
    # another program deletes a file in TV: the totals still count it until the next scan
    victim = next(p for p in (lib / "TV").rglob("*") if p.is_file())
    gone_size = victim.stat().st_size
    before = _rows()[("folder", key)]["bytes"]
    victim.unlink()
    assert _rows()[("folder", key)]["bytes"] == before
    _scan(c, f["new_rule_id"])
    assert _rows()[("folder", key)]["bytes"] == before - gone_size
    _assert_match_walk({key: lib / "TV"})


def test_reads_list_no_directory(world_client, tmp_path, monkeypatch):
    c, _world = world_client
    from mediamaster import sizes
    from mediamaster.db import new_session

    def boom(*_a, **_k):
        raise AssertionError("reading sizes must not list a directory")

    monkeypatch.setattr(os, "scandir", boom)
    with new_session() as db:
        rows = sizes.snapshot(db)
    assert isinstance(rows, list)
    r = c.get("/api/v1/sizes")
    assert r.status_code == 200, r.text
    assert "rows" in r.json()


def test_only_sizes_writes_size_total():
    """Only sizes.py (and the model and the migration that create the table) name size_total."""
    root = Path(__file__).resolve().parents[1] / "backend" / "mediamaster"
    allowed = {root / "sizes.py", root / "models.py", root / "migrations" / "versions" / "0012_activity.py"}
    offenders = []
    for p in root.rglob("*.py"):
        if p in allowed:
            continue
        text = p.read_text(encoding="utf-8")
        if "size_total" in text or "SizeTotal" in text:
            offenders.append(str(p.relative_to(root)))
    assert offenders == []


def test_compress_rows_move_the_totals(config_dir, tmp_path):
    """Phase 9's compress rows (quarantine, aside, swap_in, rollback, restore, swap_out) change the
    totals exactly as the files move, each when its row becomes done, and the startup recount agrees
    with the running totals."""
    from mediamaster.db import dispose_db, init_db, new_session
    from mediamaster.models import JournalOp, LibraryRoot, MediaFile
    from mediamaster import sizes
    from p10_fixtures import make_file

    init_db(tmp_path / "c.db")
    try:
        lib = tmp_path / "lib" / "Movies"
        trash = tmp_path / "data" / ".mediamaster-trash" / "2026-11-29"
        with new_session() as db:
            root = LibraryRoot(category="movie", path=str(lib), organize_in_place=True, deletions_allowed=False)
            db.add(root)
            db.commit()
            key = f"lr:{root.id}"
            orig = make_file(lib / "a.mkv", 4000, seed=1)
            part = make_file(lib / "a.mkv.part", 1500, seed=2)
            st = os.stat(orig)
            db.add(MediaFile(path=str(orig), unit_path=str(orig), unit_kind="file", role="video", dev=st.st_dev,
                             inode=st.st_ino, size=st.st_size, mtime=st.st_mtime, state="applied",
                             first_seen_at=sizes._now()))
            db.commit()
            sizes.reconcile_folder(db, str(lib))  # the scan: the original is tracked after it
            db.commit()
            assert _row(db, key)["bytes"] == 4000
            # the original is set aside in quarantine (quarantine row done)
            target = trash / "a.mkv"
            trash.mkdir(parents=True)
            q = JournalOp(batch="b", op="quarantine", src=str(orig), dst=str(target), size=4000, status="pending",
                          created_at=sizes._now())
            db.add(q)
            db.commit()
            os.rename(orig, target)
            q.status = "done"
            db.commit()
            assert sizes.snapshot(db) and _row(db, key)["bytes"] == 0
            assert _q(db)["bytes"] == 4000
            # the compressed part is renamed into place (swap_in)
            s = JournalOp(batch="b", op="swap_in", src=str(part), dst=str(orig), size=1500, status="pending",
                          created_at=sizes._now())
            db.add(s)
            db.commit()
            os.rename(part, orig)
            s.status = "done"
            db.commit()
            assert _row(db, key)["bytes"] == 1500 and _row(db, key)["files"] == 1
            # Restore original: the compressed file leaves the folder, the original comes back
            aside = trash / "a.mkv.mm-aside"
            a = JournalOp(batch="b", op="aside", src=str(orig), dst=str(aside), size=1500, status="pending",
                          created_at=sizes._now())
            db.add(a)
            db.commit()
            os.rename(orig, aside)
            a.status = "done"
            db.commit()
            assert _row(db, key)["bytes"] == 0 and _q(db)["bytes"] == 4000 + 1500
            r = JournalOp(batch="b", op="rollback", src=str(target), dst=str(orig), size=4000, status="pending",
                          created_at=sizes._now())
            db.add(r)
            db.commit()
            os.rename(target, orig)
            r.status = "done"
            q.status = "undone"
            db.commit()
            assert _row(db, key)["bytes"] == 4000 and _q(db)["bytes"] == 1500
            sw = JournalOp(batch="b", op="swap_out", src=str(aside), dst="", size=1500, status="pending",
                           created_at=sizes._now())
            db.add(sw)
            db.commit()
            os.remove(aside)
            sw.status = "done"
            db.commit()
            assert _q(db)["bytes"] == 0
            # the startup recount reads the same figures from the journal
            sizes.recount_quarantine(db)
            db.commit()
            assert _q(db)["bytes"] == 0 and _q(db)["files"] == 0
    finally:
        dispose_db()


def _row(db, key):
    from mediamaster import sizes

    rows = {(r["scope"], r["key"]): r for r in sizes.snapshot(db)}
    return rows[("folder", key)]


def _q(db):
    from mediamaster import sizes

    return {(r["scope"], r["key"]): r for r in sizes.snapshot(db)}[("quarantine", "")]
