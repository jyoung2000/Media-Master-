"""Phase 10 fix pass H tests (review 6): the way out of an emptied folder (R6-I4), with the fixtures of the review's
reproduction module. Each finding has its own test module or table; this one holds the I4 tests."""

from __future__ import annotations

import os
import shutil
from datetime import timedelta

import pytest
from mediamaster.db import new_session
from mediamaster.models import LibraryRoot, MediaFile, utcnow
from mediamaster.filemgr import delete as delete_mod
from mediamaster.pipeline import scan as S
from mediamaster.pipeline.scan import scan_rule
from p10_fixtures import make_file
from sqlalchemy import select
from test_p10_review_part4_6 import db, lib  # noqa: F401  (fixtures)
from test_p10_review_part4_5 import _lock, _locked, _other_filesystem, _row, _watch


def _gone(db_factory, path) -> bool:  # noqa: D103
    with db_factory() as s:
        row = s.scalar(select(MediaFile).where(MediaFile.path == str(path)))
        return row is not None and row.gone_at is not None


# --- R6-I4 (a): the refusal says what to do -----------------------------------------------------------------------


def test_i4_refusal_words_say_what_to_do(tmp_path):
    words = S._folder_words(tmp_path / "W1")
    assert words == (f"{tmp_path / 'W1'} is not there or is empty. If its disk is offline, connect it and scan again. "
                     "If you emptied it yourself, scan it again and confirm.")


# --- R6-I4 (b): a user's scan confirms an empty folder; the timer never does ---------------------------------------


def test_i4_timer_scan_of_an_emptied_folder_is_still_refused(db, tmp_path):
    w1 = tmp_path / "W1"
    r1 = _watch(db, w1)
    old = make_file(w1 / "old.mkv", 300, 701)
    S.scan_rule(db, r1)
    old.unlink()  # emptied on purpose
    with pytest.raises(S.FolderEmpty) as exc:
        S.scan_rule(db, r1)  # the timer: no confirm
    assert "scan it again and confirm" in str(exc.value)
    with db() as s:
        assert s.scalar(select(MediaFile).where(MediaFile.path == str(old))).gone_at is None


def test_i4_confirmed_scan_of_an_empty_folder_marks_its_rows_gone(db, tmp_path):
    w1 = tmp_path / "W1"
    r1 = _watch(db, w1)
    old = make_file(w1 / "old.mkv", 300, 702)
    S.scan_rule(db, r1)
    old.unlink()
    stats = S.scan_rule(db, r1, confirm_empty=True)
    assert stats.gone == 1
    assert _gone(db, old)


def test_i4_confirm_does_not_pass_a_missing_folder(db, tmp_path):
    w1 = tmp_path / "W1"
    r1 = _watch(db, w1)
    old = make_file(w1 / "old.mkv", 300, 703)
    S.scan_rule(db, r1)
    shutil.move(str(w1), str(tmp_path / "W1-away"))  # the disk is offline: the folder is not there
    with pytest.raises(S.FolderUnavailable) as exc:
        S.scan_rule(db, r1, confirm_empty=True)
    assert not isinstance(exc.value, S.FolderEmpty)
    assert "connect it and scan again" in str(exc.value)
    with db() as s:
        assert s.scalar(select(MediaFile).where(MediaFile.path == str(old))).gone_at is None


def test_i4_route_asks_with_409_then_a_confirmed_scan_runs(client, admin, tmp_path):
    import compress_util as cu  # the library helper of the other Phase 10 route tests

    base = cu.library(client, tmp_path)
    movies = base["movie"]
    with new_session() as s:
        ids = {r.category: r.id for r in s.scalars(select(LibraryRoot))}
    f = make_file(movies / "A (2001)" / "A (2001).mkv", 500, 704)
    r = client.post(f"/api/v1/libraries/{ids['movie']}/scan?wait=true")
    assert r.status_code == 200, r.text
    shutil.rmtree(movies / "A (2001)")  # emptied on purpose
    r = client.post(f"/api/v1/libraries/{ids['movie']}/scan")
    assert r.status_code == 409, r.text
    body = r.json()
    assert body["detail"] == "needs_confirm"
    assert "If you emptied it yourself, scan it again and confirm." in body["question"]
    r = client.post(f"/api/v1/libraries/{ids['movie']}/scan?wait=true&confirm_empty=true")
    assert r.status_code == 200, r.text
    assert _gone(new_session, f)


def test_i4_restore_words_name_the_folder_and_its_reason(db, tmp_path):
    from mediamaster.restore import follow as F

    assert F._blocking_folders([str(tmp_path / "missing")]) == f"{tmp_path / 'missing'} (not there or is empty)"
    empty = tmp_path / "empty"
    empty.mkdir()
    assert F._blocking_folders([str(empty)]) == f"{empty} (not there or is empty)"
    full = tmp_path / "full"
    full.mkdir()
    make_file(full / "a.mkv", 10, 705)
    assert F._blocking_folders([str(full)]) == f"{full} (not scanned since this change)"


# --- R6-M6: the selection summary reads its ids in chunks (SQLite's variable limit is 32,766) ----------------------


def test_m6_selection_summary_reads_more_ids_than_one_chunk(db, tmp_path, monkeypatch):
    from mediamaster.filemgr import selection
    from mediamaster.models import MediaFile as MF

    lib_root = tmp_path / "lib"
    lib_root.mkdir()
    with db() as s:
        ids = []
        for k in range(1200):
            path = str(lib_root / f"f{k}.mkv")
            m = MF(path=path, size=10, mtime=1.0, uid=f"u{k}", state="discovered", first_seen_at=utcnow(),
                   unit_path=path, unit_kind="file", role="video", dev=1, inode=k + 1)
            s.add(m)
        s.commit()
        ids = list(s.scalars(select(MF.id)))
    monkeypatch.setattr(selection, "resolve", lambda db_, sel: ids)
    with db() as s:
        out = selection.summary(s, {})
    assert out["files"] == 1200 and out["bytes"] == 12000


# --- R5-M7: two decisions on one gone row (scans of two folders, decided on old reads) ---------------------------


def test_r5_m7_a_second_merge_decision_on_a_gone_row_is_refused(db, tmp_path):
    from mediamaster.filemgr import merge as M
    from mediamaster.models import utcnow

    t = utcnow()
    a_dir, b_dir, c_dir = tmp_path / "A", tmp_path / "B", tmp_path / "C"
    for d in (a_dir, b_dir, c_dir):
        d.mkdir()
    a = make_file(a_dir / "a.mkv", 400, 712)
    st = os.lstat(a)
    os.rename(a, b_dir / "a.mkv")  # moved by hand; the row at A is gone
    os.link(b_dir / "a.mkv", c_dir / "a.mkv")  # a second name: two new rows with the same inode
    with db() as s:
        g = MediaFile(path=str(a), size=400, mtime=st.st_mtime, dev=st.st_dev, inode=st.st_ino, uid="U-R5M7",
                      state="discovered", first_seen_at=t - timedelta(days=1), unit_path=str(a), unit_kind="file",
                      role="video",
                      gone_at=utcnow())
        s.add(g)
        # two parallel scans: each row has its own scan start (equal starts would make them twins, refused by I1)
        for k, d, started in (("B", b_dir, t), ("C", c_dir, t + timedelta(seconds=1))):
            p = d / "a.mkv"
            s.add(MediaFile(path=str(p), size=400, mtime=st.st_mtime, dev=st.st_dev, inode=st.st_ino,
                            uid=f"N-{k}", state="discovered", first_seen_at=started, unit_path=str(p),
                            unit_kind="file", role="video"))
        s.commit()
        n1 = s.scalar(select(MediaFile).where(MediaFile.uid == "N-B"))
        n2 = s.scalar(select(MediaFile).where(MediaFile.uid == "N-C"))
        g = s.scalar(select(MediaFile).where(MediaFile.uid == "U-R5M7"))
        assert M._pair_for(s, n1, t, [g]) is g  # the first decision: n1 takes g's place
        M._merge(s, n1, g)
        s.commit()
        assert not M._merge_still_valid(s, n2, g), "a second decision merged a second row into the same gone row"
        assert M.merge_moved(s, t + timedelta(seconds=1)) == 0


# --- R6-I1, the other order: the source is scanned first, the destination second (the merge carries the lock) ------


def test_r6_i1_source_first_the_lock_follows_the_file_to_the_destination(db, tmp_path):
    w1, w2 = tmp_path / "W1", tmp_path / "W2"
    r1, r2 = _watch(db, w1), _watch(db, w2)
    f = make_file(w1 / "x.mkv", 5000, 721)
    make_file(w1 / "keep.mkv", 300, 722)
    make_file(w2 / "other.mkv", 400, 723)
    scan_rule(db, r1)
    scan_rule(db, r2)
    _lock(db, f)
    _other_filesystem(db, f)
    dst = w2 / "x.mkv"
    os.rename(f, dst)
    scan_rule(db, r1)  # the source first: the locked row is gone, and no copy is in the destination yet
    scan_rule(db, r2)  # the destination: its new row takes the locked row's place (I1), and the lock moves with it
    assert _locked(db, dst), "the moved locked file is not locked at its new place"
    with db() as s:
        refused = [it.reason for it in delete_mod.plan_items(s, [_row(s, dst).id])]
    assert refused == ["Locked: unlock it first."], refused
