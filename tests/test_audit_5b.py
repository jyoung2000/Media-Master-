"""Fix pass 5b: tests for the defects in docs/audits/2026-11-28-phases-2-4.md.

Each test names the audit defect it covers. All metadata comes from the synthetic world
(tests/fakeworld.py) through the real scheduler; nothing touches the network.
"""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path

import pytest

from organize_util import all_plans, load_anime, make_client, run, set_folders, setup_admin, tree, say_so

HERE = Path(__file__).resolve().parent


def _make_fixtures():
    spec = importlib.util.spec_from_file_location("mf", HERE.parent / "tools" / "make_fixtures.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def world_client(config_dir, monkeypatch):
    c, world = make_client(monkeypatch)
    with c:
        setup_admin(c)
        load_anime(c)
        yield c, world


def _planned(c, tmp_path, action: str = "hardlink"):
    """Fixture tree planned (preview on) with the New files rule set to `action`."""
    _make_fixtures().build(tmp_path / "tree", video=False)
    staging, lib = tmp_path / "tree" / "staging", tmp_path / "lib"
    f = set_folders(c, lib / "Movies", lib / "TV", lib / "Anime", staging)
    if action != "hardlink":
        r = c.patch(f"/api/v1/watch-rules/{f['new_rule_id']}", json={"action_mode": action})
        assert r.status_code == 200, r.text
    r = c.post(f"/api/v1/watch-rules/{f['new_rule_id']}/scan?wait=true")
    assert r.status_code == 202, r.text
    run(c)
    plans = [p for p in all_plans(c) if p["status"] == "planned"]
    assert plans
    return staging, lib, f, plans


def _plan_for(plans, name: str) -> dict:
    return next(p for p in plans if Path(p["src"]).name == name)


class _OsProxy:
    """Stands in for the `os` module inside organize.apply (delegates everything)."""

    def __init__(self, **overrides):
        self.__dict__.update(overrides)

    def __getattr__(self, name):
        return getattr(os, name)


class _PathProxy:
    def __init__(self, **overrides):
        self.__dict__.update(overrides)

    def __getattr__(self, name):
        return getattr(os.path, name)


# --- B2 (already fixed by Phase 5) ----------------------------------------------------------


def test_b2_undo_refuses_when_the_original_is_gone(world_client, tmp_path):
    """Undo of a hard-link sort must not delete the library file when the original was removed.

    Before Phase 5, undo checked only that the library file was unchanged and unlinked it,
    leaving no copy anywhere."""
    c, _ = world_client
    staging, lib, _f, plans = _planned(c, tmp_path)
    p = _plan_for(plans, "Godzilla.1954.1080p.mkv")
    r = say_so(c, "/api/v1/plans/apply", json={"file_ids": [p["file_id"]]})
    assert r.status_code == 200 and r.json()["applied"] == 1, r.text
    dst = Path(p["dst"])
    data = dst.read_bytes()
    os.unlink(p["src"])  # the user clears the download folder
    r = say_so(c, f"/api/v1/files/{p['file_id']}/undo")
    assert r.status_code >= 400, r.text
    assert "only copy" in r.text
    assert dst.exists() and dst.read_bytes() == data  # the only copy is still there


def test_b2_undo_of_a_copy_refuses_when_the_original_is_gone(world_client, tmp_path):
    c, _ = world_client
    staging, lib, _f, plans = _planned(c, tmp_path, action="copy")
    p = _plan_for(plans, "Godzilla.2014.1080p.mkv")
    r = say_so(c, "/api/v1/plans/apply", json={"file_ids": [p["file_id"]]})
    assert r.status_code == 200 and r.json()["applied"] == 1, r.text
    os.unlink(p["src"])
    r = say_so(c, f"/api/v1/files/{p['file_id']}/undo")
    assert r.status_code >= 400, r.text
    assert Path(p["dst"]).exists()


# --- I2 (already fixed by Phase 5) ----------------------------------------------------------


def test_i2_move_across_drives_keeps_the_original(world_client, tmp_path, monkeypatch):
    """A move whose destination is on another filesystem is refused; the original stays.

    Before Phase 5 the move copied the file, compared sizes and unlinked the original
    outside the delete executor. The library is made to look like another drive by giving
    every path under it a different st_dev."""
    from mediamaster.organize import apply as apply_mod

    c, _ = world_client
    staging, lib, _f, plans = _planned(c, tmp_path, action="move")
    real_stat = os.stat

    def stat(p, *a, **k):
        st = real_stat(p, *a, **k)
        if Path(os.fspath(p)).is_relative_to(lib):
            vals = list(st)
            vals[2] = st.st_dev + 1
            return os.stat_result(vals)
        return st

    monkeypatch.setattr(apply_mod, "os", _OsProxy(stat=stat))
    p = _plan_for(plans, "Godzilla.1954.1080p.mkv")
    before = Path(p["src"]).read_bytes()
    r = say_so(c, "/api/v1/plans/apply", json={"file_ids": [p["file_id"]]})
    assert r.status_code == 200, r.text
    assert r.json()["applied"] == 0 and r.json()["failed"] == 1, r.text
    assert "another drive" in r.json()["errors"][0]
    assert Path(p["src"]).read_bytes() == before
    assert not Path(p["dst"]).exists()


# --- I3: never overwrite at apply time --------------------------------------------------------


def _drop(dst: Path, text: bytes = b"someone else's file") -> bytes:
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes(text)
    return text


@pytest.mark.parametrize("action", ["move", "hardlink", "copy", "symlink"])
def test_i3_file_dropped_at_destination_between_plan_and_apply(world_client, tmp_path, action):
    c, _ = world_client
    staging, lib, _f, plans = _planned(c, tmp_path, action=action)
    p = _plan_for(plans, "Godzilla.1954.1080p.mkv")
    src, dst = Path(p["src"]), Path(p["dst"])
    original = src.read_bytes()
    dropped = _drop(dst)
    r = say_so(c, "/api/v1/plans/apply", json={"file_ids": [p["file_id"]]})
    assert r.status_code == 200, r.text
    assert r.json()["applied"] == 0, r.text
    assert dst.read_bytes() == dropped and not dst.is_symlink()  # untouched
    assert src.read_bytes() == original  # the original stays where it was
    # Both files are kept for duplicate review: the sorted-to-be file shows Duplicate.
    f = c.get(f"/api/v1/files/{p['file_id']}").json()
    assert f["status"] == "duplicate", f
    j = c.get("/api/v1/journal?limit=50").json()["items"]
    assert not any(x["status"] == "pending" for x in j), j


def test_i3_rename_itself_never_replaces_a_file(world_client, tmp_path, monkeypatch):
    """The race: a file appears after the exists-check, right before the move.

    The `lexists` look is made blind, so only the move itself can refuse to replace."""
    from mediamaster.organize import apply as apply_mod

    c, _ = world_client
    staging, lib, _f, plans = _planned(c, tmp_path, action="move")
    p = _plan_for(plans, "Godzilla.1954.1080p.mkv")
    src, dst = Path(p["src"]), Path(p["dst"])
    original = src.read_bytes()
    dropped = _drop(dst)
    monkeypatch.setattr(apply_mod, "os", _OsProxy(path=_PathProxy(lexists=lambda _p: False)))
    r = say_so(c, "/api/v1/plans/apply", json={"file_ids": [p["file_id"]]})
    assert r.status_code == 200, r.text
    assert r.json()["applied"] == 0, r.text
    assert dst.read_bytes() == dropped
    assert src.read_bytes() == original


def test_i3_link_fallback_never_replaces_a_file(world_client, tmp_path, monkeypatch):
    """Where renameat2(RENAME_NOREPLACE) is not available, the move is link + drop old name."""
    from mediamaster.organize import apply as apply_mod

    c, _ = world_client
    monkeypatch.setattr(apply_mod, "_renameat2", None)
    staging, lib, _f, plans = _planned(c, tmp_path, action="move")
    p = _plan_for(plans, "Godzilla.1954.1080p.mkv")
    src, dst = Path(p["src"]), Path(p["dst"])
    dropped = _drop(dst)
    monkeypatch.setattr(apply_mod, "os", _OsProxy(path=_PathProxy(lexists=lambda _p: False)))
    r = say_so(c, "/api/v1/plans/apply", json={"file_ids": [p["file_id"]]})
    assert r.json()["applied"] == 0, r.text
    assert dst.read_bytes() == dropped and src.exists()
    monkeypatch.undo()
    monkeypatch.setattr(apply_mod, "_renameat2", None)
    # Without the dropped file the fallback move works and keeps one inode.
    p2 = _plan_for(plans, "Godzilla.2014.1080p.mkv")
    ino = os.stat(p2["src"]).st_ino
    r = say_so(c, "/api/v1/plans/apply", json={"file_ids": [p2["file_id"]]})
    assert r.json()["applied"] == 1, r.text
    assert not Path(p2["src"]).exists() and os.stat(p2["dst"]).st_ino == ino
    assert os.stat(p2["dst"]).st_nlink == 1


def test_i3_move_and_undo_round_trip(world_client, tmp_path):
    c, _ = world_client
    staging, lib, _f, plans = _planned(c, tmp_path, action="move")
    p = _plan_for(plans, "Godzilla.1954.1080p.mkv")
    ino = os.stat(p["src"]).st_ino
    r = say_so(c, "/api/v1/plans/apply", json={"file_ids": [p["file_id"]]})
    assert r.json()["applied"] == 1, r.text
    assert os.stat(p["dst"]).st_ino == ino and not Path(p["src"]).exists()
    r = say_so(c, f"/api/v1/files/{p['file_id']}/undo")
    assert r.status_code == 200, r.text
    assert os.stat(p["src"]).st_ino == ino and not Path(p["dst"]).exists()


def test_i3_undo_never_replaces_a_file_at_the_old_place(world_client, tmp_path, monkeypatch):
    from mediamaster.organize import apply as apply_mod

    c, _ = world_client
    staging, lib, _f, plans = _planned(c, tmp_path, action="move")
    p = _plan_for(plans, "Godzilla.1954.1080p.mkv")
    r = say_so(c, "/api/v1/plans/apply", json={"file_ids": [p["file_id"]]})
    assert r.json()["applied"] == 1, r.text
    dropped = _drop(Path(p["src"]), b"new download with the same name")
    monkeypatch.setattr(apply_mod, "os", _OsProxy(path=_PathProxy(lexists=lambda _p: False)))
    r = say_so(c, f"/api/v1/files/{p['file_id']}/undo")
    assert r.status_code >= 400, r.text
    assert Path(p["src"]).read_bytes() == dropped and Path(p["dst"]).exists()


# --- I1: hard-linked / copied files count in the library folders ---------------------------------


def test_i1_library_folders_count_hard_linked_sorts(world_client, tmp_path):
    c, _ = world_client
    staging, lib, f, plans = _planned(c, tmp_path)
    r = say_so(c, "/api/v1/plans/apply", json={})
    assert r.status_code == 200 and r.json()["failed"] == 0, r.text
    n = r.json()["applied"]
    expect = {k: sum(1 for p in plans if Path(p["dst"]).is_relative_to(lib / d))
              for k, d in (("movie", "Movies"), ("tv", "TV"), ("anime", "Anime"))}
    assert all(v > 0 for v in expect.values()), expect

    def check():
        s = c.get("/api/v1/summary").json()
        folders = {x["key"]: x for x in s["folders"]}
        for k, v in expect.items():
            assert folders[k]["total"] == v and folders[k]["sorted"] == v, (k, folders[k])
        assert folders["new"]["total"] >= n  # the originals still sit in New files
        assert s["sorted"] == n and s["left"] == 0, s
        view = c.get("/api/v1/browse/folder", params={"path": str(lib / "Movies"), "view": "all"}).json()
        names = {x["name"]: x for x in view["folders"]}
        assert names["Godzilla (1954)"]["count"] == 1 and names["Godzilla (1954)"]["sorted"] == 1
        inner = c.get("/api/v1/browse/folder",
                      params={"path": str(lib / "Movies" / "Godzilla (1954)"), "view": "all"}).json()
        assert [x["name"] for x in inner["files"]["items"]] == ["Godzilla (1954).mkv"]
        assert inner["files"]["items"][0]["status"] == "sorted"
        # Staging's own folder view still lists the original.
        sv = c.get("/api/v1/browse/folder", params={"path": str(staging / "movies"), "view": "all"}).json()
        assert "Godzilla.1954.1080p.mkv" in [x["name"] for x in sv["files"]["items"]]

    check()
    # Library scans (tidy in place) find the links; stability makes them wait first.
    for lib_row in f["libraries"]:
        c.patch(f"/api/v1/watch-rules/{lib_row['scan_rule_id']}", json={"stability_seconds": 3600})
        r = c.post(f"/api/v1/libraries/{lib_row['id']}/scan?wait=true")
        assert r.status_code == 200, r.text
    check()  # still waiting for stability: the links are not counted twice or as left to sort
    for lib_row in f["libraries"]:
        c.patch(f"/api/v1/watch-rules/{lib_row['scan_rule_id']}", json={"stability_seconds": 0})
        c.post(f"/api/v1/libraries/{lib_row['id']}/scan?wait=true")
    run(c)
    check()
    assert tree(staging)  # nothing moved


# --- minor defects ------------------------------------------------------------------------


def test_m3_undo_checks_roots_before_making_folders(world_client, tmp_path):
    """Sorted by move from a watched folder that is then removed: Undo refuses before it
    makes the old folder again, and leaves the journal as it was."""
    c, _ = world_client
    staging, lib, f, plans = _planned(c, tmp_path, action="move")
    p = next(x for x in plans if "Some.Film.2015" in x["src"])
    r = say_so(c, "/api/v1/plans/apply", json={"file_ids": [p["file_id"]]})
    assert r.json()["applied"] == 1, r.text
    old_folder = Path(p["src"]).parent
    assert not old_folder.exists()  # the move left it empty and it was removed
    assert c.delete(f"/api/v1/watch-rules/{f['new_rule_id']}").status_code == 204
    r = say_so(c, f"/api/v1/files/{p['file_id']}/undo")
    assert r.status_code == 409, r.text
    assert "outside your folders" in r.text
    assert not old_folder.exists()  # nothing made before the refusal
    assert Path(p["dst"]).exists()
    j = c.get("/api/v1/journal?limit=50").json()["items"]
    assert all(x["status"] in ("done", "failed") for x in j), j


def test_m3_undo_journals_each_step_before_it_runs(world_client, tmp_path, monkeypatch):
    from mediamaster.organize import apply as apply_mod

    c, _ = world_client
    staging, lib, _f, plans = _planned(c, tmp_path, action="move")
    p = _plan_for(plans, "Godzilla.1954.1080p.mkv")
    assert say_so(c, "/api/v1/plans/apply", json={"file_ids": [p["file_id"]]}).json()["applied"] == 1
    seen = []
    real = apply_mod._undo_step

    def spy(j, src, dst, allowed):
        from mediamaster.db import new_session
        from mediamaster.models import JournalOp

        with new_session() as db:  # another connection: only committed rows are visible
            seen.append((j.op, db.get(JournalOp, j.id).status))
        return real(j, src, dst, allowed)

    monkeypatch.setattr(apply_mod, "_undo_step", spy)
    assert say_so(c, f"/api/v1/files/{p['file_id']}/undo").status_code == 200
    assert seen and all(st == "undoing" for _op, st in seen), seen


def test_m4_no_probe_or_frames_for_a_file_outside_the_folders(world_client, tmp_path, monkeypatch):
    from mediamaster import media

    c, _ = world_client
    calls = []

    async def probe(path):
        calls.append(path)
        return {"has_video": True, "duration": 10.0}

    async def frame(*a, **k):
        calls.append(a)
        return None

    monkeypatch.setattr(media, "probe", probe)
    monkeypatch.setattr(media, "frame", frame)
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (outside / "Secret.Film.2001.mkv").write_bytes(b"x" * 2048)
    staging, lib = tmp_path / "new", tmp_path / "lib"
    staging.mkdir()
    os.symlink(outside / "Secret.Film.2001.mkv", staging / "Secret.Film.2001.mkv")
    (staging / "Inside.Film.2002.mkv").write_bytes(b"y" * 2048)
    f = set_folders(c, lib / "Movies", lib / "TV", lib / "Anime", staging)
    c.post(f"/api/v1/watch-rules/{f['new_rule_id']}/scan?wait=true")
    files = {Path(x["path"]).name: x["id"] for x in c.get("/api/v1/files?limit=50").json()["items"]}
    assert "Secret.Film.2001.mkv" in files, files
    assert c.get(f"/api/v1/files/{files['Secret.Film.2001.mkv']}/thumb").status_code == 404
    assert c.get(f"/api/v1/files/{files['Secret.Film.2001.mkv']}/frames/0").status_code == 404
    assert calls == []
    c.get(f"/api/v1/files/{files['Inside.Film.2002.mkv']}/thumb")
    assert calls  # a file inside the folders is probed as before


def test_m8_sample_reason_in_plain_words(world_client, tmp_path):
    c, _ = world_client
    _planned(c, tmp_path)
    items = c.get("/api/v1/browse/files?view=problems&limit=50").json()["items"]
    ncop = next(i for i in items if "NCOP" in i["name"])
    assert ncop["sub"] == "This looks like a sample or an extra, so it was left alone."


def test_m9_unrelated_files_get_their_own_question(world_client, tmp_path):
    c, _ = world_client
    _planned(c, tmp_path)
    review = c.get("/api/v1/review").json()["items"]
    junk = [r for r in review if r["title"] == "junk"]
    assert len(junk) == 2, review
    assert all(r["files"] == 1 for r in junk), junk
    # Files that share a real series name still form one question.
    title = [r for r in review if r.get("title") == "Title"]
    assert len(title) == 1 and title[0]["files"] == 3, review


def test_m10_mapping_paths_from_spec(world_client):
    c, _ = world_client
    r = c.get("/api/v1/mapping/status")
    assert r.status_code == 200, r.text
    assert r.json()["ready"] is True and r.json()["entries"] > 0
    assert r.json() == c.get("/api/v1/sources/local/datasets").json()


def test_m1_change_match_on_a_sorted_file(world_client, tmp_path):
    """The Sorted pane's Change match puts the file back, then sends the new choice; the
    file waits (held) under the new title instead of moving on its own."""
    c, _ = world_client
    staging, lib, _f, plans = _planned(c, tmp_path)
    p = _plan_for(plans, "Godzilla.1954.1080p.mkv")
    assert say_so(c, "/api/v1/plans/apply", json={"file_ids": [p["file_id"]]}).json()["applied"] == 1
    d = c.get(f"/api/v1/files/{p['file_id']}").json()
    assert d["status"] == "sorted" and d["can_undo"] is True
    cand = d["group"]["candidates"][0]
    # Choosing without the undo is refused, so the UI must undo first.
    assert c.post(f"/api/v1/files/{p['file_id']}/choose",
                  json={"source": cand["source"], "ext_id": cand["ext_id"]}).status_code == 409
    assert say_so(c, f"/api/v1/files/{p['file_id']}/undo").status_code == 200
    r = c.post(f"/api/v1/files/{p['file_id']}/choose", json={"source": cand["source"], "ext_id": cand["ext_id"]})
    assert r.status_code == 200 and r.json()["matched"] >= 1, r.text
    d = c.get(f"/api/v1/files/{p['file_id']}").json()
    assert d["status"] == "ready" and d["plan"]["status"] == "held", d["plan"]
    assert not Path(p["dst"]).exists()
