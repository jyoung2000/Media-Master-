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


def _scan(c, folder_rule_id: int) -> None:
    """Scan one folder rule and every library folder's rule (each library folder reconciles too)."""
    r = c.post(f"/api/v1/watch-rules/{folder_rule_id}/scan?wait=true")
    assert r.status_code == 202, r.text
    for lib in c.get("/api/v1/libraries").json()["libraries"]:
        r = c.post(f"/api/v1/watch-rules/{lib['scan_rule_id']}/scan?wait=true")
        assert r.status_code == 202, r.text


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
    _scan(c, f["new_rule_id"])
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
