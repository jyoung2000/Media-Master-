"""Opt-in NFO files for Kodi, Jellyfin and Plex (Phase 7).

On by default (setting `nfo_write`; a saved choice wins). Layout from the Kodi wiki (NFO_files/Movies, /TV_shows,
/Episodes, read 2026-11-28): a movie gets `<video name>.nfo` beside the video (root
`<movie>`), an episode gets `<video name>.nfo` beside it (root `<episodedetails>`), and a
show gets `tvshow.nfo` in its series folder (root `<tvshow>`). IDs are `<uniqueid type="…">`
with exactly one `default="true"`. A multi-episode file gets one `<episodedetails>` block, for
its first episode: Kodi 22 no longer reads stacked blocks (see session-notes, Open questions).

Safety (SPEC §13): an explicit write job can run independently of the automatic writer.
An existing file is never replaced, ours or not (the file is written to a hidden
partial name and hard-linked into place, which cannot overwrite); every write is journaled
first, in the same batch as the sort that it describes, so Undo of that file removes it (only
while it is unchanged and still carries our marker, through the executor); only paths inside
your folders are written.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from xml.sax.saxutils import escape as _escape

from sqlalchemy import select
from sqlalchemy.orm import Session

from mediamaster.models import EpisodeRow, Identity, JournalOp, Match, MediaFile, PlanRow, utcnow
from mediamaster.filemgr.locks import is_locked
from mediamaster.organize import libraries
from mediamaster.settings_store import get_setting

SETTING = "nfo_write"
MARKER = "<!-- Written by mediaMaster. Undo of the sorted file removes it while it is unchanged. -->"
DECLARATION = '<?xml version="1.0" encoding="UTF-8" standalone="yes" ?>'
EXISTS = "An NFO file is already there; it was left alone."

# Characters XML 1.0 forbids (C0 controls other than tab / LF / CR, lone surrogates, U+FFFE,
# U+FFFF): dropped, so every NFO parses and a lone surrogate cannot break the UTF-8 write.
_NOT_XML = re.compile("[^\t\n\r\u0020-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")
_SPACES = re.compile(r"[\t\r\n]+")


def escape(value: str) -> str:
    """Text safe inside an element or a double-quoted attribute of an XML 1.0 file. Every
    value is one line: tab / CR / LF runs become one space."""
    text = _SPACES.sub(" ", _NOT_XML.sub("", str(value))).strip()
    return _escape(text, {'"': "&quot;"})


# external_ids key -> uniqueid type
_ID_TYPES = {"tmdb": "tmdb", "tmdb_tv": "tmdb", "tmdb_movie": "tmdb", "imdb": "imdb",
             "tvdb": "tvdb", "tvmaze": "tvmaze", "anidb": "anidb", "anilist": "anilist",
             "mal": "mal", "kitsu": "kitsu"}
_DEFAULT_ORDER = ("tmdb", "tvdb", "imdb", "tvmaze", "anidb", "anilist", "mal", "kitsu")


def unique_ids(ident: Identity) -> list[tuple[str, str, bool]]:
    """(type, value, default) with exactly one default (the identity's own source first)."""
    ids: dict[str, str] = {}
    for k, v in (json.loads(ident.external_ids or "{}") or {}).items():
        t = _ID_TYPES.get(k)
        if t and v and t not in ids:
            ids[t] = str(v)
    # the identity's own ID, from ext_id ("movie/603", "tv/1399", "imdb/tt…", "tvdb/81189",
    # "tmdb/tv/1429", "anidb/69", or a bare number)
    m = re.match(r"^(?:(tmdb|tvdb|anidb|anilist|mal|kitsu|imdb)/)?(?:movie/|tv/)?(\w+)$",
                 ident.ext_id or "")
    own = None
    if m:
        own = m.group(1) or {"tmdb": "tmdb", "tvmaze": "tvmaze", "tvdb": "tvdb", "omdb": "imdb",
                             "kitsu": "kitsu", "anilist": "anilist", "jikan": "mal",
                             "anidb": "anidb"}.get(ident.source)
        if own and own not in ids:
            ids[own] = m.group(2)
    if not ids:
        return []
    default = own if own in ids else next((t for t in _DEFAULT_ORDER if t in ids), next(iter(ids)))
    order = [default] + [t for t in _DEFAULT_ORDER if t in ids and t != default] + \
        [t for t in ids if t not in _DEFAULT_ORDER and t != default]
    return [(t, ids[t], t == default) for t in order]


def _ids_xml(ident: Identity, indent: str = "    ") -> list[str]:
    out = []
    for t, v, d in unique_ids(ident):
        if not escape(v):
            continue
        attr = f' type="{escape(t)}"' + (' default="true"' if d else "")
        out.append(f"{indent}<uniqueid{attr}>{escape(v)}</uniqueid>")
    return out


def _tag(name: str, value, indent: str = "    ") -> list[str]:
    text = escape(value) if value is not None else ""
    if not text:
        return []
    return [f"{indent}<{name}>{text}</{name}>"]


def movie_xml(ident: Identity) -> str:
    lines = [DECLARATION, MARKER, "<movie>"]
    lines += _tag("title", ident.title)
    if ident.original_title and ident.original_title != ident.title:
        lines += _tag("originaltitle", ident.original_title)
    # Only the year is known. Kodi prefers <premiered> (a full date), which is not invented here.
    lines += _tag("year", ident.year)
    lines += _tag("runtime", ident.runtime_minutes)
    lines += _tag("mpaa", ident.certification)
    if ident.collection and escape(ident.collection):
        lines += ["    <set>", f"        <name>{escape(ident.collection)}</name>", "    </set>"]
    lines += _ids_xml(ident)
    lines.append("</movie>")
    return "\n".join(lines) + "\n"


def tvshow_xml(ident: Identity) -> str:
    lines = [DECLARATION, MARKER, "<tvshow>"]
    lines += _tag("title", ident.title)
    if ident.original_title and ident.original_title != ident.title:
        lines += _tag("originaltitle", ident.original_title)
    lines += _tag("year", ident.year)
    lines += _tag("mpaa", ident.certification)
    lines += _ids_xml(ident)
    lines.append("</tvshow>")
    return "\n".join(lines) + "\n"


def episode_xml(ident: Identity, season: int | None, episode: int | None,
                ep: EpisodeRow | None, fallback_title: str | None) -> str:
    lines = [DECLARATION, MARKER, "<episodedetails>"]
    lines += _tag("title", (ep.title if ep else None) or fallback_title or
                  (f"Episode {episode}" if episode is not None else ident.title))
    lines += _tag("showtitle", ident.title)
    lines += _tag("season", season)
    lines += _tag("episode", episode)
    lines += _tag("aired", ep.air_date if ep else None)
    lines += _tag("runtime", ep.runtime_minutes if ep else None)
    lines.append("</episodedetails>")
    return "\n".join(lines) + "\n"


# --- what to write ----------------------------------------------------------------------


def targets(db: Session, m: MediaFile) -> list[tuple[Path, str]]:
    """(path, content) for a sorted file: its own NFO, and tvshow.nfo for a series."""
    match = db.get(Match, m.id)
    if match is None:
        return []
    ident = db.get(Identity, match.identity_id)
    if ident is None:
        return []
    plan = db.scalar(select(PlanRow).where(PlanRow.media_file_id == m.id))
    # The sorted copy: for a move that is the file itself; for a hard link / copy it is the
    # library copy at the plan's destination (the original stays in New files).
    video = Path(plan.dst if plan is not None and plan.status == "applied" else m.path)
    own = video.with_suffix(".nfo")
    if ident.kind == "movie":
        return [(own, movie_xml(ident))]
    eps = json.loads(match.episodes or "[]")
    first = eps[0] if eps else None
    ep_row = None
    if first is not None:
        ep_row = db.scalar(select(EpisodeRow).where(
            EpisodeRow.identity_id == ident.id, EpisodeRow.season == match.season,
            EpisodeRow.episode == first))
    out = [(own, episode_xml(ident, match.season, first, ep_row, match.episode_title))]
    show = series_folder(db, video)
    if show is not None:
        out.append((show / "tvshow.nfo", tvshow_xml(ident)))
    return out


def series_folder(db: Session, video: Path) -> Path | None:
    """The show's root folder: the first folder under the library root holding the file."""
    root = libraries.containing_root(db, str(video))
    if root is None:
        return None
    rel = video.relative_to(root.path)
    if len(rel.parts) < 2:
        return None
    return Path(root.path) / rel.parts[0]


def _latest_batch(db: Session, fid: int) -> str | None:
    return db.scalar(select(JournalOp.batch).where(
        JournalOp.media_file_id == fid, JournalOp.status == "done",
        JournalOp.op.in_(("move", "copy", "hardlink", "symlink")),
        JournalOp.undoes.is_(None), ~JournalOp.batch.like("dup-%")).order_by(JournalOp.id.desc()))


LOCKED_WORDS = "Locked: unlock it first."


def _locked(db: Session, path: Path, fid: int | None) -> bool:
    """Rule L1: an NFO is written beside a video. It is not written where a lock covers the NFO's path, the video's
    path now, or (a hard link or copy sort) the sorted copy the NFO belongs to."""
    if is_locked(str(path), db) is not None:
        return True
    video = db.get(MediaFile, fid) if fid is not None else None
    if video is None:
        return False
    if is_locked(video.path, db) is not None:
        return True
    plan = db.scalar(select(PlanRow).where(PlanRow.media_file_id == video.id))
    return plan is not None and plan.status == "applied" and plan.dst != video.path and \
        is_locked(plan.dst, db) is not None


def write_one(db: Session, path: Path, content: str, fid: int, batch: str,
              allowed: list[Path]) -> str:
    """Write one NFO. Returns "written" or the plain-words reason it was not."""
    if os.path.lexists(path):
        return EXISTS
    if not libraries.is_allowed(path, allowed) or not path.parent.is_dir():
        return "The folder is outside your folders or gone; nothing was written."
    if _locked(db, path, fid):
        return LOCKED_WORDS
    j = JournalOp(batch=batch, media_file_id=fid, op="nfo", src="", dst=str(path),
                  status="pending", created_at=utcnow())
    db.add(j)
    db.commit()  # journaled before it runs (SPEC §13.5)
    tmp = path.with_name(f".{path.name}.mm-partial")
    from mediamaster.duplicates.executor import discard_partial

    try:
        with open(tmp, "x", encoding="utf-8", errors="replace") as fh:
            fh.write(content)
        os.link(tmp, path)  # cannot replace a file that appeared meanwhile (SPEC §13.1)
    except OSError as exc:
        j.status = "failed"
        j.error = EXISTS if isinstance(exc, FileExistsError) else (str(exc) or "write failed")
        db.commit()
        return j.error
    finally:
        if tmp.exists():
            discard_partial(tmp)
    st = os.stat(path)
    j.size, j.mtime, j.status = st.st_size, st.st_mtime, "done"
    db.commit()
    return "written"


def planned_paths(db: Session, file_ids: list[int]) -> list[tuple[int, str]]:
    """The NFO files the run would write: (media file id, path), each path once. Used for a job's
    items (plan §3.8, nfo) and by write_for_files."""
    out: list[tuple[int, str]] = []
    seen: set[str] = set()
    for fid in file_ids:
        m = db.get(MediaFile, fid)
        if m is None or m.state != "applied" or m.gone_at is not None:
            continue
        for path, _content in targets(db, m):
            if str(path) not in seen and not os.path.lexists(path) and not _locked(db, path, fid):
                seen.add(str(path))
                out.append((fid, str(path)))
    return out


def write_for_files(db: Session, file_ids: list[int], *, batch: str | None = None, ctx=None,
                    requested: bool = False) -> dict:
    """Write NFO files for sorted files (after a sort, or the Settings "write now" run).

    Automatic writes respect dry_run. A requested write job has its own authorization. `ctx` is the
    job context of the run (plan §3.8): a checkpoint before each file, and each path is marked."""
    out = {"written": 0, "would_write": 0, "left_alone": 0, "paths": [], "notes": []}
    if not get_setting(db, SETTING):
        return out
    dry = not requested and bool(get_setting(db, "dry_run"))
    allowed = libraries.allowed_roots(db)
    seen: set[str] = set()
    for fid in file_ids:
        if ctx is not None:
            ctx.checkpoint()  # Pause and Stop act between files
        m = db.get(MediaFile, fid)
        if m is None or m.state != "applied" or m.gone_at is not None:
            continue
        b = batch or _latest_batch(db, fid)
        if b is None:
            continue
        for path, content in targets(db, m):
            if str(path) in seen:
                continue
            seen.add(str(path))
            if dry:
                if not os.path.lexists(path) and _locked(db, path, fid):
                    out["left_alone"] += 1  # the preview says what the run would say
                    if len(out["notes"]) < 20:
                        out["notes"].append(f"{path}: {LOCKED_WORDS}")
                elif not os.path.lexists(path):
                    out["would_write"] += 1
                    if len(out["paths"]) < 50:
                        out["paths"].append(str(path))
                continue
            res = write_one(db, path, content, fid, b, allowed)
            _mark_nfo(ctx, path, res)
            if res == "written":
                out["written"] += 1
                if len(out["paths"]) < 50:
                    out["paths"].append(str(path))
            else:
                out["left_alone"] += 1
                if len(out["notes"]) < 20:
                    out["notes"].append(f"{path}: {res}")
    return out


def _mark_nfo(ctx, path: Path, res: str) -> None:
    if ctx is None:
        return
    from mediamaster.activity.runner import runner

    if res == "written":
        runner.mark_item(ctx.job_id, str(path), "done")
    else:
        runner.mark_item(ctx.job_id, str(path), "skipped", res)


def start_nfo_job(db: Session, file_ids: list[int], who: str = "you") -> dict:
    """POST /nfo/run as an nfo job (plan §3.8): writer; the items are the NFO files to write."""
    from mediamaster.activity.keys import keys_for
    from mediamaster.activity.runner import runner
    from mediamaster.db import new_session

    planned = planned_paths(db, file_ids)
    items = [(fid, path, 0) for fid, path in planned]
    keys = keys_for(db, [p for _f, p in planned])

    def body(ctx):
        with new_session() as sdb:
            return write_for_files(sdb, file_ids, ctx=ctx, requested=True)

    return runner.start("nfo", f"Writing NFO files for {len(items)} files", who, items=items,
                        lock_keys=keys, run=body)


def sorted_file_ids(db: Session) -> list[int]:
    return list(db.scalars(select(MediaFile.id).join(PlanRow, PlanRow.media_file_id == MediaFile.id)
                           .where(MediaFile.state == "applied", PlanRow.status == "applied",
                                  MediaFile.gone_at.is_(None)).order_by(MediaFile.id)))


def written_count(db: Session) -> int:
    from sqlalchemy import func

    return db.scalar(select(func.count()).select_from(JournalOp).where(
        JournalOp.op == "nfo", JournalOp.status == "done")) or 0


def hand_over(db: Session, j: JournalOp, undoing_dst: str) -> bool:
    """A tvshow.nfo still describes the show's other sorted episodes: on Undo of one episode
    it is handed to another one (its journal row moves to that file's latest sort), so the
    Undo of the last episode removes it. True when handed over."""
    p = Path(j.dst)
    if p.name != "tvshow.nfo":
        return False
    folder = str(p.parent) + os.sep
    rows = [(fid, dst) for fid, dst in db.execute(
        select(PlanRow.media_file_id, PlanRow.dst)
        .join(MediaFile, MediaFile.id == PlanRow.media_file_id)
        .where(PlanRow.status == "applied", MediaFile.state == "applied",
               PlanRow.media_file_id != j.media_file_id)).all() if dst.startswith(folder)]
    for fid, dst in rows:
        if dst != undoing_dst and os.path.exists(dst):
            b = _latest_batch(db, fid)
            if b is not None:
                j.media_file_id, j.batch = fid, b
                return True
    return False
