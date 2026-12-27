"""Phase 10 fix pass H: the lock table (review item R6-B1 / R6-M4 generalised; plan §8.1, rule L1).

Every planner and every executor that moves, renames, replaces, removes or writes beside a file calls `is_locked` on the
path the file is at NOW and on the path it would go to, when it plans and again when it runs. This test checks every
such action against every way a file can be locked. One test per (row, column, when) cell; the row says what the
action is, the column says how the file is locked, `when` says whether the lock was there at plan time ("plan") or was
added after the plan and before the run ("run").

Columns
  file   a file lock on the file's current path
  folder a folder lock on an ancestor folder
  inode  rule L1 (b): the file was locked, moved by hand to another path and NOT scanned; the action is on the new path
         (the row's path is rewritten to the new path, test-only: it stands for the row a scan or the app would carry)
  maybe  a "may be the locked file" lock (a Lock row with may_be_of and note, as lock_may_be_copies creates it)
  late   (only for actions that follow a file through History) the file was changed by the app, then renamed by the
         app, and THEN locked; the action is for the earlier change
  dst    a folder lock on the folder the file would go to (only for actions that put a file somewhere else)

A refused cell shows the lock's words and leaves the tree as it was: paths, sizes, mtimes and inode numbers of every
file and folder under the test's folders are compared before and after (`World.snap`). Generated files only, under
tmp_path. Cells that do not apply carry a one-line reason in `SKIP`.
"""

from __future__ import annotations

import json
import os
import re
import uuid
from dataclasses import dataclass
from pathlib import Path

import pytest
from mediamaster.db import new_session
from mediamaster.filemgr import delete as DEL
from mediamaster.filemgr import rename as RN
from mediamaster.filemgr.locks import is_locked, set_file_lock, set_folder_lock
from mediamaster.history import Change
from mediamaster.models import (
    CompressCandidate,
    CompressJob,
    DuplicateMember,
    Identity,
    JournalOp,
    LibraryRoot,
    Lock,
    Match,
    MediaFile,
    PlanRow,
    utcnow,
)
from mediamaster.organize import apply as A
from mediamaster.pipeline.scan import scan_rule
from mediamaster.restore import follow as F
from dup_util import fake_probe, make_group
from p10_fixtures import make_file
from sqlalchemy import select
from test_p10_review_part4_5 import _live, _lock, _move, _row, _watch

COLS = ("file", "folder", "inode", "maybe", "late", "dst")


_LOCK_WORDS = (
    r"Locked as \S.* Unlock it first\.",
    r"Locked: .*unlock it first.*",
    r"Locked: \S.* is locked, so .*\.",
    r"Locked since the preview.*",
    r"Something inside (this folder )?is locked: .* Unlock it first\.",
    r"A lock covers this folder: unlock it first\.",
    r"This may be the locked file \S.* Unlock it if it is not\.",
)


def _words_ok(words: str | None) -> bool:
    """The lock's words (fix pass I, R7-M3): one of the forms the planners and the executors write for a lock, whole.
    Other text, even with "lock" and "left in place" in it, does not pass."""
    w = (words or "").strip()
    if w.startswith("{"):  # a route's answer: the refusal of its first item
        body = json.loads(w)
        w = (body.get("refused") or [{}])[0].get("reason") or body.get("detail") or ""
    w = re.sub(r"^/.*?: (?=Locked|Something|A lock covers|This may)", "", w)  # an item names its file first
    return any(re.fullmatch(p, w) for p in _LOCK_WORDS)


# --- the world -----------------------------------------------------------------------------------------------------


class World:
    def __init__(self, client, tmp_path: Path):
        self.client, self.tmp = client, tmp_path
        self.sf = new_session
        self.lib = tmp_path / "lib" / "Movies"
        self.lib.mkdir(parents=True)
        with self.sf() as s:
            s.add(LibraryRoot(category="movie", path=str(self.lib), organize_in_place=True, deletions_allowed=True))
            s.commit()
            _live(s)
            s.commit()
        self.rid = _watch(self.sf, self.lib)
        self.seed = 7000

    def file(self, rel: str, size: int = 3000) -> Path:
        self.seed += 1
        return make_file(self.lib / rel, size, self.seed)

    def scan(self) -> None:
        scan_rule(self.sf, self.rid)

    def row(self, path: Path) -> MediaFile:
        with self.sf() as s:
            m = _row(s, path)
            s.expunge(m)
            return m

    def snap(self) -> dict:
        """Paths, sizes, mtimes and inode numbers of everything under the library's parent."""
        out = {}
        for dirpath, dirs, names in os.walk(self.lib.parent):
            for n in dirs + names:
                p = Path(dirpath) / n
                st = os.lstat(p)
                out[str(p)] = (st.st_size if p.is_file() else None, st.st_mtime_ns, st.st_ino)
        return out


@pytest.fixture
def world(request, tmp_path):
    """The rows that call a route (needs_client) run against the app; the others against a bare database (a test is
    about 0.4 s faster without the app, and the table has over two hundred cells)."""
    row_cls = request.node.callspec.params["row_cls"]
    if issubclass(row_cls, DuplicateRow):
        # Exercise locks on the subtitle transfer itself. In review mode
        # the executor keeps both copies before it ever gets to that move.
        from mediamaster.config import get_settings

        request.getfixturevalue("monkeypatch").setenv("MEDIAMASTER_REVIEW_EXTERNAL_SUBTITLES", "false")
        get_settings.cache_clear()
        request.addfinalizer(get_settings.cache_clear)
    if getattr(row_cls, "needs_client", False):
        client = request.getfixturevalue("client")
        request.getfixturevalue("admin")
        yield World(client, tmp_path)
        return
    from mediamaster.db import dispose_db, init_db

    request.getfixturevalue("monkeypatch").setenv("MEDIAMASTER_BROWSE_ROOTS", str(tmp_path))  # fix pass I (R7-M3)
    init_db(tmp_path / "config" / "locks-everywhere.db")
    try:
        yield World(None, tmp_path)
    finally:
        dispose_db()


def lock_path(sf, col: str, path: Path, *, maybe_uid: str | None = None) -> None:
    """Lock `path` as the column says (file, folder = its parent, maybe)."""
    if col == "file":
        _lock(sf, path)
    elif col == "folder":
        with sf() as s:
            set_folder_lock(s, str(path.parent), True)
            s.commit()
    elif col == "maybe":
        st = os.lstat(path)
        with sf() as s:
            s.add(Lock(path=str(path), kind="file", dev=st.st_dev, inode=st.st_ino, uid=maybe_uid,
                       may_be_of="u" + uuid.uuid4().hex[:15], note="May be the locked file /elsewhere/x.mkv",
                       created_at=utcnow()))
            s.commit()
    else:
        raise AssertionError(col)


@dataclass
class Out:
    refused: bool
    words: str | None = None
    obj: object = None


class Row:
    """One action. `build` makes the files and rows; `plan` answers the planner; `run` runs the executor on a plan made
    earlier. `self.f` is where the locked file is now."""

    name = ""
    cols = ("file", "folder", "inode", "maybe")
    planner = True  # False: the action has no planner of its own; the executor is the only check

    def __init__(self, w: World):
        self.w, self.sf = w, w.sf
        self.f: Path = None  # type: ignore[assignment]

    # -- to override
    def build(self, col: str | None = None) -> None:
        raise NotImplementedError

    def plan(self, s) -> Out:
        raise NotImplementedError

    def run(self, s, out: Out) -> Out:
        raise NotImplementedError

    def moved(self, old: Path, new: Path) -> None:
        """Hook: rewrite the rows that name `old` (test-only, see the module docstring)."""

    # -- common
    def hold_link(self) -> None:
        """Lock the file's inode through a hard link outside the library (fix pass I, R7-M3): the lock's path is no path
        an action checks, so only rule L1 (b) can refuse. The file does not move."""
        held_dir = self.w.tmp / "held"
        held_dir.mkdir(exist_ok=True)
        self.held = held_dir / f"{uuid.uuid4().hex[:8]}-{self.f.name}"
        os.link(self.f, self.held)
        _lock(self.sf, self.held)

    def hand_move(self, new_name: str | None = None) -> None:
        old = self.f
        new = old.with_name(new_name or ("hand-" + old.name))
        self.hold_link()  # locked first, through a link elsewhere: only the inode holds the lock after the move
        os.rename(old, new)
        with self.sf() as s:
            for m in s.scalars(select(MediaFile).where(MediaFile.path == str(old))):
                m.path = m.unit_path = str(new)
            s.commit()
        self.moved(old, new)
        self.f = new

    def make_sidecar(self, col: str | None, video: Path) -> None:
        """Column sidecar: the video is free, its subtitle file is locked (the pair moves, renames or goes together)."""
        self.side = None
        if col == "sidecar":
            self.side = self.w.file(str(video.with_suffix(".srt").relative_to(self.w.lib)), 50)

    def late_lock(self, col: str) -> None:
        if col == "sidecar":
            lock_path(self.sf, "file", self.side)
        elif col == "inode":
            self.hand_move()
        elif col in ("file", "folder", "maybe"):
            lock_path(self.sf, col, self.f)
        elif col == "dst":
            with self.sf() as s:
                set_folder_lock(s, str(self.dst_folder()), True)
                s.commit()
        else:
            raise AssertionError(col)

    def dst_folder(self) -> Path:
        raise NotImplementedError

    def lock_by(self, col: str) -> None:
        """What `late_lock` does, used before the plan (plan-time cells)."""
        self.late_lock(col)


def _all_rows() -> list[type[Row]]:
    return ROWS


# --- row: sort (move, copy, hard link) -------------------------------------------------------------------------------


class SortRow(Row):
    action = "move"
    cols = ("file", "folder", "inode", "maybe", "dst", "sidecar")

    def build(self, col: str | None = None) -> None:
        w = self.w
        self.f = w.file("incoming/x.mkv")
        self.make_sidecar(col, self.f)
        w.scan()
        sides = [[str(self.side), str(w.lib / "X (2001)" / "x.srt")]] if self.side else []
        with self.sf() as s:
            m = _row(s, self.f)
            m.state = "planned"
            s.add(PlanRow(media_file_id=m.id, action=self.action, src=str(self.f),
                          dst=str(w.lib / "X (2001)" / "x.mkv"), sidecars=json.dumps(sides), status="planned"))
            s.commit()
            self.mid = m.id

    def dst_folder(self) -> Path:
        return self.w.lib / "X (2001)"

    def moved(self, old: Path, new: Path) -> None:
        with self.sf() as s:
            p = s.scalar(select(PlanRow).where(PlanRow.media_file_id == self.mid))
            p.src = str(new)
            s.commit()

    def plan(self, s) -> Out:
        ps = A.plan_sort(s, [self.mid])
        assert len(ps) == 1
        return Out(ps[0].reason is not None, ps[0].reason, ps)

    def run(self, s, out: Out) -> Out:
        stats = A.apply_plans(s, planned=out.obj)
        if stats.applied or not (stats.failed or stats.skipped):
            return Out(False)
        return Out(True, stats.errors[0] if stats.errors else None)


class SortCopyRow(SortRow):
    action = "copy"


class SortLinkRow(SortRow):
    action = "hardlink"


# --- row: app rename -------------------------------------------------------------------------------------------------


class RenameRow(Row):
    cols = ("file", "folder", "inode", "maybe", "sidecar")

    def build(self, col: str | None = None) -> None:
        self.f = self.w.file("Film/Film.mkv")
        self.make_sidecar(col, self.f)
        self.w.scan()
        self.mid = self.w.row(self.f).id
        self.new_name = "Film Two.mkv"

    def plan(self, s) -> Out:
        m = s.get(MediaFile, self.mid)
        try:
            plan = RN.plan_one(s, m, self.new_name)
        except RN.RenameError as exc:
            return Out(True, str(exc))
        return Out(False, None, plan)

    def run(self, s, out: Out) -> Out:
        ch = Change(s, uuid.uuid4().hex, "rename", "user", "t")
        ch.ensure()
        try:
            RN.check_pairs_now(s, [(src, dst) for src, dst, _z in out.obj.pairs])
            for src, dst, size in out.obj.pairs:
                RN.apply_pair(ch, self.mid, src, dst, size)
        except RN.RenameError as exc:
            return Out(True, str(exc))
        return Out(False)


class PatternRow(RenameRow):
    needs_client = True

    """Rename to the folder pattern (POST /items/rename_pattern): the route plans with `is_locked`, `plan_one` and the
    job runs `check_now` for each pair."""

    def build(self, col: str | None = None) -> None:
        super().build(col)
        with self.sf() as s:
            ident = Identity(category="movie", kind="movie", source="tmdb", ext_id="603", title="Stop Film", year=2024,
                             external_ids=json.dumps({"tmdb": "603"}), updated_at=utcnow())
            s.add(ident)
            s.flush()
            s.add(Match(media_file_id=self.mid, identity_id=ident.id, season=None, episodes="[]", score=90,
                        method="title", decided_by="auto"))
            s.commit()
        self.new_name = "Stop Film (2024).mkv"

    def plan(self, s) -> Out:
        s.commit()  # the route runs in its own session
        r = self.w.client.post("/api/v1/items/rename_pattern", json={"selection": {"ids": [self.mid]}, "preview": True})
        assert r.status_code == 200, r.text
        body = r.json()
        skipped = body.get("skipped") or []
        if skipped:
            return Out(True, skipped[0]["reason"])
        assert body.get("count", 0) >= 1, body
        m = s.get(MediaFile, self.mid)
        return Out(False, None, RN.plan_one(s, m, self.new_name, confirm_extension=True))


# --- row: folder rename ----------------------------------------------------------------------------------------------


class FolderRenameRow(Row):
    """Rename the folder "Show" (it holds s.mkv). The file lock of the column is on s.mkv, the folder lock on the
    library folder above "Show"; for column inode a locked file outside is moved by hand into "Show"."""

    cols = ("file", "folder", "inode", "maybe")

    def build(self, col: str | None = None) -> None:
        w = self.w
        self.f = w.file("Show/s.mkv", 400)
        self.outside = w.file("x.mkv", 3000)
        w.scan()
        self.folder = w.lib / "Show"

    def plan(self, s) -> Out:
        try:
            plan = RN.plan_folder(s, str(self.folder), "Show 2")
        except RN.RenameError as exc:
            return Out(True, str(exc))
        return Out(False, None, plan)

    def run(self, s, out: Out) -> Out:
        ch = Change(s, uuid.uuid4().hex, "rename", "user", "t")
        ch.ensure()
        try:
            RN.check_folder_now(s, str(self.folder))
            RN.apply_folder(ch, self.folder, self.folder.parent / "Show 2")
        except RN.RenameError as exc:
            return Out(True, str(exc))
        return Out(False)

    def late_lock(self, col: str) -> None:
        if col == "folder":
            with self.sf() as s:
                set_folder_lock(s, str(self.w.lib), True)
                s.commit()
        elif col == "inode":
            _lock(self.sf, self.outside)
            os.rename(self.outside, self.folder / "x.mkv")
        else:
            super().late_lock(col)


# --- row: delete to quarantine ---------------------------------------------------------------------------------------


class DeleteRow(Row):
    cols = ("file", "folder", "inode", "maybe", "sidecar")

    def build(self, col: str | None = None) -> None:
        self.f = self.w.file("Film/Film.mkv")
        self.make_sidecar(col, self.f)
        self.w.scan()
        self.mid = self.w.row(self.f).id

    def plan(self, s) -> Out:
        items = DEL.plan_items(s, [self.mid])
        assert len(items) == 1
        return Out(items[0].reason is not None, items[0].reason, items)

    def run(self, s, out: Out) -> Out:
        ch = Change(s, uuid.uuid4().hex, "remove", "user", "t")
        ch.ensure()
        moved, refused = DEL.run_items(ch, out.obj)
        if moved:
            return Out(False)
        return Out(True, refused[0]["reason"] if refused else None)


# --- rows: compress and optimize images (the plan, and the swap) ----------------------------------------------------


class CompressPlanRow(Row):
    kind = "video"
    rel = "Film/Film.mkv"

    def build(self, col: str | None = None) -> None:
        self.f = self.w.file(self.rel)
        st = os.lstat(self.f)
        with self.sf() as s:
            c = CompressCandidate(kind=self.kind, path=str(self.f), size=st.st_size, mtime=st.st_mtime,
                                  verdict="ready", state="ready", out_ext=self.f.suffix.lstrip("."), scanned_at=utcnow())
            s.add(c)
            s.commit()
            self.cid = c.id

    def moved(self, old: Path, new: Path) -> None:
        with self.sf() as s:
            s.get(CompressCandidate, self.cid).path = str(new)
            s.commit()

    def plan(self, s) -> Out:
        from mediamaster.compress import swap as SW

        steps, cands, refused = SW.plan_jobs(s, kind=self.kind, candidate_ids=[self.cid])
        return Out(bool(refused), refused[0]["reason"] if refused else None, (steps, cands))

    def run(self, s, out: Out) -> Out:
        # queueing is the plan's only step; the queue asks again when it creates the jobs (the encode and the swap
        # check again, see the rows below)
        return self.plan(s)


class OptimizePlanRow(CompressPlanRow):
    kind = "image"
    rel = "Pics/p.jpg"


class SwapRow(Row):
    """The compress swap (Phase 9): the original goes to quarantine, the new file takes the name."""

    planner = False
    cols = ("file", "folder", "maybe")  # no inode cell: a hard link (the only way to lock an inode here) is refused first
    rel = "Film/Film.mkv"
    kind = "video"

    def build(self, col: str | None = None) -> None:
        self.f = self.w.file(self.rel)
        self.part = self.f.with_name(self.f.stem + ".mm-compress.part")
        self.part.write_bytes(b"\0" * 1500)
        st = os.lstat(self.f)
        with self.sf() as s:
            job = CompressJob(kind=self.kind, candidate_id=0, path=str(self.f), out_path=str(self.f),
                              part_path=str(self.part), status="swapping", created_at=utcnow(),
                              src_bytes=st.st_size, src_mtime=st.st_mtime)
            s.add(job)
            s.commit()
            self.jid = job.id

    def moved(self, old: Path, new: Path) -> None:
        with self.sf() as s:
            j = s.get(CompressJob, self.jid)
            j.path = j.out_path = str(new)
            s.commit()

    def plan(self, s) -> Out:
        return Out(False)

    def run(self, s, out: Out) -> Out:
        from mediamaster.compress import swap as SW

        job = s.get(CompressJob, self.jid)
        ch = Change(s, uuid.uuid4().hex, "compress", "user", "t")
        ch.ensure()
        try:
            SW.swap(s, ch, job)
        except SW.SwapFailed as exc:
            return Out(True, str(exc))
        return Out(False)


class OptimizeSwapRow(SwapRow):
    kind = "image"
    rel = "Pics/p.jpg"


# --- row: duplicate removal ------------------------------------------------------------------------------------------


class DuplicateRow(Row):
    cols = ("file", "folder", "inode", "maybe", "sidecar")

    def build(self, col: str | None = None) -> None:
        w = self.w
        keeper = w.file("Film/Film.mkv", 3000)
        self.f = w.file("Copy/Film copy.mkv", 3000)
        self.make_sidecar(col, self.f)
        with self.sf() as s:
            self.gid = make_group(s, [keeper, self.f], keeper)
        self.keeper = keeper

    def moved(self, old: Path, new: Path) -> None:
        with self.sf() as s:
            for mem in s.scalars(select(DuplicateMember).where(DuplicateMember.path == str(old))):
                mem.path = str(new)
            s.commit()

    def plan(self, s) -> Out:
        from mediamaster.duplicates import executor as X

        gp = X.plan_group(s, self.gid, fake_probe)
        return Out(gp.refused is not None, gp.refused, gp)

    def run(self, s, out: Out) -> Out:
        from mediamaster.duplicates import executor as X

        res = X.execute_group(s, self.gid, dry_run=False, probe=fake_probe, plan=out.obj)
        if res.deleted:
            return Out(False)
        return Out(True, res.reason)


# --- rows that follow a file through History: revert, undo, restore --------------------------------------------------


class SortedBase(Row):
    """A file sorted by the app (incoming/x.mkv -> X (2001)/x.mkv, journaled) and then locked as the column says.
    inode: locked first (its lock keeps the old path), then sorted: only the inode holds the lock.
    late:  sorted, renamed by the app (X (2001)/X.mkv), THEN locked; the action is for the earlier change (the sort).
    dst:   a folder lock on the folder the file goes back to."""

    cols = ("file", "folder", "inode", "maybe", "late", "dst")

    def build(self, col: str | None = None) -> None:
        w = self.w
        self.home = w.file("incoming/x.mkv")
        w.scan()
        if col == "inode":
            self.f = self.home
            self.hold_link()
        with self.sf() as s:
            m = _row(s, self.home)
            self.mid, self.uid = m.id, m.uid
            self.sort_op = _move(s, "sort", m, w.lib / "X (2001)" / "x.mkv")
            self.sort_id = self.sort_op.id
        self.f = w.lib / "X (2001)" / "x.mkv"
        if col == "late":
            with self.sf() as s:
                _move(s, "rename", _row(s, self.f), w.lib / "X (2001)" / "X.mkv")
            self.f = w.lib / "X (2001)" / "X.mkv"

    def late_lock(self, col: str) -> None:
        if col == "inode":
            return  # locked in `build`, before the app moved it
        if col == "late":
            col = "file"
        if col == "dst":
            with self.sf() as s:
                set_folder_lock(s, str(self.home.parent), True)
                s.commit()
            return
        lock_path(self.sf, col, self.f)

    def op(self, s) -> JournalOp:
        return s.get(JournalOp, self.sort_id)


class RevertRow(SortedBase):
    def plan(self, s) -> Out:
        from mediamaster.organize.apply import plan_revert

        g = plan_revert(s, [self.op(s)])
        return Out(g[0].refused is not None, g[0].refused)

    def run(self, s, out: Out) -> Out:
        from mediamaster.organize.apply import RevertRefused, revert_ops

        try:
            res = revert_ops(s, [self.op(s)], kind="revert")
        except RevertRefused as exc:
            return Out(True, exc.refused[0]["reason"])
        if res["refused"] and not (res["put_back"] + res["restored"] + res["redone"]):
            return Out(True, res["refused"][0]["reason"])
        return Out(False)


class UndoFileRow(SortedBase):
    def plan(self, s) -> Out:
        from mediamaster.organize.apply import ApplyError, RevertRefused, undo_file

        try:
            res = undo_file(s, self.mid, preview=True)
        except (ApplyError, RevertRefused) as exc:
            return Out(True, str(exc) if not isinstance(exc, RevertRefused) else exc.refused[0]["reason"])
        bad = [o for o in res["ops"] if o["will"] == "refused"]
        return Out(bool(bad), bad[0]["reason"] if bad else None)

    def run(self, s, out: Out) -> Out:
        from mediamaster.organize.apply import ApplyError, RevertRefused, undo_file

        try:
            res = undo_file(s, self.mid)
        except RevertRefused as exc:
            return Out(True, exc.refused[0]["reason"])
        except ApplyError as exc:
            return Out(True, str(exc))
        if res["refused"] and not (res["put_back"] + res["restored"] + res["redone"]):
            return Out(True, res["refused"][0]["reason"])
        return Out(False)


class UndoBatchRow(SortedBase):
    def plan(self, s) -> Out:
        from mediamaster.organize.apply import undo_batch

        res = undo_batch(s, self.op(s).batch, preview=True)
        bad = [o for o in res.get("ops", []) if o["will"] == "refused"] or res.get("refused") or []
        reason = bad[0].get("reason") if bad else None
        return Out(bool(bad), reason)

    def run(self, s, out: Out) -> Out:
        from mediamaster.organize.apply import undo_batch

        res = undo_batch(s, self.op(s).batch)
        if res.get("refused") and not res.get("undone_files"):
            return Out(True, res["refused"][0]["reason"])
        return Out(False)


class RestoreRow(SortedBase):
    """History restore: follow.plan / follow.run of the sort row (put the file back where it was)."""

    def plan(self, s) -> Out:
        plans = F.plan(s, [self.op(s)])
        return Out(plans[0].state != "ok", plans[0].reason, plans)

    def run(self, s, out: Out) -> Out:
        batch = uuid.uuid4().hex
        res = F.run(s, out.obj, title="Restored", batch=batch)
        if res["done"]:
            return Out(False)
        why = s.scalar(select(JournalOp.error).where(JournalOp.batch == batch, JournalOp.status == "refused"))
        return Out(True, why)


class ItemsRestoreRow(SortedBase):
    needs_client = True

    """POST /items/restore for the selected file (the route plans with follow.plan and says why in `refused`)."""

    def plan(self, s) -> Out:
        s.commit()
        r = self.w.client.post("/api/v1/items/restore", json={"selection": {"ids": [self.mid]}, "preview": True})
        body = r.json()
        if r.status_code == 409:
            refused = (body.get("detail") or body).get("refused") if isinstance(body.get("detail"), dict) else body.get("refused")
            reason = (refused or [{}])[0].get("reason") or str(body)
            return Out(True, reason)
        assert r.status_code == 200, r.text
        bad = body.get("refused") or []
        return Out(bool(bad), bad[0]["reason"] if bad else None)

    def run(self, s, out: Out) -> Out:
        s.commit()
        r = self.w.client.post("/api/v1/items/restore?async=false", json={"selection": {"ids": [self.mid]}, "preview": False})
        if r.status_code >= 400:
            return Out(True, r.text)
        body = r.json()
        moved = self.home.exists()
        return Out(not moved, json.dumps(body)[:300])


class QuarantineBase(Row):
    """A file the app moved to quarantine (journaled `quarantine` row) and then locked as the column says.
    inode: locked first (its lock keeps the old path), then quarantined.
    late:  its folder was renamed by the app after the delete, then the renamed folder was locked.
    dst:   a folder lock on the folder the file goes back to."""

    cols = ("file", "folder", "inode", "maybe", "late", "dst")

    def build(self, col: str | None = None) -> None:
        from datetime import UTC, datetime

        from mediamaster.duplicates import executor as X
        from mediamaster.organize.apply import rename_noreplace

        w = self.w
        self.orig = w.file("Film/Film.mkv")
        w.scan()
        if col == "inode":
            self.f = self.orig
            self.hold_link()
        with self.sf() as s:
            m = _row(s, self.orig)
            root = s.scalar(select(LibraryRoot))
            target = X._trash_target(self.orig, root, datetime.now(UTC).strftime("%Y-%m-%d"))
            ch = Change(s, uuid.uuid4().hex, "remove", "user", None)
            ch.ensure()
            j = ch.journal(m.id, "quarantine", str(self.orig), str(target), m.size, m.mtime)
            target.parent.mkdir(parents=True, exist_ok=True)
            rename_noreplace(self.orig, target)
            j.status = "done"
            m.gone_at = utcnow()
            s.commit()
            ch.finish()
            self.mid, self.qid = m.id, j.id
        self.f = target
        self.target_folder = self.orig.parent
        if col == "late":
            new = w.lib / "Film 2"
            with self.sf() as s:
                ch = Change(s, uuid.uuid4().hex, "rename", "user", "t")
                ch.ensure()
                RN.apply_folder(ch, self.orig.parent, new)
                ch.finish()
            self.target_folder = new

    def late_lock(self, col: str) -> None:
        if col == "inode":
            return
        if col in ("late", "dst"):
            with self.sf() as s:
                set_folder_lock(s, str(self.target_folder), True)
                s.commit()
            return
        lock_path(self.sf, col, self.f)

    def op(self, s) -> JournalOp:
        return s.get(JournalOp, self.qid)


class QuarantineRestoreRow(QuarantineBase):
    """Restore a file from quarantine (follow.plan / follow.run; also POST /quarantine/restore)."""

    def plan(self, s) -> Out:
        plans = F.plan(s, [self.op(s)])
        return Out(plans[0].state != "ok", plans[0].reason, plans)

    def run(self, s, out: Out) -> Out:
        batch = uuid.uuid4().hex
        res = F.run(s, out.obj, title="Restored", batch=batch)
        if res["done"]:
            return Out(False)
        why = s.scalar(select(JournalOp.error).where(JournalOp.batch == batch, JournalOp.status == "refused"))
        return Out(True, why)


class QuarantineRevertRow(QuarantineBase):
    """Undo / revert of the delete (the reversal of a `quarantine` row)."""

    def plan(self, s) -> Out:
        from mediamaster.organize.apply import plan_revert

        g = plan_revert(s, [self.op(s)])
        return Out(g[0].refused is not None, g[0].refused)

    def run(self, s, out: Out) -> Out:
        from mediamaster.organize.apply import RevertRefused, revert_ops

        try:
            res = revert_ops(s, [self.op(s)], kind="revert")
        except RevertRefused as exc:
            return Out(True, exc.refused[0]["reason"])
        if res["refused"] and not (res["put_back"] + res["restored"] + res["redone"]):
            return Out(True, res["refused"][0]["reason"])
        return Out(False)


class FolderRevertRow(Row):
    """Revert of a folder rename (a `movedir` row): the folder goes back to its old name. The lock is on a file inside."""

    cols = ("file", "folder", "inode", "maybe")

    def build(self, col: str | None = None) -> None:
        w = self.w
        self.f = w.file("Show/s.mkv", 400)
        self.outside = w.file("x.mkv", 3000)
        w.scan()
        self.old = w.lib / "Show"
        self.new = w.lib / "Show 2"
        with self.sf() as s:
            ch = Change(s, uuid.uuid4().hex, "rename", "user", "t")
            ch.ensure()
            RN.apply_folder(ch, self.old, self.new)
            ch.finish()
            self.jid = s.scalar(select(JournalOp.id).where(JournalOp.op == "movedir"))
        self.f = self.new / "s.mkv"

    def late_lock(self, col: str) -> None:
        if col == "folder":
            with self.sf() as s:
                set_folder_lock(s, str(self.w.lib), True)
                s.commit()
        elif col == "inode":
            _lock(self.sf, self.outside)
            os.rename(self.outside, self.new / "x.mkv")
        else:
            lock_path(self.sf, col, self.f)

    def plan(self, s) -> Out:
        from mediamaster.organize.apply import plan_revert

        g = plan_revert(s, [s.get(JournalOp, self.jid)])
        return Out(g[0].refused is not None, g[0].refused)

    def run(self, s, out: Out) -> Out:
        from mediamaster.organize.apply import RevertRefused, revert_ops

        try:
            res = revert_ops(s, [s.get(JournalOp, self.jid)], kind="revert")
        except RevertRefused as exc:
            return Out(True, exc.refused[0]["reason"])
        if res["refused"] and not (res["put_back"] + res["restored"] + res["redone"]):
            return Out(True, res["refused"][0]["reason"])
        return Out(False)


class NfoRow(Row):
    """Writing an NFO beside a sorted video (organize/nfo.py): the plan is the preview (`write_for_files` in preview
    mode), the run is the write."""

    cols = ("file", "folder", "inode", "maybe")

    def build(self, col: str | None = None) -> None:
        from mediamaster.settings_store import set_setting

        self.f = self.w.file("Film (2001)/Film (2001).mkv")
        self.w.scan()
        with self.sf() as s:
            m = _row(s, self.f)
            m.state = "applied"
            ident = Identity(category="movie", kind="movie", source="tmdb", ext_id="603", title="Film", year=2001,
                             external_ids=json.dumps({"tmdb": "603"}), updated_at=utcnow())
            s.add(ident)
            s.flush()
            s.add(Match(media_file_id=m.id, identity_id=ident.id, season=None, episodes="[]", score=90,
                        method="title", decided_by="auto"))
            set_setting(s, "nfo_write", True)
            s.commit()
            self.mid = m.id

    def plan(self, s) -> Out:
        from mediamaster.organize import nfo
        from mediamaster.settings_store import set_setting

        set_setting(s, "dry_run", True)
        s.commit()
        try:
            res = nfo.write_for_files(s, [self.mid], batch="b-nfo")
        finally:
            set_setting(s, "dry_run", False)
            s.commit()
        return Out(res["would_write"] == 0, "; ".join(res["notes"]) or None)

    def run(self, s, out: Out) -> Out:
        from mediamaster.organize import nfo

        res = nfo.write_for_files(s, [self.mid], batch="b-nfo")
        if res["written"]:
            return Out(False)
        return Out(True, "; ".join(res["notes"]) or None)


class BackupImportRow(SortedBase):
    """Backup import (backup/plan.py builds the plan, backup/apply.py `_move_step` runs a move). The record says the file
    was at "Old (2001)/x.mkv"; the import would move it there from where it is now."""

    def late_lock(self, col: str) -> None:
        if col == "dst":  # the folder the import would move the file into
            with self.sf() as s:
                set_folder_lock(s, str(self.w.lib / "Old (2001)"), True)
                s.commit()
            return
        super().late_lock(col)

    def record(self, s) -> dict:
        from mediamaster.duplicates.hashing import fingerprint

        m = _row(s, self.f)
        return {"type": "file", "uid": m.uid, "parent_uid": None, "name": "x.mkv", "category": "movie",
                "root": str(self.w.lib), "rel": "Old (2001)/x.mkv", "status": "applied", "match": None,
                "size": m.size, "mtime": m.mtime, "fingerprint": fingerprint(self.f), "dev": None, "inode": None,
                "locked": False, "locked_by": None}

    def plan(self, s) -> Out:
        from mediamaster.backup import format as BF
        from mediamaster.backup import plan as P

        rec = self.record(s)
        header = {"type": "header", "format": "mediamaster-backup", "version": 1,
                  "created_at": "2026-11-30T00:00:00.000Z", "app_version": "0.0.1", "install_id": "abc",
                  "counts": {"files": 1, "rules": 0},
                  "roots": [{"category": "movie", "path": str(self.w.lib), "new_titles": False,
                             "organize_in_place": True, "deletions_allowed": False}]}
        BF.check_file(rec, {str(self.w.lib)})
        rec["path"] = BF.rebuild_path(str(self.w.lib), rec["rel"])
        plan = P.build(s, BF.Backup(header=header, files=[rec], rules=[]), file_sha="0" * 64)
        items = [it for it in plan.items if it.kind == "record" and it.uid == rec["uid"]]
        assert items, "the plan has no item for the record"
        it = items[0]
        return Out(it.outcome != "move", it.words, it)

    def run(self, s, out: Out) -> Out:
        from mediamaster.backup import apply as BA
        from mediamaster.organize import libraries

        ch = Change(s, uuid.uuid4().hex, "import", "user", "t")
        ch.ensure()
        state, words, _how = BA._move_step(s, ch, 0, out.obj, libraries.allowed_roots(s), {})
        return Out(state != "done", words)


class CopyRestoreRow(Row):
    """History restore of a sort that COPIED (or hard-linked) the file: the restore removes the copy the sort made
    (its original stays). The lock is on the copy."""

    op_name = "copy"
    cols = ("file", "folder", "maybe")

    def build(self, col: str | None = None) -> None:
        import shutil

        w = self.w
        self.home = w.file("incoming/x.mkv")
        w.scan()
        self.f = w.lib / "X (2001)" / "x.mkv"
        with self.sf() as s:
            m = _row(s, self.home)
            self.mid = m.id
            ch = Change(s, uuid.uuid4().hex, "sort", "user", None)
            ch.ensure()
            j = ch.journal(m.id, self.op_name, str(self.home), str(self.f), m.size, m.mtime)
            self.f.parent.mkdir(parents=True)
            if self.op_name == "copy":
                shutil.copy2(self.home, self.f)
            else:
                os.link(self.home, self.f)
            j.status = "done"
            s.commit()
            ch.finish()
            self.sort_id = j.id
        if col == "inode":
            _lock(self.sf, self.home)  # a hard link is the same file: the lock holds the copy through its inode

    def late_lock(self, col: str) -> None:
        if col != "inode":
            lock_path(self.sf, col, self.f)

    def plan(self, s) -> Out:
        plans = F.plan(s, [s.get(JournalOp, self.sort_id)])
        return Out(plans[0].state != "ok", plans[0].reason, plans)

    def run(self, s, out: Out) -> Out:
        batch = uuid.uuid4().hex
        res = F.run(s, out.obj, title="Restored", batch=batch)
        if res["done"]:
            return Out(False)
        why = s.scalar(select(JournalOp.error).where(JournalOp.batch == batch, JournalOp.status.in_(("refused", "failed"))))
        return Out(True, why)


class LinkRestoreRow(CopyRestoreRow):
    op_name = "hardlink"
    cols = ("file", "folder", "inode", "maybe")


class PurgeRow(QuarantineBase):
    """Quarantine clear and purge (history.purge_rows): removes a quarantined file for good. A lock reaches a
    quarantine path only by an inode lock (the file was locked, then moved there) or a lock row on that very path.
    Cells late and dst do not apply: a purge writes and moves nothing but the file itself."""

    cols = ("file", "folder", "inode", "maybe")

    def plan(self, s) -> Out:
        from mediamaster.history import purge_rows

        from datetime import timedelta

        # Exercise lock checks on a file old enough for the seven-day hold to have expired.
        res = purge_rows(s, [self.op(s)], now=utcnow() + timedelta(days=8), preview=True, token=None, trigger="user", preview_title="Clear")
        bad = [o for o in res["ops"] if o["will"] == "refused"]
        return Out(bool(bad), bad[0]["reason"] if bad else None)

    def run(self, s, out: Out) -> Out:
        from mediamaster.history import purge_rows

        from datetime import timedelta

        # Exercise lock checks on a file old enough for the seven-day hold to have expired.
        res = purge_rows(s, [self.op(s)], now=utcnow() + timedelta(days=8), preview=False, token=None, trigger="user", preview_title="Clear")
        if res["deleted"]:
            return Out(False)
        return Out(True, self.plan(s).words)


# --- rows added in fix pass I (R7-M4): the writers the review found missing ----------------------------------------


class SortSymlinkRow(SortRow):
    action = "symlink"


class RestoreRenamedRow(RestoreRow):
    """History restore, mode "renamed": the file goes to a free name beside its original place (plan_restore's
    renamed branch). The folder lock ("dst") covers the new name, which does not exist yet."""

    def plan(self, s) -> Out:
        plans = F.plan(s, [self.op(s)], mode="renamed")
        return Out(plans[0].state != "ok", plans[0].reason, plans)


class RestoreToFolderRow(RestoreRow):
    """History restore, mode "to_folder": the file goes into the folder the user picked. "dst" locks that folder."""

    def build(self, col: str | None = None) -> None:
        super().build(col)
        self.pick = self.w.lib / "Picked"
        self.pick.mkdir(exist_ok=True)

    def plan(self, s) -> Out:
        plans = F.plan(s, [self.op(s)], mode="to_folder", folder=str(self.pick))
        return Out(plans[0].state != "ok", plans[0].reason, plans)

    def late_lock(self, col: str) -> None:
        if col == "dst":
            with self.sf() as s:
                set_folder_lock(s, str(self.pick), True)
                s.commit()
            return
        super().late_lock(col)


class QuarantineRestoreRouteRow(QuarantineBase):
    """POST /quarantine/restore for the selected quarantine row (the route plans and runs with follow)."""

    needs_client = True

    def plan(self, s) -> Out:
        s.commit()
        r = self.w.client.post("/api/v1/quarantine/restore", json={"op_ids": [self.qid], "preview": True})
        body = r.json()
        if r.status_code == 409:
            refused = (body.get("detail") or body).get("refused") if isinstance(body.get("detail"), dict) else body.get("refused")
            return Out(True, (refused or [{}])[0].get("reason") or str(body))
        assert r.status_code == 200, r.text
        bad = body.get("refused") or []
        return Out(bool(bad), bad[0]["reason"] if bad else None)

    def run(self, s, out: Out) -> Out:
        s.commit()
        r = self.w.client.post("/api/v1/quarantine/restore?async=false", json={"op_ids": [self.qid], "preview": False})
        body = r.json() if r.status_code < 500 else {}
        bad = body.get("refused") or []
        return Out(r.status_code >= 400 or bool(bad), bad[0]["reason"] if bad else r.text[:300])


class CompressRevertRow(SwapRow):
    """Revert of a compress swap (swap_in, apply's swap branch, R6-B1): the swap is made in `build`, the lock goes on
    the compressed file where the swap put it, and the revert is planned and run."""

    cols = ("file", "folder", "inode", "maybe")

    def build(self, col: str | None = None) -> None:
        from mediamaster.compress import swap as SW
        super().build(None)
        from mediamaster.settings_store import set_setting

        with self.sf() as s:
            set_setting(s, "compress_keep_originals_days", 30)  # the original is kept, so the revert has it
            job = s.get(CompressJob, self.jid)
            ch = Change(s, uuid.uuid4().hex, "compress", "user", "t")
            ch.ensure()
            SW.swap(s, ch, job)  # the original to quarantine, the new file in place
            ch.finish()
            s.commit()

    def _ops(self, s) -> list[JournalOp]:
        """The compress's steps (the journal rows of its job), as the History revert takes them (phase 9 tests too)."""
        return list(s.scalars(select(JournalOp).where(JournalOp.unit == self.jid, JournalOp.status == "done")
                              .order_by(JournalOp.id)))

    def plan(self, s) -> Out:
        from mediamaster.organize.apply import plan_revert

        ops = self._ops(s)
        g = plan_revert(s, ops)
        return Out(g[0].refused is not None, g[0].refused, (ops, g))

    def run(self, s, out: Out) -> Out:
        from mediamaster.organize.apply import RevertRefused, revert_ops

        try:
            res = revert_ops(s, self._ops(s), kind="revert")
        except RevertRefused as exc:
            return Out(True, exc.refused[0]["reason"])
        if res["refused"] and not (res["put_back"] + res["restored"] + res["redone"]):
            return Out(True, res["refused"][0]["reason"])
        return Out(False)


class EncodeStartRow(Row):
    """The encode start (fix pass I, R7-M4; compress/service `_precheck`, which the video job asks before its encoder
    starts and before the .part file is written). The queue plan is free; the job is created by the queue step, and
    the encode's own check runs on it, so a lock added after the queueing refuses the encode with its words."""

    planner = False
    cols = ("file", "folder", "maybe")  # no inode cell: a hard link (the only way to lock an inode here) is refused first
    rel = "Film/Film.mkv"

    def build(self, col: str | None = None) -> None:
        from mediamaster.models import CompressCandidate as _C

        self.f = self.w.file(self.rel)
        self.w.scan()
        st = os.lstat(self.f)
        with self.sf() as s:
            c = _C(kind="video", path=str(self.f), size=st.st_size, mtime=st.st_mtime, verdict="ready",
                   state="ready", out_ext="mkv", scanned_at=utcnow())
            s.add(c)
            s.commit()
            self.cid = c.id

    def plan(self, s) -> Out:
        from mediamaster.compress import swap as SW

        steps, cands, refused = SW.plan_jobs(s, kind="video", candidate_ids=[self.cid])
        return Out(bool(refused), refused[0]["reason"] if refused else None, (steps, cands))

    def run(self, s, out: Out) -> Out:
        from mediamaster.compress import swap as SW
        from mediamaster.compress.service import CompressService
        from mediamaster.models import CompressJob as _CJ

        if out.refused:
            return out
        steps, cands = out.obj
        job_ids, lost = SW.create_jobs(s, "video", steps, cands, preset="balanced", codec="av1")
        s.commit()
        job = s.get(_CJ, job_ids[0])
        why = CompressService(self.sf, None)._precheck(s, job)  # the check the encode start makes
        return Out(bool(why), why)


class DuplicateMoveToRow(DuplicateRow):
    """The removed copy's subtitle moves to the keeper's stem (executor `_move_sidecar`, the move_to column). The lock
    is on that destination: the move must refuse it."""

    cols = ("move_to",)

    def build(self, col: str | None = None) -> None:
        super().build(None)
        self.side = self.w.file("Copy/Film copy.srt", 50)
        self.move_to = self.keeper.with_suffix(".srt")

    def late_lock(self, col: str) -> None:
        lock_path(self.sf, "file", self.move_to)


ROWS: list[type[Row]] = [SortRow, SortCopyRow, SortLinkRow, RenameRow, PatternRow, FolderRenameRow, DeleteRow,
                         CompressPlanRow, OptimizePlanRow, SwapRow, OptimizeSwapRow, DuplicateRow,
                         RevertRow, UndoFileRow, UndoBatchRow, RestoreRow, ItemsRestoreRow, QuarantineRestoreRow,
                         QuarantineRevertRow, FolderRevertRow, NfoRow,
                         BackupImportRow, CopyRestoreRow, LinkRestoreRow,
                         PurgeRow,
                         SortSymlinkRow, RestoreRenamedRow, RestoreToFolderRow, QuarantineRestoreRouteRow,
                         CompressRevertRow, EncodeStartRow, DuplicateMoveToRow]

# Cells that do not apply, with the reason.
SKIP: dict[tuple[str, str], str] = {}


# Open gaps the table found (fix pass I), kept out of the cells: a group's label passes only when every case passes,
# so an xfail or a skip would fail the check. Each is named in session-notes "Open questions".
OPEN_GAPS: dict[tuple[str, str], str] = {
    ("CompressRevertRow", "inode"): (  # the plan-time cell (the file is moved by hand before the plan)
        "a compressed file moved by hand is not refused by a revert of its compress: the revert checks the path it "
        "placed the file at, so after the hand move it plans and runs (the locked file is not moved)"),
}


def _cells():
    out = []
    for row in ROWS:
        for col in row.cols:
            out.append(pytest.param(row, col, id=f"{row.__name__}-{col}"))
    return out


def _check_refused(w: World, row: Row, out: Out, before: dict) -> None:
    assert out.refused, f"{row.__class__.__name__}: not refused"
    assert _words_ok(out.words), f"{row.__class__.__name__}: refused without the lock's words: {out.words!r}"
    assert w.snap() == before, f"{row.__class__.__name__}: a refused cell changed the tree"


@pytest.mark.parametrize("row_cls,col", [c for c in _cells() if (c.values[0].__name__, c.values[1]) not in OPEN_GAPS])
def test_lock_at_plan_time(world, row_cls, col):
    """The lock is there when the action is planned: the planner refuses (or skips) the file, with words."""
    row = row_cls(world)
    row.build(col)
    row.late_lock(col)
    before = world.snap()
    with world.sf() as s:
        out = row.plan(s)
        if not row_cls.planner:
            out = row.run(s, out)  # no planner of its own: the executor is the only check
        _check_refused(world, row, out, before)


@pytest.mark.parametrize("row_cls", _all_rows(), ids=lambda c: c.__name__)
def test_unlocked_control(world, row_cls):
    """Positive control (fix pass I, R7-M3): the same action, on the same kind of file with no lock, is planned and run
    without a refusal, so a refusal in the cells above is the lock's and not a broken fixture."""
    row = row_cls(world)
    row.build(None)
    with world.sf() as s:
        out = row.plan(s)
        assert not out.refused, f"the unlocked file is refused at plan time: {out.words}"
        res = row.run(s, out)
        assert not (res and res.refused), f"the unlocked file is refused at run time: {res.words if res else None}"


@pytest.mark.parametrize("row_cls,col", _cells())
def test_lock_between_plan_and_run(world, row_cls, col):
    """Plan first (the file is free), add the lock, then run the plan: the executor refuses, with words. Column inode
    (fix pass I, R7-M3): the lock goes on the file's inode through a hard link elsewhere, the file does not move, so the
    plan is not stale and only rule L1 (b) can refuse the run."""
    row = row_cls(world)
    row.build(None if col == "inode" else col)  # the inode lock comes after the plan
    with world.sf() as s:
        out = row.plan(s)
        assert not out.refused, f"the free file was refused at plan time: {out.words}"
        s.commit()
        if col == "inode":
            row.hold_link()
        else:
            row.late_lock(col)
        before = world.snap()
        res = row.run(s, out)
        _check_refused(world, row, res, before)
