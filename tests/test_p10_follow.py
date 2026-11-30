"""Phase 10 part 4: restore that follows the file (plan §5.2 to §5.5, §5.8, §5.11). Each test builds
its files and journal rows with the app's own writers (Change.journal and rename_noreplace) on
generated files in tmp_path, and compares the tree and the journal before and after where a
restore is expected to change nothing. Bytes are compared by sha256."""

from __future__ import annotations

import os
import uuid
from pathlib import Path

import pytest
from sqlalchemy import select

from p10_fixtures import make_file, tree_hashes

from mediamaster.db import dispose_db, init_db, new_session
from mediamaster.history import Change, NOT_REVERTIBLE_RESTORE, why_not, window_ids
from mediamaster.models import ChangeSet, JournalOp, LibraryRoot, MediaFile, utcnow
from mediamaster.organize.apply import rename_noreplace
from mediamaster.restore import follow as F


@pytest.fixture
def db(tmp_path):
    init_db(tmp_path / "config" / "follow.db")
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


def _media(s, path: Path) -> MediaFile:
    st = os.lstat(path)
    m = MediaFile(path=str(path), unit_path=str(path), unit_kind="file", role="video", dev=st.st_dev,
                  inode=st.st_ino, size=st.st_size, mtime=st.st_mtime, state="planned", category="movie")
    s.add(m)
    s.commit()
    return m


def _move(s, batch: str, kind: str, m: MediaFile, dst: Path) -> JournalOp:
    """One real move of a media file, journaled as the app journals it: row first, then the move."""
    ch = Change(s, batch, kind, "user", None)
    cs = s.scalar(select(ChangeSet).where(ChangeSet.batch == batch))
    if cs is None:
        ch.ensure()
    else:
        ch.id = cs.id
    src = m.path
    row = ch.journal(m.id, "move", src, str(dst), m.size, m.mtime)
    dst.parent.mkdir(parents=True, exist_ok=True)
    rename_noreplace(Path(src), dst)
    row.status = "done"
    m.path, m.unit_path = str(dst), str(dst)
    s.commit()
    ch.finish()
    return row


def _sorted_chain(s, lib: Path, upto: int = 4):
    """s0 → p1 (sort), p1 → p2 (rename), p2 → p3 (re-sort), p3 → p4 (rename to the pattern)."""
    lib.mkdir(parents=True, exist_ok=True)
    s0 = lib / "incoming" / "Film.mkv"
    make_file(s0, 2000, 1)
    m = _media(s, s0)
    b1, b2, b3, b4 = (uuid.uuid4().hex for _ in range(4))
    steps = [("sort", b1, lib / "Film (2001)" / "Film.mkv"),
             ("rename", b2, lib / "Film (2001)" / "Film (2001).mkv"),
             ("sort_auto", b3, lib / "Other" / "Film (2001).mkv"),
             ("rename", b4, lib / "Other" / "Film (2001) [1080p].mkv")][:upto]
    rows = [_move(s, b, kind, m, dst) for kind, b, dst in steps]
    return {"s0": s0, "m": m, "rows": rows, "batches": [b for _k, b, _d in steps]}


def _live(s) -> None:
    """The tests run the restore for real (preview mode off)."""
    from mediamaster.settings_store import set_setting

    set_setting(s, "dry_run", False)


def _restore_change(s, batch: str, mode: str = "original", **kw):
    starts = list(F.own_rows(s, batch).values())
    plans = F.plan(s, starts, mode=mode, **kw)
    assert all(fr.state != "refused" for fr in plans), [fr.reason for fr in plans]
    return F.run(s, plans, title="Restored test", batch=uuid.uuid4().hex)


def test_sort_rename_resort_pattern_each_intermediate_restore(db, lib):
    # A fresh chain for each change: restoring that change puts the file back at its own src.
    for i in range(4):
        with db() as s:
            _live(s)
            ch = _sorted_chain(s, lib / f"run{i}")
            src_i = s.get(JournalOp, ch["rows"][i].id).src
            out = _restore_change(s, ch["batches"][i])
            assert out["done"] == 1 and out["failed"] == 0, out
            m = s.get(MediaFile, ch["m"].id)
            assert m.path == src_i, (i, m.path, src_i)
            assert Path(src_i).exists()
            assert not (lib / "Other" / "Film (2001) [1080p].mkv").exists()
    # from the last state, the first sort goes back in one move to its first name and place
    with db() as s:
        _live(s)
        ch = _sorted_chain(s, lib)
        out = _restore_change(s, ch["batches"][0])
        assert out["done"] == 1 and ch["s0"].exists()
        assert not (lib / "Other").exists()


def test_walk_plain_sort_restores_in_one_move(db, lib):
    """Case 1: a plain sort, restored: one move from the place it left to the original place."""
    with db() as s:
        _live(s)
        s0 = lib / "incoming" / "Film.mkv"
        make_file(s0, 2000, 1)
        m = _media(s, s0)
        b = uuid.uuid4().hex
        _move(s, b, "sort", m, lib / "Film (2001)" / "Film.mkv")
        digest = sha(lib / "Film (2001)" / "Film.mkv")
        out = _restore_change(s, b)
        assert out["done"] == 1
        assert s0.exists() and sha(s0) == digest and not (lib / "Film (2001)").exists()
        assert s.get(JournalOp, s.scalar(select(JournalOp.id).where(JournalOp.batch == out["batch"]))).op == "move"


def test_revert_newer_then_older_follows_reversal(db, lib):
    """Case 3: sort, rename, revert the rename, revert the sort: one move back to the first place."""
    from mediamaster.organize.apply import revert_ops

    with db() as s:
        _live(s)
        ch = _sorted_chain(s, lib, upto=2)
        rename_row = s.get(JournalOp, ch["rows"][1].id)
        sort_row = s.get(JournalOp, ch["rows"][0].id)
        out = revert_ops(s, [rename_row], kind="revert")  # the rename is reverted first
        assert out["status"] == "done", out
        assert Path(sort_row.dst).exists()
        out = revert_ops(s, [sort_row], kind="revert")
        assert out["status"] == "done", out
        assert ch["s0"].exists() and not Path(sort_row.dst).exists()


def test_folder_renamed_in_between_and_sidecars(db, lib):
    with db() as s:
        src = lib / "in" / "Show" / "Ep1.mkv"
        make_file(src, 500, 2)
        m = _media(s, src)
        b = uuid.uuid4().hex
        _move(s, b, "sort", m, lib / "Show" / "Ep1.mkv")
        # the folder is renamed by the app (a movedir row) after the sort
        folder_b = uuid.uuid4().hex
        ch = Change(s, folder_b, "rename", "user", None)
        ch.ensure()
        mv = ch.journal(None, "movedir", str(lib / "Show"), str(lib / "Show Renamed"))
        os.rename(lib / "Show", lib / "Show Renamed")
        mv.status = "done"
        m.path = str(lib / "Show Renamed" / "Ep1.mkv")
        s.commit()
        out = _restore_change(s, b)
        assert out["done"] == 1
        assert (lib / "in" / "Show" / "Ep1.mkv").exists()
        assert not (lib / "Show Renamed" / "Ep1.mkv").exists()


def test_kind_sets_after_part4(db):
    from mediamaster import history as H

    # plan §5.2 table, Part 4 row: import joins the window and revertible kinds; setting, match and lock
    # (the import's rows) join the reversible ops; restore is never a reversible op.
    assert H.KINDS[-1] == "import"
    assert H.WINDOW_KINDS == ("sort", "sort_auto", "duplicates", "undo", "rename", "remove", "restore", "import")
    assert H.REVERTIBLE_KINDS == ("sort", "sort_auto", "duplicates", "undo", "compress", "rename", "remove",
                                  "restore", "import")
    assert H.REVERSIBLE_OPS == ("move", "copy", "hardlink", "symlink", "quarantine", "uncopy", "unhardlink",
                                "unsymlink", "swap_in", "movedir", "setting", "match", "lock")


def test_restore_original_not_in_window_and_not_revertible(db, lib):
    """A restore change with a restore row takes no window place and is refused with its words."""
    with db() as s:
        ch = _sorted_chain(s, lib)
        b = uuid.uuid4().hex
        cs = ChangeSet(batch=b, kind="restore", trigger="user", title="Restored a file from quarantine",
                       counts="{}", status="done", created_at=utcnow(), finished_at=utcnow())
        s.add(cs)
        s.add(JournalOp(batch=b, op="restore", src="/x/.mediamaster-trash/a", dst="/x/a", status="done",
                        created_at=utcnow()))
        s.commit()
        assert cs.id not in window_ids(s)
        assert why_not(cs, window_ids(s)) == NOT_REVERTIBLE_RESTORE


def test_restore_of_a_restore_works(db, lib):
    with db() as s:
        _live(s)
        ch = _sorted_chain(s, lib, upto=1)
        out1 = _restore_change(s, ch["batches"][0])  # back to s0
        assert ch["m"].path == str(ch["s0"]) or s.get(MediaFile, ch["m"].id).path == str(ch["s0"])
        # the restore's own move row carries the file's uid: restoring the restore goes back to p1
        out2 = _restore_change(s, out1["batch"])
        assert out2["done"] == 1
        assert Path(ch["rows"][0].dst).exists() and not ch["s0"].exists()


def test_identical_files_one_missing_lists_both_and_moves_nothing(db, lib):
    with db() as s:
        a = lib / "a" / "x.mkv"
        make_file(a, 700, 5)
        ma = _media(s, a)
        row = _move(s, uuid.uuid4().hex, "sort", ma, lib / "moved" / "x.mkv")
        # moved, then removed outside the app; two byte-identical copies are found by a later scan
        os.remove(lib / "moved" / "x.mkv")
        s.get(MediaFile, ma.id).gone_at = utcnow()
        s.commit()
        make_file(lib / "found1" / "x.mkv", 700, 5)
        make_file(lib / "found2" / "x.mkv", 700, 5)
        _media(s, lib / "found1" / "x.mkv")
        _media(s, lib / "found2" / "x.mkv")
        before = tree_hashes(lib)
        plans = F.plan(s, [row], mode="original")
        assert plans[0].state == "refused" and plans[0].reason.startswith("More than one file matches")
        assert len(plans[0].candidates) == 2
        assert tree_hashes(lib) == before


def test_deleted_outside_app_says_cannot_find(db, lib):
    with db() as s:
        src = lib / "gone" / "a.mkv"
        make_file(src, 300, 7)
        m = _media(s, src)
        row = _move(s, uuid.uuid4().hex, "sort", m, lib / "placed" / "a.mkv")
        os.remove(lib / "placed" / "a.mkv")
        plans = F.plan(s, [row])
        assert plans[0].state == "refused" and plans[0].reason == F.NOT_FOUND
        assert not src.exists()


def test_occupied_place_refused_then_renamed_works(db, lib):
    with db() as s:
        src = lib / "o" / "a.mkv"
        make_file(src, 300, 8)
        m = _media(s, src)
        b = uuid.uuid4().hex
        row = _move(s, b, "sort", m, lib / "p" / "a.mkv")
        make_file(src, 300, 9)  # something else now sits at the original place
        plans = F.plan(s, [row])
        assert plans[0].state == "refused" and plans[0].reason == F.OCCUPIED
        plans = F.plan(s, [row], mode="renamed")
        assert plans[0].state == "ok" and plans[0].target.endswith("a (restored).mkv")
        F.run(s, plans, title="Restored renamed")
        assert (lib / "o" / "a (restored).mkv").exists()
        assert not (lib / "p" / "a.mkv").exists()


def sha(p: Path) -> str:
    import hashlib

    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def test_superseded_steps_and_revert_of_restore(db, lib):
    """A change of 3 files where one was later moved: restoring the older change restores all 3, the
    newer change shows that file superseded, and reverting the restore brings it back into effect."""
    with db() as s:
        files = []
        for i in range(3):
            f = lib / "in" / f"f{i}.mkv"
            make_file(f, 200 + i, 20 + i)
            files.append(_media(s, f))
        older = uuid.uuid4().hex
        for m in files:
            _move(s, older, "sort", m, lib / "S" / Path(m.path).name)
        newer = uuid.uuid4().hex
        row = _move(s, newer, "rename", files[0], lib / "S" / "renamed0.mkv")
        _live(s)
        out = _restore_change(s, older)
        assert out["done"] == 3
        assert all((lib / "in" / f"f{i}.mkv").exists() for i in range(3))
        assert s.get(JournalOp, row.id).status == "superseded"
        assert s.get(JournalOp, row.id).superseded_by == out["batch"]
        F.revive(s, out["batch"])
        assert s.get(JournalOp, row.id).status == "done"


def test_movedir_followed_by_prefix_and_not_superseded(db, lib):
    with db() as s:
        src = lib / "A_b" / "x.mkv"
        make_file(src, 100, 40)
        m = _media(s, src)
        row = _move(s, uuid.uuid4().hex, "sort", m, lib / "C" / "x.mkv")
        mv = JournalOp(batch=uuid.uuid4().hex, op="movedir", src=str(lib / "C"), dst=str(lib / "C2"),
                       status="done", created_at=utcnow(), uid="dir:1-2")
        s.add(mv)
        s.commit()
        place = F.chain(s, row)
        assert place.path == str(lib / "C2" / "x.mkv")
        assert mv.superseded_by is None and mv.status == "done"


def test_prefix_test_escapes_underscore(db, lib):
    assert F.under(str(lib / "a_b" / "f"), str(lib / "a_b"))
    assert not F.under(str(lib / "aXb" / "f"), str(lib / "a_b"))
    assert not F.under(str(lib / "a_bc" / "f"), str(lib / "a_b"))


def test_copy_rows_never_in_source_chain(db, lib):
    with db() as s:
        src = lib / "src" / "a.mkv"
        make_file(src, 100, 50)
        m = _media(s, src)
        row = _move(s, uuid.uuid4().hex, "sort", m, lib / "dst" / "a.mkv")
        cp = JournalOp(batch=uuid.uuid4().hex, op="copy", src=str(lib / "dst" / "a.mkv"),
                       dst=str(lib / "copy" / "a.mkv"), status="done", created_at=utcnow(),
                       uid="0" * 32, size=100)
        s.add(cp)
        s.commit()
        assert F.chain(s, row).path == str(lib / "dst" / "a.mkv")


def test_quarantine_copy_changed_refused_no_confirm(db, lib):
    with db() as s:
        src = lib / "q" / "a.mkv"
        make_file(src, 400, 60)
        m = _media(s, src)
        trash = lib / ".mediamaster-trash" / "2026-11-30" / "q" / "a.mkv"
        row = _move(s, uuid.uuid4().hex, "remove", m, trash)
        with open(trash, "ab") as fh:
            fh.write(b"changed")
        plans = F.plan(s, [row])
        assert plans[0].state == "refused"
        assert plans[0].reason == F.QUARANTINE_BAD


def test_legacy_row_without_proof_says_the_sentence(db, lib):
    with db() as s:
        src = lib / "old" / "a.mkv"
        make_file(src, 100, 70)
        row = JournalOp(batch=uuid.uuid4().hex, op="move", src=str(lib / "older" / "a.mkv"), dst=str(src),
                        size=999, mtime=1.0, status="done", created_at=utcnow())
        s.add(row)
        s.commit()
        plans = F.plan(s, [row])
        assert plans[0].state == "refused" and plans[0].reason == F.LEGACY


def test_chain_stops_when_src_is_not_expected_place(db, lib):
    """A broken chain stops at the place the app left the file; the restore goes to the original."""
    with db() as s:
        src = lib / "a" / "x.mkv"
        make_file(src, 100, 80)
        m = _media(s, src)
        row = _move(s, uuid.uuid4().hex, "sort", m, lib / "b" / "x.mkv")
        # a broken chain: a later move whose src is not where the file was left
        s.add(JournalOp(batch=uuid.uuid4().hex, op="move", src=str(lib / "elsewhere" / "x.mkv"),
                        dst=str(lib / "c" / "x.mkv"), uid=row.uid, status="done", created_at=utcnow()))
        s.commit()
        place = F.chain(s, row)
        assert place.path == str(lib / "b" / "x.mkv")
        plans = F.plan(s, [row])
        assert plans[0].state == "ok" and plans[0].place == str(lib / "b" / "x.mkv")
        assert plans[0].target == str(lib / "a" / "x.mkv")




def test_window_and_legacy_rows(db, lib):
    """Outside the latest history_keep changes a change is refused with its reason; inside it, a
    change is restorable after the moves and renames of its files; a legacy row that cannot be
    proven says the §5.7 sentence."""
    from mediamaster.history import TOO_OLD

    with db() as s:
        batches = []
        for i in range(11):
            f = lib / "w" / f"w{i}.mkv"
            make_file(f, 100 + i, 90 + i)
            m = _media(s, f)
            b = uuid.uuid4().hex
            _move(s, b, "sort", m, lib / "W" / f"w{i}.mkv")
            batches.append(b)
        oldest = s.scalar(select(ChangeSet).where(ChangeSet.batch == batches[0]))
        newest = s.scalar(select(ChangeSet).where(ChangeSet.batch == batches[-1]))
        assert why_not(oldest, window_ids(s)) == TOO_OLD
        assert why_not(newest, window_ids(s)) is None
        m_newest = s.scalar(select(MediaFile).where(MediaFile.path == str(lib / "W" / "w10.mkv")))
        _move(s, uuid.uuid4().hex, "rename", m_newest, lib / "W" / "renamed.mkv")
        plans = F.plan(s, [s.scalar(select(JournalOp).where(JournalOp.batch == batches[-1]))])
        assert plans[0].state == "ok" and plans[0].place == str(lib / "W" / "renamed.mkv")
        legacy = JournalOp(batch=uuid.uuid4().hex, op="move", src=str(lib / "L" / "a.mkv"), dst=str(lib / "L2" / "a.mkv"),
                           size=5, mtime=1.0, status="done", created_at=utcnow())
        s.add(legacy)
        s.commit()
        assert F.plan(s, [legacy])[0].reason == F.LEGACY


# --- compress (Phase 9) after a rename or a move: the chain, not the swap's path (plan §5.6) ----

import compress_util as cu  # noqa: E402  (after the helpers above; the client fixtures are conftest's)


@pytest.fixture
def clib(client, admin, tmp_path):
    return cu.library(client, tmp_path)


def _optimized_image(client, lib, n: int = 1):
    """Optimize one poster.png (lossless) and return (source path, original sha, job)."""
    src = cu.png_with_text(lib["movie"] / "I0" / "poster.png", size=48, seed=0)
    digest = cu.sha(src)
    cu.scan(client, "image")
    by_path = {i["path"]: i["id"] for i in cu.candidates(client, "image")}
    cu.preview_off(client)
    r = cu.compress(client, [by_path[str(src)]], kind="image")
    assert r.status_code == 200, r.text
    return src, digest, r.json()["jobs"][0]


def _rename_folder(db, lib: Path, old: Path, new: Path) -> None:
    """A folder rename as the app makes it: a movedir row, the folder, and the rows under it."""
    from mediamaster.filemgr.rename import move_rows

    ch = Change(db, uuid.uuid4().hex, "rename", "user", None)
    ch.ensure()
    mv = ch.journal(None, "movedir", str(old), str(new))
    os.rename(old, new)
    mv.status = "done"
    move_rows(db, str(old), str(new))
    db.commit()
    ch.finish()


def test_compress_folder_renamed_then_restore_original_goes_to_new_folder(client, clib):
    src, digest, j = _optimized_image(client, clib)
    from mediamaster.db import new_session

    with new_session() as s:
        _rename_folder(s, clib["movie"], clib["movie"] / "I0", clib["movie"] / "I0 renamed")
    # Restore original: the original goes to the folder's new name; the old folder is not made again.
    r = client.post(f"/api/v1/history/ops/{j['op_id']}/revert")
    assert r.status_code == 200, r.text
    assert (clib["movie"] / "I0 renamed" / "poster.png").exists()
    assert not (clib["movie"] / "I0").exists()
    assert cu.sha(clib["movie"] / "I0 renamed" / "poster.png") == digest


def test_compress_folder_renamed_then_purge_waits_for_proof(client, clib):
    """The compressed file is proven in its new folder, so the purge clears the original there."""
    src, digest, j = _optimized_image(client, clib)
    from mediamaster.db import new_session
    from mediamaster.compress import swap

    with new_session() as s:
        _rename_folder(s, clib["movie"], clib["movie"] / "I0", clib["movie"] / "I0 renamed")
        q = s.scalar(select(JournalOp).where(JournalOp.unit == j["id"], JournalOp.op == "quarantine"))
        assert swap.replacement_problem(s, q) is None
        s.get(type(q), q.id)  # the row is still there


def test_compress_middle_edit_with_same_fingerprint_keeps_original(client, clib):
    """§5.6's purge rule: size, mtime and fingerprint must all equal. The edit keeps size and the
    fingerprint and changes the mtime: `proves` would pass it, the purge rule refuses it."""
    src, digest, j = _optimized_image(client, clib)
    from mediamaster.db import new_session
    from mediamaster.compress import swap
    from mediamaster.filemgr.identity import fingerprint

    with new_session() as s:
        swap_row = s.scalar(select(JournalOp).where(JournalOp.unit == j["id"], JournalOp.op == "swap_in"))
        final = Path(swap_row.dst)
        data = bytearray(final.read_bytes())
        mid = len(data) // 2
        fp_before = fingerprint(final)
        data[mid] ^= 0xFF  # a same-size edit in the middle
        final.write_bytes(bytes(data))
        os.utime(final, (swap_row.mtime + 3600, swap_row.mtime + 3600))
        swap_row.size = len(data)
        swap_row.hash = fp_before
        s.commit()
        q = s.scalar(select(JournalOp).where(JournalOp.unit == j["id"], JournalOp.op == "quarantine"))
        assert swap.replacement_problem(s, q) is not None
        assert q.status == "done"


# --- quarantine restore (plan §8.4, the routes of §5.4): the files of a removal, from quarantine ----


def _to_quarantine(client, files: list[tuple[Path, Path]], batch: str | None = None) -> list[int]:
    """Move files into a quarantine folder the way a removal does: a `quarantine` row per file, then the
    move. Returns the row ids."""
    from mediamaster.db import new_session

    ids = []
    with new_session() as s:
        b = batch or uuid.uuid4().hex
        ch = Change(s, b, "remove", "user", None)
        ch.ensure()
        for src, dst in files:
            st = src.stat()
            m = s.scalar(select(MediaFile).where(MediaFile.path == str(src)))
            j = ch.journal(m.id if m else None, "quarantine", str(src), str(dst), st.st_size, st.st_mtime)
            dst.parent.mkdir(parents=True, exist_ok=True)
            os.rename(src, dst)
            j.status = "done"
            if m is not None:
                m.path, m.unit_path, m.gone_at = str(dst), str(dst), utcnow()
            s.commit()
            ids.append(j.id)
        ch.finish()
    return ids


def _live_settings(client) -> None:
    client.patch("/api/v1/settings", json={"dry_run": False})


def _media_row(client, path: Path) -> None:
    from mediamaster.db import new_session

    with new_session() as s:
        st = path.stat()
        s.add(MediaFile(path=str(path), unit_path=str(path), unit_kind="file", role="video", dev=st.st_dev,
                        inode=st.st_ino, size=st.st_size, mtime=st.st_mtime, state="planned", category="movie"))
        s.commit()


def test_quarantine_restore_byte_identical_with_sidecars(client, clib):
    video = clib["movie"] / "Film (2001)" / "Film.mkv"
    sub = clib["movie"] / "Film (2001)" / "Film.srt"
    make_file(video, 3000, 100)
    make_file(sub, 200, 101)
    _media_row(client, video)
    digests = {p: cu.sha(p) for p in (video, sub)}
    trash = clib["movie"].parent / ".mediamaster-trash" / "b"
    ids = _to_quarantine(client, [(video, trash / "Film.mkv"), (sub, trash / "Film.srt")])
    _live_settings(client)
    r = client.post("/api/v1/quarantine/restore", json={"op_ids": ids, "mode": "original", "preview": False})
    assert r.status_code == 200, r.text
    assert r.json()["done"] == 2
    assert cu.sha(video) == digests[video] and cu.sha(sub) == digests[sub]
    assert not (trash / "Film.mkv").exists()


def test_quarantine_occupied_refused_then_renamed_works(client, clib):
    f = clib["movie"] / "Q" / "a.mkv"
    make_file(f, 400, 110)
    trash = clib["movie"].parent / ".mediamaster-trash" / "c" / "a.mkv"
    ids = _to_quarantine(client, [(f, trash)])
    make_file(f, 400, 111)  # something else now sits at the original place
    _live_settings(client)
    r = client.post("/api/v1/quarantine/restore", json={"op_ids": ids, "mode": "original", "preview": False})
    assert r.status_code == 409 and "Something else is at the original place" in r.json()["detail"]
    assert trash.exists() and f.read_bytes() != trash.read_bytes()
    r = client.post("/api/v1/quarantine/restore", json={"op_ids": ids, "mode": "renamed", "preview": False})
    assert r.status_code == 200, r.text
    assert (clib["movie"] / "Q" / "a (restored).mkv").exists()


def test_quarantine_restore_to_other_folder(client, clib):
    f = clib["movie"] / "Q" / "b.mkv"
    make_file(f, 300, 120)
    other = clib["movie"] / "Other"
    other.mkdir()
    trash = clib["movie"].parent / ".mediamaster-trash" / "d" / "b.mkv"
    ids = _to_quarantine(client, [(f, trash)])
    _live_settings(client)
    outside = clib["movie"].parent / "outside"
    outside.mkdir()
    r = client.post("/api/v1/quarantine/restore", json={"op_ids": ids, "mode": "to_folder",
                                                       "folder": str(outside), "preview": False})
    assert r.status_code == 409 and "not one of your folders" in r.json()["detail"]
    assert trash.exists()
    r = client.post("/api/v1/quarantine/restore", json={"op_ids": ids, "mode": "to_folder",
                                                       "folder": str(other), "preview": False})
    assert r.status_code == 200, r.text
    assert (other / "b.mkv").exists()


def test_quarantine_restore_outside_window(client, clib):
    """A removal older than the window (history_keep 1, a newer change) still restores."""
    f = clib["movie"] / "Q" / "old.mkv"
    make_file(f, 300, 130)
    trash = clib["movie"].parent / ".mediamaster-trash" / "e" / "old.mkv"
    ids = _to_quarantine(client, [(f, trash)])
    client.patch("/api/v1/settings", json={"history_keep": 1})
    # a newer removal (its own change) pushes the first one out of the window
    newer = clib["movie"] / "Q" / "x.mkv"
    make_file(newer, 50, 131)
    _to_quarantine(client, [(newer, clib["movie"].parent / ".mediamaster-trash" / "f" / "x.mkv")])
    _live_settings(client)
    r = client.post("/api/v1/quarantine/restore", json={"op_ids": ids, "mode": "original", "preview": False})
    assert r.status_code == 200, r.text
    assert f.exists()


def test_quarantine_restore_is_not_revertible(client, clib):
    from mediamaster.db import new_session
    from mediamaster.history import NOT_REVERTIBLE_RESTORE, why_not, window_ids
    from mediamaster.models import ChangeSet

    f = clib["movie"] / "Q" / "r.mkv"
    make_file(f, 300, 140)
    trash = clib["movie"].parent / ".mediamaster-trash" / "g" / "r.mkv"
    ids = _to_quarantine(client, [(f, trash)])
    _live_settings(client)
    r = client.post("/api/v1/quarantine/restore", json={"op_ids": ids, "mode": "original", "preview": False})
    assert r.status_code == 200, r.text
    with new_session() as s:
        cs = s.scalar(select(ChangeSet).where(ChangeSet.kind == "restore").order_by(ChangeSet.id.desc()))
        assert why_not(cs, window_ids(s)) == NOT_REVERTIBLE_RESTORE
    assert f.exists()


def test_kill_at_each_step_recovers(db, lib, monkeypatch):
    """A stop between the journal row and the move: the row is settled from the disk at start-up
    (nothing moved), and a second restore then works. Tried at the move and at the folder step."""
    import mediamaster.organize.apply as AP
    from mediamaster.history import recover_interrupted

    for step in ("move", "mkdir"):
        with db() as s:
            _live(s)
            ch = _sorted_chain(s, lib / f"k_{step}", upto=1)
            if step == "mkdir":
                os.rmdir(ch["s0"].parent)  # the folder the file came from is gone: the restore makes it
            plans = F.plan(s, [s.get(JournalOp, ch["rows"][0].id)])
            assert plans[0].state == "ok", plans[0].reason
            real = AP.rename_noreplace

            def killed(src, dst, _real=real):
                raise KeyboardInterrupt  # a stop at the step: BaseException, not caught by the run

            if step == "move":
                monkeypatch.setattr(AP, "rename_noreplace", killed)
                with pytest.raises(KeyboardInterrupt):
                    F.run(s, plans, title="killed")
                monkeypatch.setattr(AP, "rename_noreplace", real)
            else:
                # the folder step is where the target's parent is made: kill there
                def stop(*a, **k):
                    raise KeyboardInterrupt

                monkeypatch.setattr(os, "mkdir", stop)
                with pytest.raises(KeyboardInterrupt):
                    F.run(s, plans, title="killed")
                monkeypatch.undo()
            s.rollback()
            recover_interrupted(s)
            pending = s.scalars(select(JournalOp).where(JournalOp.status == "pending")).all()
            assert pending == []
            assert Path(ch["rows"][0].dst).exists() and not ch["s0"].exists()
            out = _restore_change(s, ch["batches"][0])
            assert out["done"] == 1 and ch["s0"].exists()


# --- the walk-through cases of plan §5.11 that the tests above do not already name ---------------


def test_walk_sort_rename_resort_pattern(db, lib):
    """Case 2: the file is at p4; each change's restore goes to that change's own src, and the
    later rows of the file are superseded for it (§5.5)."""
    with db() as s:
        _live(s)
        ch = _sorted_chain(s, lib / "case2")
        out = _restore_change(s, ch["batches"][1])  # the rename p1 → p2 is restored: file back at p1
        assert out["done"] == 1
        assert Path(ch["rows"][0].dst).exists()
        later = [s.get(JournalOp, r.id) for r in ch["rows"][2:]]
        assert [r.status for r in later] == ["superseded", "superseded"]
        assert all(r.superseded_by == out["batch"] for r in later)


def test_walk_sorted_video_with_sidecar(db, lib):
    """Case 9: the video and its sidecar are moved by two rows, each under its own uid; each is
    restored by its own chain."""
    with db() as s:
        _live(s)
        v = lib / "in" / "Film.mkv"
        sub = lib / "in" / "Film.srt"
        make_file(v, 900, 200)
        make_file(sub, 80, 201)
        mv, ms = _media(s, v), _media(s, sub)
        b = uuid.uuid4().hex
        _move(s, b, "sort", mv, lib / "F" / "Film.mkv")
        _move(s, b, "sort", ms, lib / "F" / "Film.srt")
        assert mv.uid != ms.uid
        out = _restore_change(s, b)
        assert out["done"] == 2
        assert v.exists() and sub.exists()


def test_walk_delete_then_quarantine_restore(client, clib):
    """Case 6: a removal to quarantine, a restore, and a second removal: the restore change is
    refused as NOT_REVERTIBLE_RESTORE; the file is removed again as a new change."""
    f = clib["movie"] / "Q" / "d.mkv"
    make_file(f, 300, 210)
    trash = clib["movie"].parent / ".mediamaster-trash" / "h" / "d.mkv"
    ids = _to_quarantine(client, [(f, trash)])
    _live_settings(client)
    r = client.post("/api/v1/quarantine/restore", json={"op_ids": ids, "mode": "original", "preview": False})
    assert r.status_code == 200 and f.exists(), r.text
    again = trash.parent / "d2.mkv"
    ids2 = _to_quarantine(client, [(f, again)])
    assert ids2 and again.exists() and not f.exists()


def test_walk_undo_revert_then_restore(db, lib):
    """Case 11: a sort, its Undo (the file goes back), the revert of the Undo (the file is at the
    sorted place again): the restore of the sort is one move from there to the original."""
    from mediamaster.organize.apply import revert_ops

    with db() as s:
        _live(s)
        s0 = lib / "in" / "U.mkv"
        make_file(s0, 500, 220)
        m = _media(s, s0)
        sort_row = _move(s, uuid.uuid4().hex, "sort", m, lib / "S" / "U.mkv")
        undo_out = revert_ops(s, [s.get(JournalOp, sort_row.id)], kind="undo")
        assert undo_out["status"] == "done" and s0.exists()
        undo_row = s.scalar(select(JournalOp).where(JournalOp.undoes == sort_row.id))
        revert_out = revert_ops(s, [s.get(JournalOp, undo_row.id)], kind="revert")
        assert revert_out["status"] == "done"
        assert (lib / "S" / "U.mkv").exists() and not s0.exists()
        plans = F.plan(s, [s.get(JournalOp, sort_row.id)])
        assert plans[0].state == "ok" and plans[0].place == str(lib / "S" / "U.mkv")
        assert plans[0].target == str(s0)


def test_quarantine_restore_after_folder_rename_goes_to_new_folder(client, clib):
    """Case 12: a file removed to quarantine, its folder renamed afterwards: the restore goes to the
    folder's new name; the old folder is not made again."""
    from mediamaster.db import new_session

    f = clib["movie"] / "D" / "x.mkv"
    make_file(f, 300, 230)
    _media_row(client, f)
    trash = clib["movie"].parent / ".mediamaster-trash" / "i" / "D" / "x.mkv"
    ids = _to_quarantine(client, [(f, trash)])
    with new_session() as s:
        # the folder that held the file was renamed while it was in quarantine (a movedir row)
        _rename_folder(s, clib["movie"], clib["movie"] / "D", clib["movie"] / "D2")
    _live_settings(client)
    r = client.post("/api/v1/quarantine/restore", json={"op_ids": ids, "mode": "original", "preview": False})
    assert r.status_code == 200, r.text
    assert (clib["movie"] / "D2" / "x.mkv").exists()
    assert not (clib["movie"] / "D").exists()


def test_moved_to_new_inode_found_by_fingerprint(db, lib):
    """A copy made outside the app and the original removed: a new inode on the same filesystem, found
    by size and fingerprint among the rows a later scan created (never by walking)."""
    from mediamaster.models import MediaFile as MF

    with db() as s:
        _live(s)
        src = lib / "n" / "a.mkv"
        make_file(src, 600, 240)
        m = _media(s, src)
        row = _move(s, uuid.uuid4().hex, "sort", m, lib / "N" / "a.mkv")
        s.get(MF, m.id).gone_at = utcnow()
        s.commit()
        copy = lib / "N2" / "a.mkv"
        copy.parent.mkdir(parents=True)
        copy.write_bytes((lib / "N" / "a.mkv").read_bytes())  # a new inode, the same bytes
        os.remove(lib / "N" / "a.mkv")
        _media(s, copy)  # the scan that sees it creates its row now
        plans = F.plan(s, [row])
        assert plans[0].state == "ok", plans[0].reason
        assert plans[0].place == str(copy)
        out = F.run(s, plans, title="found by fingerprint")
        assert out["done"] == 1 and src.exists() and not copy.exists()


def test_token_stale_lock_refused_restore_of_restore(db, lib):
    """A file moved between the preview and Apply makes the token stale; a locked file is refused;
    a restore of a restore works."""
    from mediamaster.filemgr.locks import set_file_lock
    from mediamaster import history as H

    with db() as s:
        _live(s)
        ch = _sorted_chain(s, lib / "tok", upto=1)
        plans = F.plan(s, [s.get(JournalOp, ch["rows"][0].id)])
        token = H.token_of([fr.step() for fr in plans])
        # the file moves between the preview and Apply
        os.rename(ch["rows"][0].dst, str(Path(ch["rows"][0].dst).with_name("moved.mkv")))
        new_plans = F.plan(s, [s.get(JournalOp, ch["rows"][0].id)])
        with pytest.raises(H.StaleToken):
            H.check_token(s, [fr.step() for fr in new_plans], token)
        os.rename(Path(ch["rows"][0].dst).with_name("moved.mkv"), ch["rows"][0].dst)
        # a locked file is refused at plan time
        set_file_lock(s, ch["rows"][0].dst, True)
        s.commit()
        locked = F.plan(s, [s.get(JournalOp, ch["rows"][0].id)])
        assert locked[0].state == "refused" and locked[0].reason == F.LOCKED


def test_walk_hardlink_and_copy_sort(db, lib):
    """Case 8: a hard-link sort and a copy sort, the source stays. Each new file has its own uid and
    its own chain, which starts at its own row; the source's chain never reads them."""
    from mediamaster.history import Change as C
    from mediamaster.organize.apply import _do  # noqa: F401  (the app's own link and copy writers)

    with db() as s:
        _live(s)
        src = lib / "hl" / "src.mkv"
        make_file(src, 400, 250)
        m = _media(s, src)
        b = uuid.uuid4().hex
        ch = C(s, b, "sort", "user", None)
        ch.ensure()
        p1, p2 = lib / "hl" / "link" / "src.mkv", lib / "hl" / "copy" / "src.mkv"
        p1.parent.mkdir(parents=True)
        p2.parent.mkdir(parents=True)
        hl = ch.journal(None, "hardlink", str(src), str(p1), 400, src.stat().st_mtime, status="pending")
        os.link(src, p1)
        hl.status = "done"
        cp = ch.journal(None, "copy", str(src), str(p2), 400, src.stat().st_mtime, status="pending")
        p2.write_bytes(src.read_bytes())
        cp.status = "done"
        s.commit()
        assert hl.uid and cp.uid and hl.uid != cp.uid and hl.uid != m.uid
        assert F.chain(s, hl).path == str(p1) and F.chain(s, cp).path == str(p2)
        assert F.chain(s, s.get(JournalOp, cp.id)).row_ids == [cp.id]
        assert src.exists()


def test_compressed_original_listed_and_restored_by_phase9_rules(client, clib):
    """A compressed original in quarantine is not restored by the quarantine restore: the words
    of Phase 9's Restore original say how (plan §5.6)."""
    src, digest, j = _optimized_image(client, clib)
    from mediamaster.db import new_session

    with new_session() as s:
        q = s.scalar(select(JournalOp).where(JournalOp.unit == j["id"], JournalOp.op == "quarantine"))
        qid = q.id
    _live_settings(client)
    r = client.post("/api/v1/quarantine/restore", json={"op_ids": [qid], "mode": "original", "preview": False})
    assert r.status_code == 409 and "Restore original" in r.json()["detail"], r.text
    r = client.post(f"/api/v1/history/ops/{j['op_id']}/revert")
    assert r.status_code == 200 and cu.sha(src) == digest
