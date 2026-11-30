"""Phase 10 part 3: rename (plan §8.2). One file, its sidecars, a case-only rename through the hidden
name, a folder rename, the refusals (name rules, clash, extension, locks). Generated files under
tmp_path only (Linux)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from sqlalchemy import select

from p10_fixtures import make_file

from mediamaster.db import dispose_db, init_db, new_session
from mediamaster.filemgr import rename as RN
from mediamaster.filemgr.identity import identity_for
from mediamaster.filemgr.locks import is_locked, set_file_lock, set_folder_lock
from mediamaster.history import Change
from mediamaster.models import JournalOp, LibraryRoot, Lock, MediaFile, new_uid
from mediamaster.organize import apply as A


@pytest.fixture
def db(tmp_path):
    init_db(tmp_path / "config" / "rename.db")
    yield new_session
    dispose_db()


@pytest.fixture
def lib(tmp_path, db):
    root = tmp_path / "lib" / "Movies"
    root.mkdir(parents=True)
    with db() as s:
        s.add(LibraryRoot(category="movie", path=str(root)))
        s.commit()
    return root


def _mf(s, path: Path, role: str = "video", parent: MediaFile | None = None) -> MediaFile:
    st = os.lstat(path)
    m = MediaFile(path=str(path), unit_path=str(path), unit_kind="file", role=role,
                  parent_id=parent.id if parent else None, dev=st.st_dev, inode=st.st_ino,
                  size=st.st_size, mtime=st.st_mtime, state="planned")
    s.add(m)
    s.commit()
    return m


def _rename(db, mid: int, name: str, **kw) -> str:
    with db() as s:
        m = s.get(MediaFile, mid)
        plan = RN.plan_one(s, m, name, **kw)
        ch = Change(s, "b-" + new_uid()[:8], "rename", "user", "t")
        RN.apply_pair(ch, m.id, *plan.pairs[0][:2], plan.pairs[0][2])
        for src, dst, size in plan.pairs[1:]:
            RN.apply_pair(ch, None, src, dst, size)
        return plan.new_name


def test_file_and_folder_rename(db, lib):
    movie = make_file(lib / "Old Name (2001)" / "Old Name (2001).mkv", 5000, 1)
    with db() as s:
        m = _mf(s, movie)
        mid = m.id
    new = _rename(db, mid, "New Name (2001).mkv")
    assert new == "New Name (2001).mkv"
    assert (movie.parent / new).is_file() and not movie.exists()
    with db() as s:
        assert s.get(MediaFile, mid).path == str(movie.parent / new)

    # the folder rename: a movedir journal row, every media row below it moved
    folder = movie.parent
    with db() as s:
        plan = RN.plan_folder(s, str(folder), "Renamed Folder")
        assert [(st.op, st.src, st.dst) for st in plan.steps] == [("movedir", str(folder), str(folder.parent / "Renamed Folder"))]
        ch = Change(s, "f-" + new_uid()[:8], "rename", "user", "t")
        RN.apply_folder(ch, folder, folder.parent / "Renamed Folder")
    assert (lib / "Renamed Folder" / new).is_file()
    with db() as s:
        assert s.get(MediaFile, mid).path == str(lib / "Renamed Folder" / new)


def test_sidecars_follow(db, lib):
    movie = make_file(lib / "Film" / "Film.mkv", 3000, 2)
    sub = make_file(lib / "Film" / "Film.en.srt", 120, 3)
    with db() as s:
        v = _mf(s, movie)
        _mf(s, sub, role="sidecar", parent=v)
        vid = v.id
    _rename(db, vid, "Film Two.mkv")
    assert (lib / "Film" / "Film Two.mkv").is_file()
    assert (lib / "Film" / "Film Two.en.srt").is_file()
    assert not sub.exists()


def test_forbidden_names_refused():
    for bad in ["a/b.mkv", "a\\b.mkv", "a:b.mkv", "a*.mkv", "a?.mkv", 'a".mkv', "a<.mkv", "a>.mkv", "a|.mkv"]:
        with pytest.raises(RN.RenameError):
            RN.check_name(bad)
    for bad in ["", ".", "..", "name ", "name.", "bell\x07.mkv"]:
        with pytest.raises(RN.RenameError):
            RN.check_name(bad)
    with pytest.raises(RN.RenameError):
        RN.check_name("x" * 256)
    assert RN.check_name("  Fine Name.mkv\n") == "  Fine Name.mkv"


def test_case_insensitive_clash_refused_but_self_allowed(db, lib):
    a = make_file(lib / "Film" / "Alpha.mkv", 100, 4)
    make_file(lib / "Film" / "Beta.mkv", 100, 5)
    with db() as s:
        m = _mf(s, a)
        with pytest.raises(RN.RenameError) as exc:
            RN.plan_one(s, m, "BETA.mkv")
        assert "There is already a file called Beta.mkv." in str(exc.value)
        assert RN.plan_one(s, m, "alpha.mkv").new_name == "alpha.mkv"


def test_case_only_rename_two_steps(db, lib):
    f = make_file(lib / "Film" / "film.mkv", 100, 6)
    with db() as s:
        m = _mf(s, f)
        mid = m.id
    _rename(db, mid, "Film.mkv")
    assert (lib / "Film" / "Film.mkv").is_file()
    with db() as s:
        rows = s.scalars(select(JournalOp).where(JournalOp.media_file_id == mid, JournalOp.op == "move")
                         .order_by(JournalOp.id)).all()
        assert len(rows) == 2 and all(r.status == "done" for r in rows)
        assert rows[0].dst.endswith(".film.mkv" + RN.HIDDEN_SUFFIX)
        assert rows[0].uid == rows[1].uid


def test_nothing_overwritten(db, lib):
    a = make_file(lib / "Film" / "A.mkv", 100, 7)
    b = make_file(lib / "Film" / "B.mkv", 200, 8)
    before = b.read_bytes()
    with db() as s:
        m = _mf(s, a)
        _mf(s, b)
        ch = Change(s, "n-" + new_uid()[:8], "rename", "user", "t")
        with pytest.raises(RN.RenameError):
            RN.apply_pair(ch, m.id, a, b, 100)
    assert b.read_bytes() == before and a.exists()


def test_journal_row_before_rename(db, lib, monkeypatch):
    f = make_file(lib / "Film" / "One.mkv", 100, 9)
    seen = {}
    real = A.rename_noreplace

    def spy(src, dst):
        with db() as s:
            seen["rows"] = [(r.status, r.uid) for r in s.scalars(select(JournalOp).where(JournalOp.op == "move"))]
        return real(src, dst)

    monkeypatch.setattr(A, "rename_noreplace", spy)
    with db() as s:
        m = _mf(s, f)
        mid = m.id
        uid = m.uid
    _rename(db, mid, "Two.mkv")
    assert seen["rows"] == [("pending", uid)]


def test_extension_change_needs_confirmation(db, lib):
    f = make_file(lib / "Film" / "Clip.mkv", 100, 10)
    with db() as s:
        m = _mf(s, f)
        with pytest.raises(RN.RenameError) as exc:
            RN.plan_one(s, m, "Clip.mp4")
        assert "Change the extension" in str(exc.value) and exc.value.status == 409
        assert RN.plan_one(s, m, "Clip.mp4", confirm_extension=True).new_name == "Clip.mp4"


def test_locked_file_refused(db, lib):
    f = make_file(lib / "Film" / "Locked.mkv", 100, 11)
    with db() as s:
        m = _mf(s, f)
        set_file_lock(s, str(f), True)
        s.commit()
        with pytest.raises(RN.RenameError) as exc:
            RN.plan_one(s, m, "Other.mkv")
        assert str(exc.value) == "Locked: unlock it first."
    assert f.exists()


def test_folder_rename_locked_inside_refused(db, lib):
    f = make_file(lib / "Show" / "Ep 1.mkv", 100, 12)
    with db() as s:
        _mf(s, f)
        set_file_lock(s, str(f), True)
        s.commit()
        with pytest.raises(RN.RenameError) as exc:
            RN.plan_folder(s, str(f.parent), "Show Two")
        assert "Something inside this folder is locked: Ep 1.mkv" in str(exc.value)
        assert f.parent.exists()


def test_library_folder_cannot_be_renamed(db, lib):
    with db() as s:
        with pytest.raises(RN.RenameError) as exc:
            RN.plan_folder(s, str(lib), "Elsewhere")
        assert "This is one of your library folders" in str(exc.value)


def test_folder_rename_without_renameat2_refused(db, lib, monkeypatch):
    f = make_file(lib / "Show" / "Ep.mkv", 100, 13)
    with db() as s:
        _mf(s, f)
        monkeypatch.setattr(A, "_renameat2", None)
        with pytest.raises(RN.RenameError) as exc:
            RN.plan_folder(s, str(f.parent), "Show Two")
        assert "can't rename a folder safely" in str(exc.value)
    assert f.parent.exists()


def test_case_only_rename_killed_between_steps_is_finished(db, lib, monkeypatch):
    """The process stops after the first step of a case-only rename; startup recovery runs the
    second step (never overwriting) and the row and lock follow the file to its new name."""
    from mediamaster import history
    from mediamaster.filemgr.locks import set_file_lock as lock_it

    f = make_file(lib / "Film" / "clip.mkv", 100, 14)
    with db() as s:
        mid = _mf(s, f).id
        lock_it(s, str(f), True)
        s.commit()

    class Killed(BaseException):
        pass

    real = A.rename_noreplace
    calls = {"n": 0}

    def dies_on_second(src, dst):
        calls["n"] += 1
        if calls["n"] == 2:
            raise Killed()
        return real(src, dst)

    monkeypatch.setattr(A, "rename_noreplace", dies_on_second)
    with db() as s:
        m = s.get(MediaFile, mid)
        ch = Change(s, "k-" + new_uid()[:8], "rename", "user", "t")
        with pytest.raises(Killed):
            RN.apply_pair(ch, mid, f, f.with_name("Clip.mkv"), 100)
    monkeypatch.setattr(A, "rename_noreplace", real)
    assert (lib / "Film" / ".clip.mkv.mm-rename").exists()

    with db() as s:
        history.recover_interrupted(s)
    assert (lib / "Film" / "Clip.mkv").is_file()
    assert not (lib / "Film" / ".clip.mkv.mm-rename").exists()
    with db() as s:
        assert s.get(MediaFile, mid).path == str(lib / "Film" / "Clip.mkv")
        assert s.scalar(select(Lock).where(Lock.path == str(lib / "Film" / "Clip.mkv"))) is not None
        pending = s.scalars(select(JournalOp).where(JournalOp.status == "pending")).all()
        assert pending == []


def test_folder_rename_kill_recovers_rows_and_locks(db, lib, monkeypatch):
    """Killed after the folder moved and before its rows were rewritten: recovery rewrites every
    media row and lock below the old path, in the same way as a finished rename."""
    from mediamaster import history
    from mediamaster.filemgr.locks import set_file_lock as lock_it

    f = make_file(lib / "Show" / "Ep 1.mkv", 100, 15)
    with db() as s:
        mid = _mf(s, f).id
        lock_it(s, str(f), True)  # a lock set directly (the planner would refuse it)
        s.commit()

    class Killed(BaseException):
        pass

    def die(*_a, **_k):
        raise Killed()

    monkeypatch.setattr(RN, "move_rows", die)
    with db() as s:
        ch = Change(s, "fk-" + new_uid()[:8], "rename", "user", "t")
        with pytest.raises(Killed):
            RN.apply_folder(ch, f.parent, lib / "Show Two")
    monkeypatch.undo()
    assert (lib / "Show Two" / "Ep 1.mkv").is_file()
    with db() as s:
        history.recover_interrupted(s)
    new_path = str(lib / "Show Two" / "Ep 1.mkv")
    with db() as s:
        assert s.get(MediaFile, mid).path == new_path
        assert s.scalar(select(Lock).where(Lock.path == new_path)) is not None
        assert s.scalar(select(Lock).where(Lock.path == str(f))) is None
        assert s.scalars(select(JournalOp).where(JournalOp.status == "pending")).all() == []


def test_preview_mode_changes_nothing(client, admin, tmp_path):
    """Preview mode (plan §8, prompt §C): a rename preview of a file and of a folder moves nothing, writes no
    row and journals nothing. (The delete's preview is in test_p10_delete.py; the check line names both.)"""
    import os as _os

    from p10_fixtures import make_file, tree_hashes

    from mediamaster.db import new_session
    from mediamaster.models import JournalOp, LibraryRoot, MediaFile, utcnow

    lib = tmp_path / "Lib"
    with new_session() as s:
        s.add(LibraryRoot(category="movie", path=str(lib), organize_in_place=True, deletions_allowed=False))
        s.commit()
        p = make_file(lib / "Film 0" / "Film 0.mkv", 1000, 100)
        st = _os.lstat(p)
        m = MediaFile(path=str(p), unit_path=str(p), unit_kind="file", role="video", dev=st.st_dev,
                      inode=st.st_ino, size=st.st_size, mtime=st.st_mtime, state="applied",
                      first_seen_at=utcnow(), last_seen_at=utcnow(), updated_at=utcnow())
        s.add(m)
        s.commit()
        mid = m.id
    assert client.patch("/api/v1/settings", json={"dry_run": False}).status_code == 200
    before = tree_hashes(lib)
    r = client.post("/api/v1/items/rename", json={"id": mid, "name": "Preview.mkv", "preview": True})
    assert r.status_code == 200 and r.json()["preview"] is True, r.text
    f = client.post("/api/v1/items/rename", json={"folder": str(lib / "Film 0"), "name": "Film Zero",
                                                  "preview": True})
    assert f.status_code == 200 and f.json()["preview"] is True, f.text
    assert tree_hashes(lib) == before
    with new_session() as s:
        assert s.query(JournalOp).count() == 0


def test_sidecar_clash_refused_at_plan_time_before_the_video_moves(db, lib):
    """P3-M5: a sidecar whose new name is taken refuses the whole rename when it is planned. Before the fix
    the video was renamed and then the sidecar's move was refused, leaving the two with different stems."""
    movie = make_file(lib / "Film" / "Film.mkv", 3000, 2)
    sub = make_file(lib / "Film" / "Film.en.srt", 120, 3)
    make_file(lib / "Film" / "Film Two.en.srt", 50, 4)  # the sidecar's new name is taken
    with db() as s:
        v = _mf(s, movie)
        _mf(s, sub, role="sidecar", parent=v)
        vid = v.id
    with db() as s:
        m = s.get(MediaFile, vid)
        with pytest.raises(RN.RenameError):
            RN.plan_one(s, m, "Film Two.mkv")
    assert movie.is_file() and sub.is_file(), "the video moved although its sidecar cannot"


def _identified(db, m: MediaFile) -> None:
    """A match for the file (its identity is a movie): what the pattern rename needs (organize/plan.py)."""
    import json

    from mediamaster.models import Identity, Match, utcnow

    with db() as s:
        ident = Identity(category="movie", kind="movie", source="tmdb", ext_id="603", title="Stop Film", year=2024,
                         external_ids=json.dumps({"tmdb": "603"}), updated_at=utcnow())
        s.add(ident)
        s.flush()
        s.add(Match(media_file_id=m.id, identity_id=ident.id, season=None, episodes="[]", score=90,
                    method="title", decided_by="auto"))
        s.commit()


def _pattern_target(db, mid: int):
    from mediamaster.organize.plan import compute_target, naming_config

    with db() as s:
        m = s.get(MediaFile, mid)
        t = compute_target(s, m, naming_config(s))
        return t.error, (Path(t.dst).name if t.dst else None)


def test_pattern_offered_after_a_rename_through_the_menu(db, lib):
    """UI_SPEC §8 / plan §8.2 (checklist 5.6): a file that was identified and sorted, then renamed through
    the menu, keeps its match (the match belongs to the file's row, so it survives the rename) and is
    offered its pattern name."""
    f = lib / "Stop Film (2024).mkv"
    f.write_bytes(b"x" * 2000)
    with db() as s:
        m = _mf(s, f)
        mid = m.id
    _identified(db, _row(db, mid))
    _rename(db, mid, "Stop Film (2024) copy.mkv")
    error, dst = _pattern_target(db, mid)
    assert error is None, error
    assert dst == "Stop Film (2024).mkv", dst


def test_pattern_offered_after_a_hand_rename_and_scan(db, lib):
    """A rename made outside the app: the scan's merge finds the file's row (same size and mtime, its
    old row is gone) and the row keeps its match, so the pattern is still offered (plan §5.1)."""
    import time

    from mediamaster.filemgr.merge import merge_moved
    from mediamaster.models import MediaFile as MF

    f = lib / "Stop Film (2024).mkv"
    f.write_bytes(b"x" * 2000)
    with db() as s:
        mid = _mf(s, f).id
    _identified(db, _row(db, mid))
    scan_start = __import__("datetime").datetime.now()
    time.sleep(0.01)
    old = f
    new = lib / "Stop Film (2024) copy.mkv"
    os.rename(old, new)
    with db() as s:
        g = s.get(MF, mid)
        g.gone_at = scan_start
        n = MF(path=str(new), unit_path=str(new), unit_kind="file", role="video", dev=new.stat().st_dev,
               inode=new.stat().st_ino, size=new.stat().st_size, mtime=new.stat().st_mtime, state="planned",
               first_seen_at=scan_start)
        s.add(n)
        s.commit()
    with db() as s:
        assert merge_moved(s, scan_start) == 1
        s.commit()
    error, dst = _pattern_target(db, mid)
    assert error is None, error
    assert dst == "Stop Film (2024).mkv", dst


def _row(db, mid: int) -> MediaFile:
    with db() as s:
        return s.get(MediaFile, mid)


def test_pattern_preview_after_rename_and_scan_over_the_api(client, admin, tmp_path):
    """Checklist 5.6 as the browser does it: an identified, sorted file is renamed through the menu's route,
    scanned again, and its folder's pattern preview offers the pattern name (steps, not 0 changes)."""
    import os as _os

    from p10_fixtures import make_file

    from mediamaster.db import new_session
    from mediamaster.models import Identity, LibraryRoot, Match, MediaFile, WatchRule, utcnow

    lib = tmp_path / "Lib"
    with new_session() as s:
        s.add(LibraryRoot(category="movie", path=str(lib), organize_in_place=True, deletions_allowed=False))
        s.add(WatchRule(path=str(lib), include_extensions="[]", ignore_patterns="[]"))
        s.commit()
        p = make_file(lib / "Stop Film (2024)" / "Stop Film (2024).mkv", 1000, 100)
        st = _os.lstat(p)
        m = MediaFile(path=str(p), unit_path=str(p), unit_kind="file", role="video", dev=st.st_dev,
                      inode=st.st_ino, size=st.st_size, mtime=st.st_mtime, state="applied",
                      first_seen_at=utcnow(), last_seen_at=utcnow(), updated_at=utcnow())
        s.add(m)
        s.flush()
        ident = Identity(category="movie", kind="movie", source="tmdb", ext_id="603", title="Stop Film", year=2024,
                         external_ids='{"tmdb": "603"}', updated_at=utcnow())
        s.add(ident)
        s.flush()
        s.add(Match(media_file_id=m.id, identity_id=ident.id, season=None, episodes="[]", score=90,
                    method="title", decided_by="auto"))
        s.commit()
        mid = m.id
    assert client.patch("/api/v1/settings", json={"dry_run": False}).status_code == 200
    r = client.post("/api/v1/items/rename?wait=true", json={"id": mid, "name": "Stop Film (2024) copy.mkv"})
    assert r.status_code in (200, 202), r.text
    r = client.post("/api/v1/items/scan?wait=true", json={"selection": {"ids": [mid]}})
    assert r.status_code in (200, 202), r.text
    with new_session() as s:
        rows = s.query(MediaFile).filter(MediaFile.path.like("%Stop Film%")).all()
        assert [(x.id, x.path, x.gone_at is None) for x in rows if x.id == mid], "the row kept its id"
    pv = client.post("/api/v1/items/rename_pattern", json={"selection": {"ids": [mid]}, "preview": True})
    assert pv.status_code == 200, pv.text
    body = pv.json()
    assert body.get("count") == 1 and body["ops"][0]["dst"].endswith("/Stop Film (2024)/Stop Film (2024).mkv"), body

