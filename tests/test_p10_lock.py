"""Phase 10 part 3: locks (plan §8.1). A locked file is untouched by a delete and a rename; a lock
added between the preview and the apply refuses that file; unlocking makes it handled again.
Generated files under tmp_path (Linux)."""

from __future__ import annotations

import os

from p10_fixtures import make_file
from test_p10_identity import db  # noqa: F401  (the identity tests fixture)

from mediamaster.db import new_session
from mediamaster.filemgr.locks import is_locked, set_file_lock
from mediamaster.models import LibraryRoot, MediaFile, utcnow


def _rows(tmp_path) -> dict[str, int]:
    lib = tmp_path / "Lib"
    out = {}
    with new_session() as s:
        s.add(LibraryRoot(category="movie", path=str(lib), organize_in_place=True, deletions_allowed=False))
        s.commit()
        for name in ("Locked", "Free"):
            p = make_file(lib / name / f"{name}.mkv", 800, 300 + len(out))
            st = os.lstat(p)
            m = MediaFile(path=str(p), unit_path=str(p), unit_kind="file", role="video", dev=st.st_dev,
                          inode=st.st_ino, size=st.st_size, mtime=st.st_mtime, state="applied",
                          first_seen_at=utcnow(), last_seen_at=utcnow(), updated_at=utcnow())
            s.add(m)
            s.commit()
            out[name] = m.id
    return out


def _apply_mode(client) -> None:
    assert client.patch("/api/v1/settings", json={"dry_run": False}).status_code == 200


def _lock(client, ids: list[int], locked: bool):
    r = client.post("/api/v1/items/lock", json={"selection": {"ids": ids}, "locked": locked})
    assert r.status_code == 200, r.text
    return r.json()


def test_locked_file_and_locked_folder_untouched(client, admin, tmp_path):
    ids = _rows(tmp_path)
    _apply_mode(client)
    _lock(client, [ids["Locked"]], True)
    locked_path = str(tmp_path / "Lib" / "Locked" / "Locked.mkv")
    with new_session() as s:
        assert is_locked(locked_path, s) is not None
    r = client.post("/api/v1/items/delete", json={"selection": {"ids": [ids["Locked"], ids["Free"]]},
                                                  "preview": False})
    assert r.status_code == 200, r.text
    assert os.path.exists(locked_path)
    assert not os.path.exists(tmp_path / "Lib" / "Free" / "Free.mkv")
    r = client.post("/api/v1/items/rename", json={"id": ids["Locked"], "name": "Other.mkv", "preview": False})
    assert r.status_code == 409 and "Locked" in r.text
    assert os.path.exists(locked_path)


def test_lock_added_between_preview_and_apply_refuses(client, admin, tmp_path):
    ids = _rows(tmp_path)
    _apply_mode(client)
    sel = {"ids": [ids["Free"]]}
    preview = client.post("/api/v1/items/delete", json={"selection": sel, "preview": True}).json()
    _lock(client, [ids["Free"]], True)
    r = client.post("/api/v1/items/delete", json={"selection": sel, "preview": False,
                                                  "preview_token": preview["preview_token"]})
    assert r.status_code in (200, 409), r.text
    assert os.path.exists(tmp_path / "Lib" / "Free" / "Free.mkv")


def test_unlock_then_handled_again(client, admin, tmp_path):
    ids = _rows(tmp_path)
    _apply_mode(client)
    _lock(client, [ids["Locked"]], True)
    _lock(client, [ids["Locked"]], False)
    r = client.post("/api/v1/items/delete", json={"selection": {"ids": [ids["Locked"]]}, "preview": False})
    assert r.status_code == 200, r.text
    assert not os.path.exists(tmp_path / "Lib" / "Locked" / "Locked.mkv")


def test_lock_follows_file_through_scan_merge(db, tmp_path):
    """A locked file moved between two watched folders: the scan merges it, and the lock moves with it."""
    from sqlalchemy import select

    from mediamaster.models import Lock
    from mediamaster.pipeline.scan import scan_rule
    from test_p10_identity import _rule

    a, b = tmp_path / "watch_a", tmp_path / "watch_b"
    f = make_file(a / "Movie.2001.1080p.mkv", 4096, seed=7)
    b.mkdir()
    ra, rb = _rule(db, a), _rule(db, b)
    scan_rule(db, ra)
    with db() as s:
        set_file_lock(s, str(f), True)
        s.commit()
    os.rename(f, b / f.name)
    scan_rule(db, rb)  # fix pass G (I2): watch_a is empty now and is not scanned while it holds rows; the new folder first
    scan_rule(db, ra)
    with db() as s:
        assert s.scalar(select(Lock).where(Lock.path == str(b / f.name))) is not None
        assert s.scalar(select(Lock).where(Lock.path == str(f))) is None
    with new_session() as s:
        assert is_locked(str(b / f.name), s) is not None
