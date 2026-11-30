"""Phase 10 part 3: delete to quarantine (plan §8.3). A menu Delete moves each file, with its
sidecars, into the quarantine folder of its own library folder, journaled first with its identity.
Nothing is removed for good here. Generated files under tmp_path only (Linux)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from sqlalchemy import select

from p10_fixtures import make_file, tree_hashes

from mediamaster.db import dispose_db, init_db, new_session
from mediamaster.duplicates import executor
from mediamaster.filemgr import delete as DEL
from mediamaster.filemgr.locks import set_file_lock
from mediamaster.history import Change
from mediamaster.models import JournalOp, LibraryRoot, MediaFile, new_uid


@pytest.fixture
def db(config_dir, tmp_path):
    init_db(config_dir / "delete.db")
    yield new_session
    dispose_db()


@pytest.fixture
def lib(tmp_path, db):
    root = tmp_path / "lib" / "Movies"
    root.mkdir(parents=True)
    with db() as s:
        s.add(LibraryRoot(category="movie", path=str(root), deletions_allowed=False))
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


def _delete(db, ids: list[int]) -> tuple[int, list[dict]]:
    with db() as s:
        items = DEL.plan_items(s, ids)
        steps = DEL.steps_of(items)
        ch = Change(s, "d-" + new_uid()[:8], "remove", "user", "t")
        return DEL.run_items(ch, items)


def test_files_folder_mixed_and_whole_view_go_to_quarantine(db, lib):
    a = make_file(lib / "Film A" / "Film A.mkv", 4000, 1)
    b = make_file(lib / "Film B" / "Film B.mkv", 4500, 2)
    c = make_file(lib / "Film C" / "Film C.mkv", 4700, 3)
    before = tree_hashes(lib)
    with db() as s:
        ids = [_mf(s, p).id for p in (a, b, c)]
    moved, refused = _delete(db, ids[:2])  # a mixed selection of two files
    assert moved == 2 and refused == []
    assert not a.exists() and not b.exists() and c.exists()
    trash = lib.parent / ".mediamaster-trash"
    after = tree_hashes(trash)
    assert sorted(v for v in after.values()) == sorted(
        v for k, v in before.items() if k.endswith(("Film A.mkv", "Film B.mkv")))
    with db() as s:
        assert s.get(MediaFile, ids[0]).gone_at is not None
        assert s.get(MediaFile, ids[2]).gone_at is None


def test_journaled_before_move(db, lib, monkeypatch):
    f = make_file(lib / "Film" / "Journal.mkv", 100, 4)
    with db() as s:
        mid = _mf(s, f).id
    seen = {}
    real = executor._dispose

    def spy(p, root, trash, today, target=None):
        with db() as s:
            seen["rows"] = [(r.op, r.status, r.dst) for r in s.scalars(select(JournalOp))]
        return real(p, root, trash, today, target=target)

    monkeypatch.setattr(executor, "_dispose", spy)
    _delete(db, [mid])
    assert seen["rows"] and seen["rows"][0][0] == "quarantine" and seen["rows"][0][1] == "pending"
    assert seen["rows"][0][2].endswith("Journal.mkv")


def test_sidecars_move_with_the_file(db, lib):
    f = make_file(lib / "Film" / "Side.mkv", 300, 5)
    sub = make_file(lib / "Film" / "Side.en.srt", 40, 6)
    with db() as s:
        v = _mf(s, f)
        _mf(s, sub, role="sidecar", parent=v)
        vid = v.id
    moved, _ = _delete(db, [vid])
    assert moved == 1
    assert not sub.exists() and not f.exists()
    trash_names = sorted(p.name for p in (lib.parent / ".mediamaster-trash").rglob("*") if p.is_file())
    assert trash_names == ["Side.en.srt", "Side.mkv"]


def test_locked_items_refused(db, lib):
    f = make_file(lib / "Film" / "Held.mkv", 100, 7)
    g = make_file(lib / "Film" / "Free.mkv", 100, 8)
    with db() as s:
        mf_held = _mf(s, f).id
        mf_free = _mf(s, g).id
        set_file_lock(s, str(f), True)
        s.commit()
    moved, refused = _delete(db, [mf_held, mf_free])
    assert moved == 1
    assert refused == [{"path": str(f), "reason": "Locked: unlock it first."}]
    assert f.exists() and not g.exists()


def test_files_outside_folders_refused(db, lib, tmp_path):
    outside = make_file(tmp_path / "elsewhere" / "Out.mkv", 100, 9)
    with db() as s:
        mid = _mf(s, outside).id
    moved, refused = _delete(db, [mid])
    assert moved == 0 and outside.exists()
    assert refused[0]["reason"] == "This file is outside your folders."


def test_empty_folders_removed(db, lib):
    f = make_file(lib / "Show" / "Season 1" / "Ep1.mkv", 100, 10)
    with db() as s:
        mid = _mf(s, f).id
    _delete(db, [mid])
    assert not (lib / "Show").exists()
    assert lib.is_dir()


def test_works_with_deletions_allowed_off(db, lib):
    with db() as s:
        assert s.scalar(select(LibraryRoot.deletions_allowed)) is False
    f = make_file(lib / "Film" / "Off.mkv", 100, 11)
    with db() as s:
        mid = _mf(s, f).id
    moved, _ = _delete(db, [mid])
    assert moved == 1 and not f.exists()


def test_preview_mode_changes_nothing(client, admin, tmp_path):
    """Preview mode (plan §8, prompt §C): a delete preview of a file moves nothing into quarantine, writes no
    row and journals nothing. (The rename's preview is in test_p10_rename.py; the check line names both.)"""
    import os as _os

    from p10_fixtures import make_file, tree_hashes

    from mediamaster.db import new_session
    from mediamaster.models import JournalOp, LibraryRoot, MediaFile, utcnow

    lib = tmp_path / "Lib"
    with new_session() as s:
        s.add(LibraryRoot(category="movie", path=str(lib), organize_in_place=True, deletions_allowed=True))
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
    r = client.post("/api/v1/items/delete", json={"selection": {"ids": [mid]}, "preview": True})
    assert r.status_code == 200 and r.json()["preview"] is True, r.text
    assert tree_hashes(lib) == before
    with new_session() as s:
        assert s.query(JournalOp).count() == 0
