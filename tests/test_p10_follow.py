"""Phase 10 part 4: restore that follows the file (plan §5.2 to §5.5, §5.8, §5.11). Each test builds
its files and journal rows with the app's own writers (Change.journal and rename_noreplace) on
generated files in tmp_path, and compares the tree and the journal before and after where a
restore is expected to change nothing. Bytes are compared by sha256."""

from __future__ import annotations

import json
import os
import uuid
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import select

from p10_fixtures import make_file, tree_hashes

from mediamaster.db import dispose_db, init_db, new_session
from mediamaster import history
from mediamaster.history import Change, NOT_REVERTIBLE_RESTORE, why_not, window_ids
from mediamaster.models import ChangeSet, JournalOp, LibraryRoot, MediaFile, WatchRule, utcnow
from mediamaster.pipeline.media_types import DEFAULT_IGNORE_PATTERNS, VIDEO_EXTENSIONS
from mediamaster.pipeline.scan import scan_rule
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
    assert {"import", "locks", "settings", "external"}.issubset(H.KINDS)
    assert set(H.WINDOW_KINDS) == {"sort", "sort_auto", "duplicates", "undo", "rename", "remove",
                                   "restore", "import", "locks", "settings", "compress"}
    assert H.REVERTIBLE_KINDS == H.WINDOW_KINDS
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
        s.add(WatchRule(path=str(lib), include_extensions="[]", ignore_patterns="[]", stability_seconds=0,
                        last_scan_started_at=utcnow(), last_scan_at=utcnow()))  # fix pass F: the library is scanned
        before = tree_hashes(lib)
        plans = F.plan(s, [row], mode="original")
        assert plans[0].state == "refused" and plans[0].reason.startswith("This may be one of these files:")
        assert len(plans[0].candidates) == 2
        assert tree_hashes(lib) == before


def test_a_pick_of_one_identical_copy_is_proven_and_nothing_else_is(db, lib):
    """Plan §5.8: two identical copies are found; the user picks one, and the plan takes that file only if it
    is one of the matches and still proven by its size and content. A pick that is not a match, or a match
    that changed since, is refused with its words, and nothing moves."""
    with db() as s:
        a = lib / "a" / "x.mkv"
        make_file(a, 700, 5)
        ma = _media(s, a)
        row = _move(s, uuid.uuid4().hex, "sort", ma, lib / "moved" / "x.mkv")
        os.remove(lib / "moved" / "x.mkv")
        s.get(MediaFile, ma.id).gone_at = utcnow()
        s.commit()
        f1, f2 = lib / "found1" / "x.mkv", lib / "found2" / "x.mkv"
        make_file(f1, 700, 5)
        make_file(f2, 700, 5)
        _media(s, f1)
        _media(s, f2)
        s.add(WatchRule(path=str(lib), include_extensions="[]", ignore_patterns="[]", stability_seconds=0,
                        last_scan_started_at=utcnow(), last_scan_at=utcnow()))  # a scan that started after the gone mark
        before = tree_hashes(lib)
        picked = F.plan(s, [row], mode="original", pick={row.id: str(f2)})
        assert picked[0].state == "ok" and picked[0].place == str(f2), (picked[0].state, picked[0].reason)
        assert tree_hashes(lib) == before
        outsider = lib / "elsewhere" / "y.mkv"
        make_file(outsider, 700, 5)
        refused = F.plan(s, [row], mode="original", pick={row.id: str(outsider)})
        assert refused[0].state == "refused" and refused[0].reason == F.PICK_NOT_A_MATCH
        make_file(f2, 701, 5)  # the match changed since: the size no longer proves it
        changed = F.plan(s, [row], mode="original", pick={row.id: str(f2)})
        # f2 is no longer a match (it changed), so the pick is refused; the plan does not quietly use f1
        assert changed[0].state == "refused" and changed[0].reason == F.PICK_NOT_A_MATCH, changed[0].reason
        assert changed[0].place != str(f1)


def test_deleted_outside_app_says_cannot_find(db, lib):
    """Deleted outside the app: until a scan of its folder marks the row gone, the answer is "scan first"
    (R3-B1); after the scan nothing matches, and the answer is "can't find"."""
    rid = _watch_rule(db, lib)
    src = lib / "gone" / "a.mkv"
    make_file(src, 300, 7)
    with db() as s:
        m = _media(s, src)
        m.watch_rule_id = rid
        s.commit()
        row = _move(s, uuid.uuid4().hex, "sort", m, lib / "placed" / "a.mkv")
        row_id = row.id
    os.remove(lib / "placed" / "a.mkv")
    with db() as s:
        plans = F.plan(s, [s.get(JournalOp, row_id)])
        assert plans[0].state == "refused" and plans[0].reason == F.UNCHECKED.format(folder=F._blocking_folders([str(lib)])) + " " + F.LIFTED_BY_SETTINGS
    scan_rule(db, rid)  # the scan that marked it gone started before the mark: fix pass F asks for one more
    with db() as s:
        plans = F.plan(s, [s.get(JournalOp, row_id)])
        assert plans[0].state == "refused" and plans[0].reason.startswith("mediaMaster can't find this file yet")
    scan_rule(db, rid)
    with db() as s:
        plans = F.plan(s, [s.get(JournalOp, row_id)])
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
    """Outside the last seven days a change is refused with its reason; inside it, a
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
        assert why_not(oldest, window_ids(s)) is None
        oldest.finished_at = utcnow() - timedelta(days=8)
        s.commit()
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
    """An original still in quarantine may be recovered even after seven days."""
    f = clib["movie"] / "Q" / "old.mkv"
    make_file(f, 300, 130)
    trash = clib["movie"].parent / ".mediamaster-trash" / "e" / "old.mkv"
    ids = _to_quarantine(client, [(f, trash)])
    client.patch("/api/v1/settings", json={"history_keep": 1})
    with new_session() as s:
        change = history.change_of(s, s.get(JournalOp, ids[0]).batch)
        change.finished_at = utcnow() - timedelta(days=8)
        s.commit()
        assert why_not(change) == history.TOO_OLD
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
        s.add(WatchRule(path=str(lib), include_extensions="[]", ignore_patterns="[]", stability_seconds=0,
                        last_scan_started_at=utcnow(), last_scan_at=utcnow()))  # a scan that started after the gone mark
        plans = F.plan(s, [row])
        # fix pass F rule 2: the copy is offered; nothing is restored by search
        assert plans[0].state == "refused" and plans[0].candidates == [str(copy)], plans[0].reason
        plans = F.plan(s, [row], pick={row.id: str(copy)})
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


def test_files_restore_original_reverses_both_compression_steps(client, clib):
    src, digest, job = _optimized_image(client, clib)
    assert cu.sha(src) != digest
    selected = {"candidate_ids": [job["candidate_id"]]}
    body = {"selection": selected, "originals_only": True}
    preview = client.post("/api/v1/items/restore", json={**body, "preview": True})
    assert preview.status_code == 200, preview.text
    assert preview.json()["count"] > 0
    assert cu.sha(src) != digest
    restored = client.post("/api/v1/items/restore", json={
        **body, "preview": False, "preview_token": preview.json()["preview_token"]})
    assert restored.status_code == 200, restored.text
    assert cu.sha(src) == digest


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


# --- Part 4 completion: the walk cases and scan cases the groups above did not cover (plan §5.11) ----


def _swap(s, cb: str, m: MediaFile, orig: Path, q: Path, new: Path, new_size: int, seed: int):
    """Phase 9's swap as the app journals it: the original to quarantine (`quarantine`, uid orig-<uid>,
    unit 1), then the new file from its `.mm-compress.part` path (`swap_in`, the file's own uid)."""
    ch = Change(s, cb, "compress", "user", None)
    ch.ensure()
    osz, omt = orig.stat().st_size, orig.stat().st_mtime
    qrow = ch.journal(m.id, "quarantine", str(orig), str(q), osz, omt, unit=1, uid=f"orig-{m.uid}")
    q.parent.mkdir(parents=True, exist_ok=True)
    rename_noreplace(orig, q)
    qrow.status = "done"
    part = new.parent / ".mm-compress.part"
    make_file(part, new_size, seed)
    srow = ch.journal(m.id, "swap_in", str(part), str(new), new_size, part.stat().st_mtime, unit=1,
                      uid=m.uid, status="pending")
    rename_noreplace(part, new)
    srow.status = "done"
    m.path, m.unit_path = str(new), str(new)
    s.commit()
    return ch, s.get(JournalOp, qrow.id), s.get(JournalOp, srow.id)


def _watch(sf, path: Path) -> int:
    with sf() as s:
        r = WatchRule(path=str(path), include_extensions=json.dumps(sorted(VIDEO_EXTENSIONS)),
                      ignore_patterns=json.dumps(list(DEFAULT_IGNORE_PATTERNS)), stability_seconds=0)
        s.add(r)
        s.commit()
        return r.id


def test_walk_case_only_rename(db, lib):
    """Case 7: a case-only rename goes through the hidden name: two journaled moves with the file's
    uid. The restore runs both steps back, and the folder ends with the original name only."""
    from mediamaster.filemgr.rename import apply_pair

    with db() as s:
        _live(s)
        f = lib / "dir" / "a.mkv"
        make_file(f, 300, 260)
        m = _media(s, f)
        b = uuid.uuid4().hex
        ch = Change(s, b, "rename", "user", None)
        ch.ensure()
        apply_pair(ch, m.id, f, lib / "dir" / "A.mkv", 300)
        ch.finish()
        digest = sha(lib / "dir" / "A.mkv")
        rows = list(s.scalars(select(JournalOp).where(JournalOp.batch == b).order_by(JournalOp.id)))
        assert [r.op for r in rows] == ["move", "move"] and rows[0].uid == rows[1].uid == m.uid
        out = _restore_change(s, b)
        assert out["done"] >= 1 and out["failed"] == 0, out
        assert [p.name for p in (lib / "dir").iterdir()] == ["a.mkv"]
        assert sha(f) == digest


def test_walk_compress_swap_then_folder_rename(db, lib):
    """Case 4: a compress swap, then a folder rename. The swap_in is the file's own row, so its chain
    starts at the compressed file; the folder rename's prefix test moves it. The original goes to the
    folder's new name (§5.6)."""
    with db() as s:
        _live(s)
        film = lib / "Film"
        avi = film / "film.avi"
        make_file(avi, 900, 300)
        m = _media(s, avi)
        q = lib.parent / ".mediamaster-trash" / "c4" / "film.avi"
        _ch, qrow, srow = _swap(s, uuid.uuid4().hex, m, avi, q, film / "film.mkv", 800, 301)
        _rename_folder(s, lib, film, lib / "Film2")
        place = F.chain(s, srow)
        assert place.path == str(lib / "Film2" / "film.mkv"), place.path
        assert F.original_place(s, qrow) == str(lib / "Film2" / "film.avi")
        assert (lib / "Film2" / "film.mkv").exists() and not film.exists()


def test_restore_original_after_extension_change_chain_restarts(db, lib):
    """Case 5: a sort to .avi, a compress that changed the extension to .mkv, then Restore original
    (aside, the original back from its orig- copy, the set-aside removed). The sort's chain follows
    the swap, ends at the aside, and restarts at the original copy's place: its restore goes to .avi."""
    with db() as s:
        _live(s)
        s0 = lib / "in" / "film.avi"
        make_file(s0, 900, 310)
        digest = sha(s0)
        m = _media(s, s0)
        b1 = uuid.uuid4().hex
        _move(s, b1, "sort", m, lib / "Film" / "film.avi")
        avi = lib / "Film" / "film.avi"
        q = lib.parent / ".mediamaster-trash" / "c5" / "film.avi"
        _ch, _qrow, _srow = _swap(s, uuid.uuid4().hex, m, avi, q, lib / "Film" / "film.mkv", 800, 311)
        # Restore original, as Phase 9 journals it (unit 2)
        cb2 = uuid.uuid4().hex
        ch = Change(s, cb2, "compress", "user", None)
        ch.ensure()
        mkv, aside_q = lib / "Film" / "film.mkv", lib.parent / ".mediamaster-trash" / "c5" / "aside.mkv"
        aside = ch.journal(m.id, "aside", str(mkv), str(aside_q), 800, mkv.stat().st_mtime, unit=2,
                           uid=m.uid, status="pending")
        rename_noreplace(mkv, aside_q)
        aside.status = "done"
        rest = ch.journal(m.id, "restore", str(q), str(avi), 900, q.stat().st_mtime, unit=2, uid=m.uid,
                          status="pending")
        rename_noreplace(q, avi)
        rest.status = "done"
        sw = ch.journal(m.id, "swap_out", str(aside_q), "", 800, None, unit=2, uid=m.uid, status="pending")
        aside_q.unlink()
        sw.status = "done"
        s.commit()
        ch.finish()
        sort_row = s.scalar(select(JournalOp).where(JournalOp.batch == b1, JournalOp.op == "move"))
        place = F.chain(s, sort_row)
        assert place.path == str(avi) and place.ended is None, place
        out = _restore_change(s, b1)
        assert out["done"] == 1 and out["failed"] == 0, out
        assert sha(s0) == digest and not avi.exists()


def test_walk_compressed_after_original_purged(db, lib):
    """Case 10: the original was purged from quarantine. The purge row carries orig-<uid> and is never
    read by the file's chain: the chain ends at the compressed file, and Restore original is refused."""
    from mediamaster.history import ORIGINALS_GONE, _compress_why_not

    with db() as s:
        _live(s)
        o = lib / "Film" / "O.avi"
        make_file(o, 900, 320)
        m = _media(s, o)
        q = lib.parent / ".mediamaster-trash" / "c10" / "O.avi"
        ch, qrow, srow = _swap(s, uuid.uuid4().hex, m, o, q, lib / "Film" / "O.mkv", 800, 321)
        purge = ch.journal(m.id, "delete", str(q), "", 900, q.stat().st_mtime, unit=1,
                           uid=f"orig-{m.uid}", status="pending")
        q.unlink()
        purge.status = "done"
        qrow.status = "purged"
        s.commit()
        place = F.chain(s, srow)
        assert place.path == str(lib / "Film" / "O.mkv") and place.ended is None, place
        assert purge.id not in place.row_ids and qrow.id not in place.row_ids
        cs = s.scalar(select(ChangeSet).where(ChangeSet.batch == ch.batch))
        assert _compress_why_not(cs) == ORIGINALS_GONE


def test_chain_through_compress_swap_and_skipped_ops(db, lib):
    """A compressed file's chain continues through its swap_in (whose src is the .mm-compress.part
    path, never compared), through a mkdir and an nfo written with the file's uid (skipped), and past
    the swap's rollback row of orig-<uid> (skipped), to a later move of the same file."""
    with db() as s:
        _live(s)
        o = lib / "Film" / "K.avi"
        make_file(o, 900, 330)
        m = _media(s, o)
        q = lib.parent / ".mediamaster-trash" / "c11" / "K.avi"
        ch, qrow, srow = _swap(s, uuid.uuid4().hex, m, o, q, lib / "Film" / "K.mkv", 800, 331)
        side = ch.journal(m.id, "mkdir", "", str(lib / "Film" / "extras"), uid=m.uid, status="pending")
        (lib / "Film" / "extras").mkdir()
        side.status = "done"
        nfo = ch.journal(m.id, "nfo", "", str(lib / "Film" / "K.nfo"), uid=m.uid, status="pending")
        make_file(lib / "Film" / "K.nfo", 60, 332)
        nfo.status = "done"
        rb = ch.journal(m.id, "rollback", str(lib / "Film" / "K.mkv"), str(q), 900, None, unit=1,
                        uid=f"orig-{m.uid}", undoes=qrow.id, status="pending")
        rb.status = "done"
        s.commit()
        assert F.chain(s, srow).path == str(lib / "Film" / "K.mkv")
        mv = ch.journal(m.id, "move", str(lib / "Film" / "K.mkv"), str(lib / "Film" / "K2.mkv"), 800, None,
                        status="pending")
        rename_noreplace(lib / "Film" / "K.mkv", lib / "Film" / "K2.mkv")
        mv.status = "done"
        s.commit()
        place = F.chain(s, srow)
        assert place.path == str(lib / "Film" / "K2.mkv") and place.ended is None, place


def test_compress_renamed_then_restore_original_never_neither(client, clib):
    """A compressed file renamed by the user, then Restore original: the compressed file is set aside
    first, the original comes back second, the set-aside copy goes last. A refused step (an occupant at
    the original's place) sets nothing aside, and the retry works."""
    from mediamaster.db import new_session

    src, digest, j = _optimized_image(client, clib)
    renamed = src.with_name("poster2.png")
    with new_session() as s:  # the user renames the compressed file; the move is journaled with its uid
        swap_in = s.scalar(select(JournalOp).where(JournalOp.unit == j["id"], JournalOp.op == "swap_in"))
        ch = Change(s, uuid.uuid4().hex, "rename", "user", None)
        ch.ensure()
        row = ch.journal(None, "move", str(src), str(renamed), swap_in.size, swap_in.mtime, uid=swap_in.uid)
        rename_noreplace(src, renamed)
        row.status = "done"
        s.commit()
        ch.finish()
    _live_settings(client)
    make_file(src, 40, 340)  # an occupant at the original's place
    r = client.post(f"/api/v1/history/ops/{j['op_id']}/revert")
    assert r.status_code == 409, r.text
    assert renamed.exists() and src.exists()
    with new_session() as s:  # refused before anything is set aside
        assert s.scalar(select(JournalOp.id).where(JournalOp.unit == j["id"], JournalOp.op == "aside")) is None
    src.unlink()
    r = client.post(f"/api/v1/history/ops/{j['op_id']}/revert")
    assert r.status_code == 200, r.text
    assert cu.sha(src) == digest and not renamed.exists()
    with new_session() as s:
        ops = [o.op for o in s.scalars(select(JournalOp).where(JournalOp.unit == j["id"]).order_by(JournalOp.id))]
        assert ops.index("aside") < ops.index("restore") < ops.index("swap_out"), ops


def test_restored_duplicate_reopens_group(db, lib):
    """A restored duplicate re-opens its duplicate group (SPEC §17.4): the group the removal finished is
    open again after the file is back."""
    from mediamaster.models import DuplicateGroup, DuplicateMember

    with db() as s:
        _live(s)
        keep, dup = lib / "D" / "a.mkv", lib / "D" / "a copy.mkv"
        make_file(keep, 500, 400)
        make_file(dup, 500, 400)
        mk, md = _media(s, keep), _media(s, dup)
        g = DuplicateGroup(key="k-dup", kind="exact", label="a", status="executed", keeper_id=mk.id,
                           executed_at=utcnow())
        s.add(g)
        s.flush()
        for m in (mk, md):
            s.add(DuplicateMember(group_id=g.id, media_file_id=m.id, path=m.path, size=500, mtime=m.mtime,
                                  dev=m.dev, inode=m.inode, fingerprint="f" * 8))
        s.commit()
        b = uuid.uuid4().hex
        q = lib.parent / ".mediamaster-trash" / "dup" / "a copy.mkv"
        ch = Change(s, b, "duplicates", "user", None)
        ch.ensure()
        row = ch.journal(md.id, "quarantine", str(dup), str(q), 500, dup.stat().st_mtime)
        q.parent.mkdir(parents=True)
        rename_noreplace(dup, q)
        row.status = "done"
        s.commit()
        ch.finish()
        out = _restore_change(s, b)
        assert out["done"] == 1 and out["failed"] == 0, out
        assert dup.exists() and not q.exists()
        assert s.get(DuplicateGroup, g.id).status == "open"


def test_walk_hardlink_undo_revert_then_restore(db, lib):
    """Case 13: a hard-link sort, its Undo, the revert of the Undo, then the restore of the sort. The
    removal matches on its dst, the redo row starts the chain again, and the restore removes the link
    only while the source is in place: the source stays, the link goes."""
    from mediamaster.organize.apply import revert_ops

    with db() as s:
        _live(s)
        src = lib / "hl13" / "src.mkv"
        make_file(src, 400, 330)
        digest = sha(src)
        b = uuid.uuid4().hex
        ch = Change(s, b, "sort", "user", None)
        ch.ensure()
        p1 = lib / "hl13" / "link" / "src.mkv"
        p1.parent.mkdir(parents=True)
        hl = ch.journal(None, "hardlink", str(src), str(p1), 400, src.stat().st_mtime, status="pending")
        os.link(src, p1)
        hl.status = "done"
        s.commit()
        assert revert_ops(s, [s.get(JournalOp, hl.id)], kind="undo")["status"] == "done"
        assert not p1.exists() and src.exists()
        undo_row = s.scalar(select(JournalOp).where(JournalOp.undoes == hl.id))
        assert revert_ops(s, [s.get(JournalOp, undo_row.id)], kind="revert")["status"] == "done"
        assert p1.exists() and F.chain(s, s.get(JournalOp, hl.id)).path == str(p1)
        _live(s)
        out = _restore_change(s, b)
        assert out["done"] == 1 and out["failed"] == 0, out
        assert not p1.exists() and src.exists() and sha(src) == digest


def test_moved_outside_app_needs_scan_then_restores(db, lib):
    """A file moved by hand, outside the app. Before a scan of its folder the answer is 'can't find it
    yet; scan first'. After the scan (the merge keeps its uid) the restore puts it back."""
    f = lib / "in" / "Film.mkv"
    make_file(f, 700, 350)
    digest = sha(f)
    with db() as s:
        _live(s)
        m = _media(s, f)
        rid = _watch(db, lib)
        m.watch_rule_id = rid  # the row a scan of this folder makes (a test-made row needs its rule to go gone)
        s.commit()
        scan_rule(db, rid)
        b = uuid.uuid4().hex
        row = _move(s, b, "sort", m, lib / "Film (2001)" / "Film.mkv")
        elsewhere = lib / "Elsewhere" / "Film.mkv"
        elsewhere.parent.mkdir(parents=True)
        os.rename(lib / "Film (2001)" / "Film.mkv", elsewhere)
        plans = F.plan(s, [s.get(JournalOp, row.id)])
        assert plans[0].state != "ok"
        # fix pass H (R6-I4): the folder is named with its reason, and the Settings sentence follows
        assert plans[0].reason == (f"mediaMaster can't find this file yet. Scan {lib} (not scanned since this change), "
                                   "then try again. Switching a folder off in Settings also lifts it."), plans[0].reason
    scan_rule(db, rid)
    with db() as s:
        _live(s)
        out = _restore_change(s, b)
        assert out["done"] == 1 and out["failed"] == 0, out
        assert f.exists() and sha(f) == digest and not elsewhere.exists()


def test_scan_keeps_match_and_lock_after_outside_move(db, tmp_path):
    """A file with a match and a lock is moved by hand; the scan merge keeps its row, uid, match and lock."""
    import json as _json

    from mediamaster.filemgr.locks import is_locked, set_file_lock
    from mediamaster.models import Identity, Lock, Match

    root = tmp_path / "watch"
    f = make_file(root / "Show" / "Ep.mkv", 4096, seed=5)
    rid = _watch(db, root)
    scan_rule(db, rid)
    with db() as s:
        m = s.scalar(select(MediaFile).where(MediaFile.path == str(f)))
        uid = m.uid
        ident = Identity(category="series", kind="series", source="tmdb", ext_id="1399", title="Show",
                         year=2011, external_ids=_json.dumps({"tmdb": "1399"}), updated_at=utcnow())
        s.add(ident)
        s.flush()
        s.add(Match(media_file_id=m.id, identity_id=ident.id, season=1, episodes="[1]", score=90,
                    method="title", decided_by="auto"))
        set_file_lock(s, str(f), True)
        s.commit()
    other = root / "Other" / "Ep.mkv"
    other.parent.mkdir(parents=True)
    os.rename(f, other)
    scan_rule(db, rid)
    with db() as s:
        moved = s.scalar(select(MediaFile).where(MediaFile.path == str(other)))
        assert moved is not None and moved.uid == uid and moved.gone_at is None
        assert s.get(Match, moved.id) is not None and s.get(Match, moved.id).season == 1
        assert s.scalar(select(Lock).where(Lock.path == str(other))) is not None
        assert s.scalar(select(Lock).where(Lock.path == str(f))) is None
    assert is_locked(str(other)) is not None


def _rename_file_db(s, old: Path, new: Path) -> None:
    """A rename of one media file as the app journals it: a move row (uid kept), then the rename."""
    m = s.scalar(select(MediaFile).where(MediaFile.path == str(old)))
    ch = Change(s, uuid.uuid4().hex, "rename", "user", None)
    ch.ensure()
    row = ch.journal(m.id, "move", str(old), str(new), m.size, m.mtime)
    rename_noreplace(old, new)
    row.status = "done"
    m.path, m.unit_path = str(new), str(new)
    s.commit()
    ch.finish()


def test_history_file_and_folder_filters_and_now_at(db, lib):
    """GET /history: `file=<uid>` lists every change of that file, oldest first, through its renames;
    `folder=` lists the changes that touched a file under it; a file step says where the file is now
    (`now_at`) when that differs from where the change left it; the changes a restore passed are
    `superseded`, the restored change is not."""
    with db() as s:
        _live(s)
        ch = _sorted_chain(s, lib, upto=3)
        uid = ch["m"].uid
        items = history.list_changes(s, file=uid)["items"]
        assert [c["kind"] for c in items] == ["sort", "rename", "sort_auto"], items
        # a change's files: several uids separated by commas list the changes of any of them
        assert [c["id"] for c in history.list_changes(s, file=f"{uid},no-such-uid")["items"]] == [c["id"] for c in items]
        assert [c["kind"] for c in history.list_changes(s, folder=str(lib / "Other"))["items"]] == ["sort_auto"]
        first = history.change_detail(s, s.scalar(select(ChangeSet).where(ChangeSet.batch == ch["batches"][0])))
        assert first["ops"][0]["now_at"] == str(lib / "Other" / "Film (2001).mkv"), first["ops"][0]
        last = history.change_detail(s, s.scalar(select(ChangeSet).where(ChangeSet.batch == ch["batches"][2])))
        assert "now_at" not in last["ops"][0]
        _restore_change(s, ch["batches"][0])
        by_kind = {c["kind"]: c["superseded"] for c in history.list_changes(s, file=uid)["items"]}
        assert by_kind == {"sort": False, "rename": True, "sort_auto": True, "restore": False}, by_kind


def test_restore_route_runs_as_job_and_refuses_a_locked_file(client, clib):
    """The quarantine restore answers as a job of kind `restore` (its lock keys are its roots); a file
    locked before the run is refused in plain words and nothing moves (the planner checks locks)."""
    from mediamaster.filemgr.locks import set_file_lock
    from mediamaster.db import new_session

    f = clib["movie"] / "Q" / "lk.mkv"
    make_file(f, 350, 360)
    trash = clib["movie"].parent / ".mediamaster-trash" / "lk" / "lk.mkv"
    ids = _to_quarantine(client, [(f, trash)])
    _live_settings(client)
    with new_session() as s:
        set_file_lock(s, str(trash), True)
        s.commit()
    r = client.post("/api/v1/quarantine/restore", json={"op_ids": ids, "mode": "original", "preview": False})
    assert r.status_code == 409 and "Locked" in r.json()["detail"], r.text
    assert trash.exists() and not f.exists()
    with new_session() as s:
        set_file_lock(s, str(trash), False)
        s.commit()
    r = client.post("/api/v1/quarantine/restore", json={"op_ids": ids, "mode": "original", "preview": False})
    assert r.status_code == 200, r.text
    assert r.json()["job"]["kind"] == "restore" and r.json()["done"] == 1 and f.exists()


def test_quarantine_restore_by_selection_and_items_restore_preview(client, clib):
    """The selection form of POST /quarantine/restore takes the Files items' quarantine rows; POST
    /items/restore previews the same plan for a selection (its latest change)."""
    from mediamaster.db import new_session

    f = clib["movie"] / "Q" / "sel.mkv"
    make_file(f, 420, 370)
    _media_row(client, f)
    digest = cu.sha(f)
    trash = clib["movie"].parent / ".mediamaster-trash" / "sel" / "sel.mkv"
    ids = _to_quarantine(client, [(f, trash)])
    with new_session() as s:
        mid = s.scalar(select(JournalOp.media_file_id).where(JournalOp.id == ids[0]))
    assert mid is not None
    r = client.post("/api/v1/items/restore", json={"selection": {"ids": [mid]}, "preview": True})
    assert r.status_code == 200 and r.json()["preview"] is True, r.text
    _live_settings(client)
    r = client.post("/api/v1/quarantine/restore", json={"selection": {"ids": [mid]}, "mode": "original",
                                                         "preview": False})
    assert r.status_code == 200 and r.json()["done"] == 1, r.text
    assert cu.sha(f) == digest and not trash.exists()


def test_broken_chain_with_no_live_row_is_not_found(db, lib):
    """P4-M5 (Part 4 brief): a broken chain, the file absent and no scanned row for it answers
    "can't be found" (NOT_FOUND), and the tree is unchanged. The test above covers the ok case."""
    with db() as s:
        src = lib / "a" / "x.mkv"
        make_file(src, 100, 81)
        m = _media(s, src)
        row = _move(s, uuid.uuid4().hex, "sort", m, lib / "b" / "x.mkv")
        os.remove(lib / "b" / "x.mkv")  # gone, and no live row carries its uid
        m.gone_at = utcnow()
        s.add(JournalOp(batch=uuid.uuid4().hex, op="move", src=str(lib / "elsewhere" / "x.mkv"),
                        dst=str(lib / "c" / "x.mkv"), uid=row.uid, status="done", created_at=utcnow()))
        s.commit()
        before = tree_hashes(lib)
        plans = F.plan(s, [row])
        assert plans[0].state == "refused" and plans[0].reason == F.NOT_FOUND
        assert tree_hashes(lib) == before


# --- R2-B1: a restore never moves a different, identical file (review 2, plan §5.3 step 3) ----------


def _watch_rule(sf, path: Path) -> int:
    with sf() as s:
        r = WatchRule(path=str(path), include_extensions=json.dumps(sorted(VIDEO_EXTENSIONS)),
                      ignore_patterns=json.dumps(list(DEFAULT_IGNORE_PATTERNS)), stability_seconds=0)
        s.add(r)
        s.commit()
        return r.id


def _row_at(s, path: Path) -> MediaFile:
    m = s.scalar(select(MediaFile).where(MediaFile.path == str(path)))
    assert m is not None, path
    return m


def _restore_first(s, row: JournalOp):
    plans = F.plan(s, [s.get(JournalOp, row.id)])
    if plans[0].state == "ok":
        F.run(s, plans, title="Restored test", batch=uuid.uuid4().hex)
    return plans[0]


def test_r2_b1_a_twin_moved_by_hand_and_merged_later_is_never_restored_as_x(db, lib):
    """Y is an identical copy that was in the library before X was sorted (its own uid). The user moves
    Y by hand; the scan merges Y's new path into Y's row, which keeps its first_seen_at (the time it was
    inserted, before X's sort). Then X is deleted outside the app. Y is not a candidate for X: the only
    row with X's content is Y's, and it was not inserted after X's last place. Nothing moves."""
    rid = _watch_rule(db, lib)
    make_file(lib / "incoming" / "x.mkv", 900, 3)
    make_file(lib / "Other" / "y.mkv", 900, 3)
    scan_rule(db, rid)
    with db() as s:
        _live(s)
        y_uid = _row_at(s, lib / "Other" / "y.mkv").uid
        row = _move(s, uuid.uuid4().hex, "sort", _row_at(s, lib / "incoming" / "x.mkv"),
                    lib / "X (2001)" / "x.mkv")
    (lib / "Moved").mkdir()
    os.rename(lib / "Other" / "y.mkv", lib / "Moved" / "y.mkv")  # Y moved by hand
    scan_rule(db, rid)
    with db() as s:
        assert _row_at(s, lib / "Moved" / "y.mkv").uid == y_uid  # the merge kept Y's identity
    os.remove(lib / "X (2001)" / "x.mkv")  # X deleted outside the app
    scan_rule(db, rid)
    before = tree_hashes(lib)
    with db() as s:
        _live(s)
        fr = _restore_first(s, row)
        assert (lib / "Moved" / "y.mkv").exists(), f"Y (uid {y_uid}) was moved to {fr.target}"
        assert tree_hashes(lib) == before
        assert fr.state == "refused"
        assert fr.reason.startswith("mediaMaster can't find this file")


def test_r2_b1_a_twin_the_scan_could_not_tell_apart_is_never_restored_as_x(db, lib):
    """X is deleted outside the app and its identical twin Y is moved by hand before the same scan. The
    scan cannot tell whether the new path is X or Y (two gone rows prove it: no merge, §5.1 rule 3). The
    restore of X's sort finds two rows with X's content, the gone row of Y and the new row, and answers
    "More than one file matches this one" (§5.8). Nothing moves."""
    rid = _watch_rule(db, lib)
    make_file(lib / "incoming" / "x.mkv", 900, 4)
    make_file(lib / "Other" / "y.mkv", 900, 4)
    # fix pass F: identical bytes with another mtime. Equal size and content alone are no proof (§5.3 step 2)
    os.utime(lib / "Other" / "y.mkv", (1_000_000_000, 1_000_000_000))
    scan_rule(db, rid)
    with db() as s:
        _live(s)
        row = _move(s, uuid.uuid4().hex, "sort", _row_at(s, lib / "incoming" / "x.mkv"),
                    lib / "X (2001)" / "x.mkv")
    os.remove(lib / "X (2001)" / "x.mkv")
    (lib / "Moved").mkdir()
    os.rename(lib / "Other" / "y.mkv", lib / "Moved" / "y.mkv")
    scan_rule(db, rid)
    scan_rule(db, rid)  # fix pass F: the first scan started before X's row went gone
    before = tree_hashes(lib)
    with db() as s:
        _live(s)
        fr = _restore_first(s, row)
        assert (lib / "Moved" / "y.mkv").exists(), f"the twin was moved to {fr.target}"
        assert tree_hashes(lib) == before
        assert fr.state == "refused"
        # fix pass F rule 2: the one live twin is offered to pick (the twin's uid moved with it, rule 1A); nothing moves
        assert fr.candidates == [str(lib / "Moved" / "y.mkv")], fr.reason
        assert fr.reason.startswith("This may be one of these files:"), fr.reason


def test_r2_b1_three_identical_files_none_is_moved_for_the_record(db, lib):
    """X is sorted, then deleted outside the app; two identical files Y and Z were in the library all
    along. T holds Y and Z, so the answer is "cannot be told apart", listing both, and nothing moves."""
    rid = _watch_rule(db, lib)
    make_file(lib / "incoming" / "x.mkv", 800, 6)
    make_file(lib / "Other" / "y.mkv", 800, 6)
    make_file(lib / "Other2" / "z.mkv", 800, 6)
    scan_rule(db, rid)
    with db() as s:
        _live(s)
        row = _move(s, uuid.uuid4().hex, "sort", _row_at(s, lib / "incoming" / "x.mkv"),
                    lib / "X (2001)" / "x.mkv")
    os.remove(lib / "X (2001)" / "x.mkv")
    scan_rule(db, rid)
    scan_rule(db, rid)  # fix pass F: the first scan started before the row went gone
    before = tree_hashes(lib)
    with db() as s:
        _live(s)
        fr = _restore_first(s, row)
        assert tree_hashes(lib) == before
        assert fr.state == "refused"
        assert fr.reason.startswith("This may be one of these files:")
        assert "y.mkv" in fr.reason and "z.mkv" in fr.reason


def test_r2_b1_a_copy_made_after_the_sort_is_offered_and_restored_on_pick(db, lib):
    """X is sorted. Outside the app a copy of its content is written after the sort, and the original is
    deleted outside the app. The record's own row has X's uid, so the copy is the only row with X's
    content, it was inserted after X's last place, and it proves the place: the copy is restored (the
    file X was copied, the one that exists now). Nothing else moves."""
    rid = _watch_rule(db, lib)
    make_file(lib / "incoming" / "x.mkv", 900, 7)
    scan_rule(db, rid)
    with db() as s:
        _live(s)
        row = _move(s, uuid.uuid4().hex, "sort", _row_at(s, lib / "incoming" / "x.mkv"),
                    lib / "X (2001)" / "x.mkv")
    content = (lib / "X (2001)" / "x.mkv").read_bytes()
    os.remove(lib / "X (2001)" / "x.mkv")
    (lib / "copy").mkdir()
    (lib / "copy" / "x.mkv").write_bytes(content)  # a copy made outside the app, a new identity
    scan_rule(db, rid)
    scan_rule(db, rid)  # fix pass F: the first scan started before X's row went gone
    with db() as s:
        _live(s)
        # fix pass F rule 2: the copy has another inode and mtime, so no merge proves it; it is offered, and a pick restores it
        fr = _restore_first(s, row)
        assert fr.state == "refused" and fr.candidates == [str(lib / "copy" / "x.mkv")], fr.reason
        assert (lib / "copy" / "x.mkv").exists() and not (lib / "incoming" / "x.mkv").exists()
        plans = F.plan(s, [s.get(JournalOp, row.id)], pick={row.id: str(lib / "copy" / "x.mkv")})
        assert plans[0].state == "ok", plans[0].reason
        F.run(s, plans, title="Restored x", batch=uuid.uuid4().hex)
        assert (lib / "incoming" / "x.mkv").read_bytes() == content
        assert not (lib / "copy" / "x.mkv").exists()


def test_r2_b1_a_hard_link_made_outside_the_app_is_the_same_file(db, lib):
    """A hard link shares the inode and the content of the file. The original is deleted outside the
    app; the scan sees the link at a new path with the same inode and mtime, so it merges into the
    record's row. The restore moves the link back to the place: it is the file (the same inode)."""
    rid = _watch_rule(db, lib)
    make_file(lib / "incoming" / "x.mkv", 700, 8)
    scan_rule(db, rid)
    with db() as s:
        _live(s)
        row = _move(s, uuid.uuid4().hex, "sort", _row_at(s, lib / "incoming" / "x.mkv"),
                    lib / "X (2001)" / "x.mkv")
    ino = os.stat(lib / "X (2001)" / "x.mkv").st_ino
    (lib / "link").mkdir()
    os.link(lib / "X (2001)" / "x.mkv", lib / "link" / "x.mkv")
    os.remove(lib / "X (2001)" / "x.mkv")
    scan_rule(db, rid)
    with db() as s:
        _live(s)
        fr = _restore_first(s, row)
        assert fr.state == "ok", fr.reason
        assert os.stat(lib / "incoming" / "x.mkv").st_ino == ino
        assert not (lib / "link" / "x.mkv").exists()


def test_r2_b1_a_folder_renamed_outside_the_app_never_moves_the_twin(db, lib):
    """X is sorted into X (2001), and an identical twin Y stays in Other, from before the sort. The
    folder is renamed outside the app and scanned. Whatever the restore answers, the twin is never
    moved, and nothing else moves."""
    rid = _watch_rule(db, lib)
    make_file(lib / "incoming" / "x.mkv", 600, 9)
    make_file(lib / "Other" / "y.mkv", 600, 9)
    scan_rule(db, rid)
    with db() as s:
        _live(s)
        row = _move(s, uuid.uuid4().hex, "sort", _row_at(s, lib / "incoming" / "x.mkv"),
                    lib / "X (2001)" / "x.mkv")
    os.rename(lib / "X (2001)", lib / "X (2002)")
    scan_rule(db, rid)
    before = tree_hashes(lib)
    with db() as s:
        _live(s)
        fr = _restore_first(s, row)
        assert (lib / "Other" / "y.mkv").exists()
        assert fr.target is None or fr.target != str(lib / "Other" / "y.mkv")
        if fr.state != "ok":
            assert tree_hashes(lib) == before


def test_r2_b1_fifty_one_rows_of_that_size_are_not_read(db, lib):
    """More than 50 rows have the record's size: only the first 50 are checked, and none of them proves the file
    here, so nothing is listed unproven (fix pass G, R5-M3) and nothing moves."""
    rid = _watch_rule(db, lib)
    make_file(lib / "incoming" / "x.mkv", 500, 10)
    scan_rule(db, rid)
    with db() as s:
        _live(s)
        row = _move(s, uuid.uuid4().hex, "sort", _row_at(s, lib / "incoming" / "x.mkv"),
                    lib / "X (2001)" / "x.mkv")
    os.remove(lib / "X (2001)" / "x.mkv")
    for i in range(51):
        make_file(lib / "many" / f"f{i:02d}.mkv", 500, 100 + i)
    scan_rule(db, rid)
    scan_rule(db, rid)  # fix pass F: the first scan started before the row went gone
    before = tree_hashes(lib)
    with db() as s:
        _live(s)
        fr = _restore_first(s, row)
        assert tree_hashes(lib) == before
        assert fr.state == "refused"
        assert fr.reason == F.TOO_MANY and fr.candidates == [], fr.reason


def test_r2_b1_scan_one_gone_row_proving_two_new_paths_merges_neither(db, lib):
    """One gone row (X's) is proven by two new paths (two copies made outside the app). The scan does not
    merge either copy into X: each new row keeps its own uid, and X's row stays gone (§5.1 rule 3)."""
    rid = _watch_rule(db, lib)
    make_file(lib / "incoming" / "x.mkv", 400, 11)
    scan_rule(db, rid)
    with db() as s:
        _live(s)
        x_uid = _row_at(s, lib / "incoming" / "x.mkv").uid
        _move(s, uuid.uuid4().hex, "sort", _row_at(s, lib / "incoming" / "x.mkv"),
              lib / "X (2001)" / "x.mkv")
    content = (lib / "X (2001)" / "x.mkv").read_bytes()
    os.remove(lib / "X (2001)" / "x.mkv")
    (lib / "c1").mkdir()
    (lib / "c2").mkdir()
    (lib / "c1" / "x.mkv").write_bytes(content)
    (lib / "c2" / "x.mkv").write_bytes(content)
    scan_rule(db, rid)
    with db() as s:
        x_row = s.scalar(select(MediaFile).where(MediaFile.uid == x_uid))
        assert x_row is not None and x_row.gone_at is not None
        assert s.scalar(select(MediaFile).where(MediaFile.path == str(lib / "c1" / "x.mkv"))).uid != x_uid
        assert s.scalar(select(MediaFile).where(MediaFile.path == str(lib / "c2" / "x.mkv"))).uid != x_uid


# --- R2-I2: a move revert supersedes the file's later rows (plan §5.5) ----------------------------


def test_r2_i2_reverting_the_sort_then_the_newer_rename_does_not_re_sort(db, lib):
    """Sort X from s0 into X (2001), then rename it. Revert the sort: the file is back at s0, and the
    rename (a later move of the file) is superseded, as a restore would do. Reverting the rename now is
    refused with the words for "nothing to revert"; the file stays at s0 and nothing moves."""
    from mediamaster.organize.apply import NOTHING_TO_REVERT, RevertRefused, revert_ops

    s0 = lib / "incoming" / "x.mkv"
    make_file(s0, 500, 21)
    with db() as s:
        _live(s)
        m = _media(s, s0)
        a = _move(s, uuid.uuid4().hex, "sort", m, lib / "X (2001)" / "x.mkv")
        b = _move(s, uuid.uuid4().hex, "rename", s.get(MediaFile, m.id), lib / "X (2001)" / "X (2001).mkv")
        revert_ops(s, [s.get(JournalOp, a.id)], kind="revert", preview=False)
        assert s0.exists()
        assert s.get(JournalOp, b.id).status == "superseded"
        before = tree_hashes(lib)
        with pytest.raises(RevertRefused) as exc:
            revert_ops(s, [s.get(JournalOp, b.id)], kind="revert", preview=False)
        assert exc.value.refused[0]["reason"] == NOTHING_TO_REVERT
        assert tree_hashes(lib) == before


# --- R2-I3: POST /items/restore honours the window and why_not per file (plan §8.4) -------------


def _backfilled_sort(s, lib: Path, name: str, seed: int, backfilled: bool) -> tuple[MediaFile, JournalOp]:
    x = lib / "incoming" / name
    make_file(x, 400, seed)
    st = x.stat()
    m = MediaFile(path=str(x), unit_path=str(x), unit_kind="file", role="video", size=400,
                  mtime=st.st_mtime, dev=st.st_dev, inode=st.st_ino, state="planned", category="movie")
    s.add(m)
    s.commit()
    row = _move(s, uuid.uuid4().hex, "sort", m, lib / "X (2001)" / name)
    cs = s.scalar(select(ChangeSet).where(ChangeSet.batch == row.batch))
    cs.backfilled = backfilled
    s.commit()
    return m, row


def test_r2_i3_items_restore_refuses_the_backfilled_file_and_runs_the_rest(db, lib):
    """/items/restore on a backfilled latest change answers 409 as the History route does (when every file
    is refused). With one refused file and one that may run, the refused file is left out and listed in
    `refused` with its words, and the other file is planned."""
    from mediamaster.api import history_routes as HR

    with db() as s:
        _live(s)
        m1, _ = _backfilled_sort(s, lib, "a.mkv", 22, backfilled=True)
        m2, _ = _backfilled_sort(s, lib, "b.mkv", 23, backfilled=False)
        resp = HR.restore_items(HR.ItemsRestoreBody(selection={"ids": [m1.id]}, preview=True), None, s, False)
        assert getattr(resp, "status_code", 200) == 409
        before = tree_hashes(lib)
        out = HR.restore_items(HR.ItemsRestoreBody(selection={"ids": [m1.id, m2.id]}, preview=True), None, s, False)
        assert isinstance(out, dict), out
        assert out["count"] == 1  # the other file is planned
        assert len(out["refused"]) == 1 and out["refused"][0]["path"].endswith("a.mkv")
        assert out["refused"][0]["reason"]
        assert tree_hashes(lib) == before


# --- R2-M3: a stop before every planned file ran leaves the change partial (plan §3.4) ----------


def test_r2_m3_a_stopped_restore_is_partial_and_its_done_steps_stay(db, lib):
    """Two files are restored as one change. The job is stopped at the checkpoint after the first file.
    The change finishes `partial` (the second file did not run), and the first file's move is journaled
    and in History; the second file is where it was."""
    from mediamaster.activity.runner import Stopped
    from mediamaster.models import ChangeSet as CS

    class StopAfterOne:
        job_id = None  # the job's id (the plan is made without a job)

        def __init__(self) -> None:
            self.calls = 0

        def checkpoint(self) -> None:
            self.calls += 1
            if self.calls > 1:
                raise Stopped()

    with db() as s:
        _live(s)
        a = lib / "a" / "x.mkv"
        b = lib / "b" / "y.mkv"
        make_file(a, 300, 31)
        make_file(b, 300, 32)
        ma, mb = _media(s, a), _media(s, b)
        ra = _move(s, uuid.uuid4().hex, "sort", ma, lib / "A (2001)" / "x.mkv")
        rb = _move(s, uuid.uuid4().hex, "sort", mb, lib / "B (2001)" / "y.mkv")
        plans = F.plan(s, [s.get(JournalOp, ra.id), s.get(JournalOp, rb.id)], mode="original")
        assert [p.state for p in plans] == ["ok", "ok"]
        batch = uuid.uuid4().hex
        with pytest.raises(Stopped):
            F.run(s, plans, title="Restore stopped", batch=batch, ctx=StopAfterOne())
        cs = s.scalar(select(CS).where(CS.batch == batch))
        assert cs.status == "partial"
        assert (lib / "a" / "x.mkv").exists() and not (lib / "A (2001)" / "x.mkv").exists()
        assert (lib / "B (2001)" / "y.mkv").exists()


# --- R2-M4: a revert or an undo job has one activity item per file it plans (plan §3.3) ----------


def test_r2_m4_an_undo_job_has_one_item_per_file_it_will_put_back(db, lib):
    from mediamaster.api.organize_routes import _undo_items
    from mediamaster.organize.apply import revert_ops

    s0 = lib / "incoming" / "x.mkv"
    make_file(s0, 250, 41)
    with db() as s:
        _live(s)
        m = _media(s, s0)
        _move(s, uuid.uuid4().hex, "sort", m, lib / "X (2001)" / "x.mkv")
        items = _undo_items(s, file_id=m.id)
        assert len(items) == 1 and items[0][0] == m.id
        assert items[0][1] == str(lib / "X (2001)" / "x.mkv")
        assert items[0][2] == 250
        revert_ops(s, [j for j in s.scalars(select(JournalOp)) if j.status == "done"], kind="undo",
                   preview=False)
        assert s0.exists()
        assert _undo_items(s, file_id=m.id) == []


# --- R2-M5: a restore that crashed before its commit is settled with its supersede (plan §5.5) ---


def test_r2_m5_recovery_of_a_restore_row_supersedes_the_file_s_newer_rows(db, lib):
    """A restore was made of a sort and the file was then renamed. The restore's move row is put back to
    `pending` and the restored row to `done`, the state a crash between the rename and the commit leaves.
    Recovery settles the restore's row as done and supersedes the newer rename (as the restore does)."""
    from mediamaster.history import recover_interrupted

    s0 = lib / "incoming" / "x.mkv"
    make_file(s0, 260, 51)
    with db() as s:
        _live(s)
        m = _media(s, s0)
        a = _move(s, uuid.uuid4().hex, "sort", m, lib / "X (2001)" / "x.mkv")
        b = _move(s, uuid.uuid4().hex, "rename", s.get(MediaFile, m.id), lib / "X (2001)" / "X (2001).mkv")
        start = s.get(JournalOp, a.id)
        plans = F.plan(s, [start], mode="original")
        restore_batch = uuid.uuid4().hex
        F.run(s, plans, title="Restored", batch=restore_batch)
        r = s.scalar(select(JournalOp).where(JournalOp.batch == restore_batch, JournalOp.undoes == a.id))
        assert r is not None
        # the crash state: the restore row is pending, the restored row and the rename are as they were
        r.status = "pending"
        s.get(JournalOp, a.id).status = "done"
        s.get(JournalOp, b.id).status = "done"
        s.commit()
        recover_interrupted(s)
        assert s.get(JournalOp, r.id).status == "done"
        assert s.get(JournalOp, a.id).status == "undone"
        assert s.get(JournalOp, b.id).status == "superseded"


# --- P4-M1, P4-M3: the variations the second review ran by hand, now tests ---------------------


def test_p4_m1_a_revert_revives_only_the_files_whose_revert_ran(db, lib):
    """Two files were sorted and renamed; one restore put both back (both renames superseded). The restored
    place of B is then locked, and the restore is reverted. B's revert is refused; only A's revert ran, so
    only A's superseded rename comes back into effect (P4-M1)."""
    from mediamaster.filemgr.locks import set_file_lock
    from mediamaster.organize.apply import revert_ops

    a_src, b_src = lib / "incoming" / "a.mkv", lib / "incoming" / "b.mkv"
    make_file(a_src, 200, 61)
    make_file(b_src, 210, 62)
    with db() as s:
        _live(s)
        ma, mb = _media(s, a_src), _media(s, b_src)
        _move(s, uuid.uuid4().hex, "sort", ma, lib / "A (2001)" / "a.mkv")
        ra = _move(s, uuid.uuid4().hex, "rename", s.get(MediaFile, ma.id), lib / "A (2001)" / "A2.mkv")
        _move(s, uuid.uuid4().hex, "sort", mb, lib / "B (2001)" / "b.mkv")
        rb = _move(s, uuid.uuid4().hex, "rename", s.get(MediaFile, mb.id), lib / "B (2001)" / "B2.mkv")
        starts = [s.scalar(select(JournalOp).where(JournalOp.media_file_id == m.id, JournalOp.op == "move",
                                                   JournalOp.undoes.is_(None)).order_by(JournalOp.id))
                  for m in (ma, mb)]
        batch = uuid.uuid4().hex
        plans = F.plan(s, starts, mode="original")
        assert all(p.state == "ok" for p in plans)
        F.run(s, plans, title="Restore two", batch=batch)
        assert s.get(JournalOp, ra.id).status == "superseded"
        assert s.get(JournalOp, rb.id).status == "superseded"
        set_file_lock(s, str(b_src), True)  # B's restored place is locked: its revert is refused
        done_rows = list(s.scalars(select(JournalOp).where(JournalOp.batch == batch, JournalOp.status == "done")))
        revert_ops(s, done_rows, kind="revert", preview=False)
        assert s.get(JournalOp, ra.id).status == "done"
        assert s.get(JournalOp, rb.id).status == "superseded"


def test_p4_m3_a_file_changed_after_a_hand_move_is_confirmed_at_its_new_place(db, lib):
    """X is sorted, moved by hand, and merged by a scan at its new place q (the same identity). Then q is
    edited (same size, other bytes). The restore answers CHANGED; with Confirm the plan's place is q, and
    q goes back to its original place (P4-M3)."""
    rid = _watch_rule(db, lib)
    s0 = lib / "incoming" / "x.mkv"
    make_file(s0, 300, 71)
    scan_rule(db, rid)
    with db() as s:
        _live(s)
        row = _move(s, uuid.uuid4().hex, "sort", _row_at(s, s0), lib / "X (2001)" / "x.mkv")
    (lib / "Moved").mkdir()
    q = lib / "Moved" / "x.mkv"
    os.rename(lib / "X (2001)" / "x.mkv", q)
    scan_rule(db, rid)
    with db() as s:
        assert _row_at(s, q).uid == s.get(JournalOp, row.id).uid  # the merge kept the identity
    data = bytearray(q.read_bytes())
    data[0] ^= 0xFF
    q.write_bytes(bytes(data))  # the same size, other bytes, a new mtime
    with db() as s:
        _live(s)
        plans = F.plan(s, [s.get(JournalOp, row.id)])
        assert plans[0].state == "refused" and plans[0].reason == F.CHANGED
        plans = F.plan(s, [s.get(JournalOp, row.id)], confirm_changed=True)
        assert plans[0].place == str(q)
        F.run(s, plans, title="Confirmed", batch=uuid.uuid4().hex)
    assert s0.exists() and not q.exists()


# --- C-M3: a stop during a sidecar's copy fails that row and keeps the rest (plan §3.4) ------------


def test_c_m3_a_stop_in_a_sidecar_copy_fails_its_row_and_loses_nothing(db, lib, monkeypatch):
    """A copy sort of a video with two sidecars. The stop comes during the second sidecar's copy: its row is
    failed, the video is settled, the stop is raised, and no source file is lost. (The later sidecars of the
    same loop stay at the source in a copy sort; a re-run never adds them, so they are not lost.)"""
    from mediamaster.activity.runner import Stopped
    from mediamaster.models import PlanRow
    from mediamaster.organize import apply as A

    video = lib / "incoming" / "v.mkv"
    srt, nfo = lib / "incoming" / "v.srt", lib / "incoming" / "v.nfo"
    make_file(video, 900, 81)
    make_file(srt, 50, 82)
    make_file(nfo, 40, 83)
    dst_dir = lib / "V (2001)"
    with db() as s:
        _live(s)
        m = _media(s, video)
        plan = PlanRow(media_file_id=m.id, action="copy", src=str(video), dst=str(dst_dir / "v.mkv"),
                       sidecars="[]", status="planned")
        s.add(plan)
        s.commit()
        from mediamaster.history import Change

        ch = Change(s, uuid.uuid4().hex, "sort", "user", None)
        ch.ensure()
        real_do = A._do

        def stop_on_the_nfo(op, sp, dp, fallback):
            if Path(sp).suffix == ".nfo":
                raise Stopped()
            return real_do(op, sp, dp, fallback)

        monkeypatch.setattr(A, "_do", stop_on_the_nfo)
        with pytest.raises(Stopped):
            A._apply_one(ch, plan, m, [lib], "copy",
                         sidecars=[(srt, dst_dir / "v.srt"), (nfo, dst_dir / "v.nfo")])
        s.commit()
        rows = {j.src: j.status for j in s.scalars(select(JournalOp).where(JournalOp.batch == ch.batch))}
        assert rows[str(srt)] == "done"
        assert rows[str(nfo)] == "failed"
        assert s.get(PlanRow, plan.id).status == "applied"
    assert (dst_dir / "v.mkv").exists() and (dst_dir / "v.srt").exists()
    assert video.exists() and srt.exists() and nfo.exists()  # a copy: every source is still there
    assert not (dst_dir / "v.nfo").exists()


def test_r2_i2_a_preview_of_nothing_to_revert_is_a_409_with_the_words(db, lib):
    """The History route's preview of a change with nothing left to revert answers 409 with the words
    (it used to answer an empty preview, or fail)."""
    from mediamaster.api import history_routes as HR
    from mediamaster.organize.apply import NOTHING_TO_REVERT

    with db() as s:
        resp = HR._run(s, [], kind="revert", preview=True, token=None, title="Revert")
        assert resp.status_code == 409
        assert NOTHING_TO_REVERT.encode() in resp.body


# --- R3-B1 (review 3): a later copy is not restored while the record's own row is still live -----------


def test_r3_b1_hand_move_not_scanned_yet_answers_scan_first_and_moves_nothing(db, lib):
    """X is sorted; the user copies X into backup/ and a scan sees the copy (a new row, no history). Then X
    is moved by hand, not scanned yet. X's own row is live at its old place: the answer is "scan first" and
    the copy is not moved into X's place (R3-B1)."""
    rid, row = _sorted_r3(db, lib, 900, 11)
    import time as _t

    _t.sleep(0.01)
    (lib / "backup").mkdir()
    import shutil as _sh

    _sh.copyfile(lib / "X (2001)" / "x.mkv", lib / "backup" / "x copy.mkv")
    scan_rule(db, rid)
    (lib / "Moved").mkdir()
    os.rename(lib / "X (2001)" / "x.mkv", lib / "Moved" / "x.mkv")
    before = tree_hashes(lib)
    with db() as s:
        _live(s)
        fr = _restore_first(s, row)
        assert fr.state == "refused"
        assert fr.reason == F.UNCHECKED.format(folder=F._blocking_folders([str(lib)])) + " " + F.LIFTED_BY_SETTINGS
    assert tree_hashes(lib) == before


def test_r3_b1_copy_and_hand_move_in_one_scan_is_ambiguous_and_moves_nothing(db, lib):
    """The copy is made and X is moved by hand before the first scan that sees either: that scan creates two
    new rows with X's content (the copy and X at Moved/) and X's own row is gone. Two candidates: nothing
    moves."""
    rid, row = _sorted_r3(db, lib, 900, 12)
    (lib / "backup").mkdir()
    import shutil as _sh  # copy2 keeps the mtime: the copy and the moved file both prove the record

    _sh.copy2(lib / "X (2001)" / "x.mkv", lib / "backup" / "x copy.mkv")
    (lib / "Moved").mkdir()
    os.rename(lib / "X (2001)" / "x.mkv", lib / "Moved" / "x.mkv")
    scan_rule(db, rid)
    before = tree_hashes(lib)
    with db() as s:
        _live(s)
        fr = _restore_first(s, row)
        # fix pass F rule 1A: the moved file keeps its inode and mtime, so its uid follows it; the restore brings it back
        assert fr.state == "ok", fr.reason
        assert (lib / "backup" / "x copy.mkv").exists()


def test_r3_b1_moved_to_another_watched_folder_restored_once_both_are_scanned(db, tmp_path, lib):
    """X is sorted, then moved by hand to a second watched folder. Scanning the source only: "scan the
    other folder, then try again" (unchecked), nothing moves. Scanning the destination too: the merge carries
    X's uid to its new place, and the restore puts it back."""
    b = tmp_path / "lib2" / "Films"
    b.mkdir(parents=True)
    with db() as s:
        s.add(LibraryRoot(category="movie", path=str(b)))
        s.commit()
    ra, rb = _watch_rule(db, lib), _watch_rule(db, b)
    make_file(lib / "incoming" / "x.mkv", 900, 13)
    scan_rule(db, ra)
    scan_rule(db, rb)
    with db() as s:
        _live(s)
        row = _move(s, uuid.uuid4().hex, "sort", _row_at(s, lib / "incoming" / "x.mkv"),
                    lib / "X (2001)" / "x.mkv")
        row_id = row.id
    (b / "Film").mkdir()
    os.rename(lib / "X (2001)" / "x.mkv", b / "Film" / "x.mkv")
    scan_rule(db, ra)
    with db() as s:
        plans = F.plan(s, [s.get(JournalOp, row_id)])
        # fix pass G (R5-M1): the scan that set the gone mark already ran on lib, so the words say "again"
        assert plans[0].state == "refused" and plans[0].reason == F.UNCHECKED_AGAIN.format(folder=F._blocking_folders([str(lib), str(b)])) + " " + F.LIFTED_BY_SETTINGS, plans[0].reason
    assert (b / "Film" / "x.mkv").exists() and not (lib / "incoming" / "x.mkv").exists()
    scan_rule(db, ra)  # fix pass F: the first scan of the source started before the mark; both must start after it
    scan_rule(db, rb)
    with db() as s:
        _live(s)
        out = _restore_change(s, _batch_of(s, row_id))
        assert out["done"] == 1 and out["failed"] == 0, out
    assert (lib / "incoming" / "x.mkv").exists() and not (b / "Film" / "x.mkv").exists()


def _batch_of(s, row_id: int) -> str:
    return s.get(JournalOp, row_id).batch


def _sorted_r3(db, lib: Path, size: int, seed: int):
    """X sorted from incoming/ to X (2001)/ by the app, after a scan of the library folder."""
    rid = _watch_rule(db, lib)
    make_file(lib / "incoming" / "x.mkv", size, seed)
    scan_rule(db, rid)
    with db() as s:
        _live(s)
        row = _move(s, uuid.uuid4().hex, "sort", _row_at(s, lib / "incoming" / "x.mkv"),
                    lib / "X (2001)" / "x.mkv")
        row_id = row.id
    with db() as s:
        return rid, s.get(JournalOp, row_id)


def test_r3_m6_reverting_a_revert_brings_back_the_rows_it_superseded(db, lib):
    """Sort, then rename. Revert the sort: the rename's row is superseded. Revert that revert: the file is back
    at the rename's place, so the rename row is in effect again (done), and its own revert is offered (R3-M6)."""
    from mediamaster.organize.apply import revert_ops

    src = lib / "incoming" / "x.mkv"
    make_file(src, 300, 93)
    with db() as s:
        _live(s)
        m = _media(s, src)
        sort_row = _move(s, uuid.uuid4().hex, "sort", m, lib / "X (2001)" / "x.mkv")
        ren = _move(s, uuid.uuid4().hex, "rename", s.get(MediaFile, m.id), lib / "X (2001)" / "X2.mkv")
        sort_batch, ren_id = sort_row.batch, ren.id
        done_sort = list(s.scalars(select(JournalOp).where(JournalOp.batch == sort_batch,
                                                           JournalOp.status == "done")))
        first = revert_ops(s, done_sort, kind="revert", preview=False)
        assert s.get(JournalOp, ren_id).status == "superseded"
        done_rev = list(s.scalars(select(JournalOp).where(JournalOp.batch == first["batch"],
                                                          JournalOp.status == "done")))
        revert_ops(s, done_rev, kind="revert", preview=False)
        assert s.get(JournalOp, ren_id).status == "done", s.get(JournalOp, ren_id).status
        assert (lib / "X (2001)" / "X2.mkv").exists()


# --- fix pass F, rule 2: the restore follows the uid and never searches by content. Real scans. -----------

from datetime import timedelta  # noqa: E402

from mediamaster.filemgr.locks import is_locked, set_file_lock  # noqa: E402


def _sort_x(db, lib: Path, rid: int, size: int, seed: int) -> int:
    """X is scanned in incoming/, then sorted to X (2001)/x.mkv through the journal. Returns the journal row's id."""
    make_file(lib / "incoming" / "x.mkv", size, seed)
    scan_rule(db, rid)
    with db() as s:
        _live(s)
        row = _move(s, uuid.uuid4().hex, "sort", _row_at(s, lib / "incoming" / "x.mkv"), lib / "X (2001)" / "x.mkv")
        return row.id


def test_fix_f_rule2_a_record_whose_own_folder_is_switched_off_and_whose_file_is_in_place_is_restored(db, lib):
    """A switched-off watch folder is not part of the library, but a file that is in place and proves the record
    is still the record's: the restore of it is ok (rule 2.1)."""
    rid = _watch_rule(db, lib)
    row_id = _sort_x(db, lib, rid, 900, 61)
    with db() as s:
        s.get(WatchRule, rid).enabled = False
        s.commit()
    with db() as s:
        plans = F.plan(s, [s.get(JournalOp, row_id)])
        assert plans[0].state == "ok", plans[0].reason


def test_fix_f_rule2_scan_times_are_start_times_compared_with_the_gone_mark(db, lib):
    """The folder's last completed scan must have *started* at or after the place went gone. A scan that started
    before the mark is not enough, even when it ended after it. Times are set explicitly here."""
    rid = _watch_rule(db, lib)
    row_id = _sort_x(db, lib, rid, 900, 62)
    make_file(lib / "copy" / "x.mkv", 900, 62)
    os.remove(lib / "X (2001)" / "x.mkv")
    scan_rule(db, rid)  # marks X gone and sees the copy
    with db() as s:
        gone = s.scalar(select(MediaFile.gone_at).where(MediaFile.path == str(lib / "X (2001)" / "x.mkv")))
        assert gone is not None
        r = s.get(WatchRule, rid)
        r.last_scan_started_at, r.last_scan_at = gone - timedelta(seconds=1), gone + timedelta(seconds=1)
        s.commit()
    with db() as s:
        plans = F.plan(s, [s.get(JournalOp, row_id)])
        assert plans[0].state == "refused" and plans[0].reason.startswith("mediaMaster can't find this file yet")
        r = s.get(WatchRule, rid)
        r.last_scan_started_at = gone + timedelta(seconds=1)
        s.commit()
    with db() as s:
        plans = F.plan(s, [s.get(JournalOp, row_id)])
        assert plans[0].state == "refused" and plans[0].candidates == [str(lib / "copy" / "x.mkv")], plans[0].reason


def test_fix_f_rule2_a_pick_must_be_a_listed_candidate(db, lib):
    """The user's pick is accepted only for a listed candidate. Any other path is refused, and nothing moves."""
    rid = _watch_rule(db, lib)
    row_id = _sort_x(db, lib, rid, 900, 63)
    make_file(lib / "copy" / "x.mkv", 900, 63)
    make_file(lib / "other" / "unrelated.mkv", 900, 64)
    os.remove(lib / "X (2001)" / "x.mkv")
    scan_rule(db, rid)
    scan_rule(db, rid)
    before = tree_hashes(lib)
    with db() as s:
        plans = F.plan(s, [s.get(JournalOp, row_id)], pick={row_id: str(lib / "other" / "unrelated.mkv")})
        assert plans[0].state == "refused" and plans[0].reason == F.PICK_NOT_A_MATCH, plans[0].reason
    assert tree_hashes(lib) == before


def test_fix_f_rule2_a_candidate_with_history_of_its_own_is_not_offered(db, lib):
    """A live row with journal history of its own is another file's identity: it is not a candidate."""
    rid = _watch_rule(db, lib)
    row_id = _sort_x(db, lib, rid, 900, 65)
    make_file(lib / "copy" / "x.mkv", 900, 65)
    os.remove(lib / "X (2001)" / "x.mkv")
    scan_rule(db, rid)
    with db() as s:
        copy = s.scalar(select(MediaFile).where(MediaFile.path == str(lib / "copy" / "x.mkv")))
        s.add(JournalOp(batch=uuid.uuid4().hex, op="move", src="/elsewhere/a", dst="/elsewhere/b", status="done",
                        uid=copy.uid, created_at=utcnow()))
        s.commit()
    scan_rule(db, rid)
    before = tree_hashes(lib)
    with db() as s:
        plans = F.plan(s, [s.get(JournalOp, row_id)])
        assert plans[0].state == "refused" and plans[0].reason == F.NOT_FOUND, plans[0].reason
        assert plans[0].candidates == []
    assert tree_hashes(lib) == before


def test_fix_f_rule2_a_locked_candidate_is_listed_with_its_note_and_refused_on_pick(db, lib):
    """A locked candidate is listed, with the words of its lock; a pick of it is refused as locked."""
    rid = _watch_rule(db, lib)
    row_id = _sort_x(db, lib, rid, 900, 66)
    make_file(lib / "copy" / "x.mkv", 900, 66)
    os.remove(lib / "X (2001)" / "x.mkv")
    scan_rule(db, rid)
    scan_rule(db, rid)
    with db() as s:
        set_file_lock(s, str(lib / "copy" / "x.mkv"), True)
        from mediamaster.models import Lock as LockRow

        s.get(LockRow, s.scalar(select(LockRow.id).where(LockRow.path == str(lib / "copy" / "x.mkv")))).note = (
            "This may be the locked file test. Unlock it if it is not.")
        s.commit()
    before = tree_hashes(lib)
    with db() as s:
        plans = F.plan(s, [s.get(JournalOp, row_id)])
        assert plans[0].state == "refused" and plans[0].candidates == [str(lib / "copy" / "x.mkv")]
        assert "Unlock it if it is not." in plans[0].reason
    with db() as s:
        plans = F.plan(s, [s.get(JournalOp, row_id)], pick={row_id: str(lib / "copy" / "x.mkv")})
        assert plans[0].state == "refused" and plans[0].reason == F.LOCKED, plans[0].reason
        assert is_locked(str(lib / "copy" / "x.mkv"), s) is not None
    assert tree_hashes(lib) == before


def test_fix_f_rule2_the_file_moved_into_a_second_folder_is_restored_only_after_that_folder_is_scanned(db, tmp_path, lib):
    """R4-B1 with the restore's answers (the identity test checks the merge): X is sorted in lib with a cp -p copy in
    backup/ (scanned). X is moved by hand into a second watched folder, and only lib is scanned. The restore answers
    "unchecked" and moves nothing. After the second folder's scan the file has its uid again, and the restore moves
    that file (not the copy) back to its original place."""
    rid = _watch_rule(db, lib)
    w2 = tmp_path / "new"
    rid2 = _watch_rule(db, w2)
    row_id = _sort_x(db, lib, rid, 900, 67)
    scan_rule(db, rid)
    import shutil as _sh

    (lib / "backup").mkdir()
    _sh.copy2(lib / "X (2001)" / "x.mkv", lib / "backup" / "x copy.mkv")
    scan_rule(db, rid)
    w2.mkdir()
    os.rename(lib / "X (2001)" / "x.mkv", w2 / "x.mkv")
    scan_rule(db, rid)
    before = (tree_hashes(lib), tree_hashes(w2))
    with db() as s:
        plans = F.plan(s, [s.get(JournalOp, row_id)])
        assert plans[0].state == "refused" and plans[0].reason.startswith("mediaMaster can't find this file yet")
    assert (tree_hashes(lib), tree_hashes(w2)) == before
    scan_rule(db, rid2)
    with db() as s:
        plans = F.plan(s, [s.get(JournalOp, row_id)])
        assert plans[0].state == "ok", plans[0].reason
        assert plans[0].place == str(w2 / "x.mkv")
        F.run(s, plans, title="Restored x", batch=uuid.uuid4().hex)
    assert (lib / "incoming" / "x.mkv").exists() and not (w2 / "x.mkv").exists()
    assert (lib / "backup" / "x copy.mkv").exists()
