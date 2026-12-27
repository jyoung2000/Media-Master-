"""Suspicious files in a media library: find them, list them, remove them.

Heuristics only, no signature database and no new dependency (user decision 2026-11-30). What is
looked for is the shape of a file that does not belong in a media library, or one dressed up as
something it is not:

- a program or script (``.exe``, ``.scr``, ``.bat``, ``.js``, ``.vbs``, ``.lnk`` and friends);
- a double extension, so a program reads like a film (``Movie.mp4.exe``);
- content that is not what the name says: a program (``MZ``, ``ELF``, a shebang) wearing a video
  name, or a media extension whose first bytes are not that format's;
- a name that hides its real type with a right-to-left or zero-width character;
- a document that can run macros, an archive holding a program, a plain archive, a hidden file.

The scan walks the library folders and the New files folder, **including the files the rest of the
app ignores** (user decision): that is exactly where a disguised program sits. It changes nothing
on disk. Removing is the user's choice afterwards: `quarantine` (restorable, the default button)
or the legacy `force_delete` alias, which also uses quarantine.
"""

from __future__ import annotations

import os
import unicodedata
import uuid
import zipfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import delete as sql_delete
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from mediamaster import history
from mediamaster.models import LibraryRoot, MediaFile, SuspiciousFile, WatchRule, iso_utc, utcnow
from mediamaster.pipeline.media_types import (
    AUDIO_EXTENSIONS,
    DISC_IMAGE_EXTENSIONS,
    PHOTO_EXTENSIONS,
    SIDECAR_EXTENSIONS,
    VIDEO_EXTENSIONS,
)

TRASH_DIR = ".mediamaster-trash"
HEAD_BYTES = 8192
MAX_FILES = 400_000  # a bounded walk: a library that big is reported as partly scanned

# Windows and cross-platform programs, installers and scripts. A media library never needs one.
PROGRAM_EXTS = frozenset({
    ".exe", ".scr", ".com", ".pif", ".msi", ".msp", ".dll", ".sys", ".drv", ".cpl", ".ocx",
    ".bat", ".cmd", ".ps1", ".psm1", ".vbs", ".vbe", ".js", ".jse", ".wsf", ".wsh", ".hta",
    ".jar", ".apk", ".app", ".deb", ".rpm", ".sh", ".bash", ".py", ".pl", ".rb", ".php",
    ".psd1", ".ps1xml", ".mjs", ".cjs", ".wsf", ".chm", ".desktop", ".command", ".so", ".dylib",
    ".lnk", ".scf", ".url", ".reg", ".inf", ".gadget", ".vb", ".ws", ".msc", ".job",
})  # fmt: skip
MACRO_DOC_EXTS = frozenset({".docm", ".dotm", ".xlsm", ".xltm", ".xlsb", ".pptm", ".potm", ".ppam"})
ARCHIVE_EXTS = frozenset({".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz", ".cab", ".ace",
                          ".tgz", ".lzh", ".arj"})
# Files that belong in a media library and are judged on their content, not their name.
MEDIA_EXTS = VIDEO_EXTENSIONS | AUDIO_EXTENSIONS | PHOTO_EXTENSIONS | DISC_IMAGE_EXTENSIONS
KNOWN_GOOD_EXTS = MEDIA_EXTS | SIDECAR_EXTENSIONS | frozenset({
    ".cue", ".ac3", ".eac3", ".dts", ".dtshd", ".thd", ".mka", ".ttml", ".scc", ".mpls", ".clpi", ".bdmv", ".ifo", ".bup",
    ".m3u", ".m3u8", ".lrc", ".json", ".trickplay", ".bif",
})  # fmt: skip

# Characters that reorder or hide text in a file name ("Movie\u202Evsm.exe" reads "Movie exe.msv").
HIDING_CHARS = frozenset("\u202a\u202b\u202c\u202d\u202e\u200b\u200c\u200d\u200e\u200f"
                         "\u061c\u2066\u2067\u2068\u2069\ufeff")

# First bytes every one of these formats starts with. Only formats with a reliable signature are
# checked; anything else is left alone rather than guessed at.
_MAGIC: dict[str, tuple[tuple[int, bytes], ...]] = {
    ".mkv": ((0, b"\x1a\x45\xdf\xa3"),),
    ".webm": ((0, b"\x1a\x45\xdf\xa3"),),
    ".mp4": ((4, b"ftyp"),),
    ".m4v": ((4, b"ftyp"),),
    ".m4a": ((4, b"ftyp"),),
    ".m4b": ((4, b"ftyp"),),
    ".mov": ((4, b"ftyp"), (4, b"moov"), (4, b"mdat"), (4, b"free"), (4, b"wide")),
    ".avi": ((0, b"RIFF"),),
    ".wav": ((0, b"RIFF"),),
    ".flac": ((0, b"fLaC"), (0, b"ID3")),
    ".ogg": ((0, b"OggS"),),
    ".oga": ((0, b"OggS"),),
    ".opus": ((0, b"OggS"),),
    ".mp3": ((0, b"ID3"),),  # a frame start (0xFF 0xEx) is handled in code
    ".jpg": ((0, b"\xff\xd8\xff"),),
    ".jpeg": ((0, b"\xff\xd8\xff"),),
    ".png": ((0, b"\x89PNG\r\n\x1a\n"),),
    ".gif": ((0, b"GIF87a"), (0, b"GIF89a")),
    ".bmp": ((0, b"BM"),),
    ".webp": ((0, b"RIFF"),),
    ".iso": ((32769, b"CD001"),),  # not read (past the head): skipped below
}
_PROGRAM_MAGIC: tuple[bytes, ...] = (b"MZ", b"\x7fELF", b"#!", b"\xca\xfe\xba\xbe", b"\xfe\xed\xfa",
                                     b"dex\n", b"PK\x03\x04")

SEVERITY_ORDER = {"high": 0, "medium": 1, "low": 2}


@dataclass
class Finding:
    rule: str
    severity: str
    why: str


def _ext(name: str) -> str:
    return os.path.splitext(name)[1].lower()


def _inner_ext(name: str) -> str:
    """The extension inside the name: for "Movie.mp4.exe" that is ".mp4"."""
    return _ext(os.path.splitext(name)[0])


def _zip_programs(path: str) -> list[str]:
    try:
        with zipfile.ZipFile(path) as z:
            return [n for n in z.namelist()[:2000] if _ext(n) in PROGRAM_EXTS][:5]
    except (OSError, zipfile.BadZipFile, ValueError):
        return []


def _looks_like_program(head: bytes) -> bool:
    return any(head.startswith(m) for m in _PROGRAM_MAGIC[:-1])


def _magic_ok(ext: str, head: bytes) -> bool | None:
    """True when the head matches the format, False when it does not, None when not checked."""
    if ext == ".iso" or ext not in _MAGIC or not head:
        return None
    if ext == ".mp3" and len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0:
        return True
    for at, sig in _MAGIC[ext]:
        if at + len(sig) <= len(head) and head[at:at + len(sig)] == sig:
            return True
    return False


def judge(name: str, ext: str, head: bytes, path: str) -> Finding | None:
    """The first rule that matches, or None for a file that looks like what it claims to be."""
    if any(c in HIDING_CHARS for c in name):
        shown = "".join(c for c in name if c not in HIDING_CHARS)
        return Finding("hidden_name", "high",
                       f"The name uses a hidden character to disguise its real type; it is really "
                       f"\u201c{shown}\u201d.")
    if ext in PROGRAM_EXTS:
        inner = _inner_ext(name)
        if inner in MEDIA_EXTS:
            return Finding("double_extension", "high",
                           f"This is a program ({ext}) named like a {inner} file, so a click would "
                           "run it instead of playing it.")
        return Finding("program", "high",
                       f"A program or script ({ext}) in your media library; nothing here needs one.")
    if _looks_like_program(head):
        return Finding("program_content", "high",
                       "The header resembles a program or script, regardless of its filename.")
    if ext in MACRO_DOC_EXTS:
        return Finding("macro_document", "medium",
                       f"A document ({ext}) that can run macros when it is opened.")
    if ext in ARCHIVE_EXTS:
        inside = _zip_programs(path) if ext == ".zip" else []
        if inside:
            return Finding("archive_program", "high",
                           "An archive holding a program: " + ", ".join(inside) + ".")
        return Finding("archive", "low",
                       f"An archive ({ext}), not a media file; what is inside is not checked.")
    if _magic_ok(ext, head) is False:
        return Finding("wrong_content", "medium",
                       f"The content does not match the {ext} name, so it may not be the kind of "
                       "file it looks like.")
    if name.startswith(".") and ext not in KNOWN_GOOD_EXTS:
        return Finding("hidden_file", "low", "A hidden file in your media library.")
    # The executable bit is deliberately not a rule: a library on NTFS, exFAT or a network share
    # shows every file as executable, so it would flag the whole library (seen on Docker for
    # Windows). The content rules above catch a program dressed as a film without that noise.
    if ext in {'.part', '.mm-partial', '.!qb', '.crdownload', '.torrent', '.nzb', '.par2', '.srr', '.sfv', '.md5', '.html', '.htm', '.log', '.ini', '.db', '.tmp'}:
        return Finding('unwanted', 'low', f'Download, recovery or non-media file ({ext}). Review before removal.')
    if not ext:
        return Finding('unknown', 'low', 'No file extension; type unknown.')
    if ext not in KNOWN_GOOD_EXTS:
        return Finding('unknown', 'low', f'Unrecognized media library file type: {ext[:64]}.')
    return None


def folders(db: Session) -> list[Path]:
    """Every folder the scan walks: the library folders and the New files folder."""
    out = [Path(r.path) for r in db.scalars(select(LibraryRoot))]
    out += [Path(p) for p in db.scalars(
        select(WatchRule.path).where(WatchRule.library_id.is_(None)))]
    seen: set[str] = set()
    uniq = []
    for p in out:
        try:
            rp = p.resolve()
        except OSError:
            continue
        if str(rp) not in seen:
            seen.add(str(rp))
            uniq.append(rp)
    return uniq


def walk(roots: list[Path], tick=None, errors=None):
    """Every regular file under the roots with its stat and first bytes. Skips the quarantine
    folder, never follows a symlinked folder, and stops at MAX_FILES."""
    seen = set()
    if errors is None:
        errors = set()
    for root in roots:
        stack = [root]
        while stack:
            d = stack.pop()
            from mediamaster.dataset_safety import protected

            if protected(d):
                continue
            try:
                entries = list(os.scandir(d))
            except OSError:
                errors.add(str(d))
                continue
            for e in entries:
                if tick is not None:
                    tick()
                try:
                    if e.is_dir(follow_symlinks=False):
                        if e.name != TRASH_DIR:
                            stack.append(Path(e.path))
                        continue
                    if e.is_symlink() or not e.is_file(follow_symlinks=False):
                        continue  # a link is not the file; its target is walked where it lives
                    if e.path in seen:
                        continue
                    st = e.stat(follow_symlinks=False)
                except OSError:
                    errors.add(e.path)
                    continue
                head = b""
                if st.st_size:
                    try:
                        with open(e.path, "rb", opener=lambda p, f: os.open(p, f | getattr(os, "O_NOFOLLOW", 0))) as fh:
                            head = fh.read(HEAD_BYTES)
                    except OSError:
                        errors.add(e.path)  # still check the name
                seen.add(e.path)
                yield e.path, st, head
                if len(seen) >= MAX_FILES:
                    return


def scan(db: Session, ctx=None) -> dict:
    """Walk the folders, write one row per flagged file, and drop the rows of files that are gone
    or no longer flagged. Changes nothing on disk."""
    tick = (lambda: ctx.checkpoint()) if ctx is not None else None
    if ctx is not None:
        ctx.phase("checking")
    roots = folders(db)
    errors = set()
    checked = 0
    findings = {}
    for path, st, head in walk(roots, tick, errors):
        checked += 1
        name = unicodedata.normalize("NFC", os.path.basename(path))
        f = judge(name, _ext(name.rstrip(" .")), head, path)
        if f is not None:
            findings[path] = (st, f)
    partial = bool(errors) or checked >= MAX_FILES
    now = utcnow()
    first_seen = dict(db.execute(select(MediaFile.path, MediaFile.first_seen_at)).all())
    rows = {r.path: r for r in db.scalars(select(SuspiciousFile))}
    found: dict[str, Finding] = {}
    for path, (st, f) in findings.items():
        found[path] = f
        row = rows.get(path)
        if row is None:
            row = SuspiciousFile(path=path, found_at=now, status="open")
            db.add(row)
        elif row.status != "open":
            row.status = "open"  # it is still there, so it is still a finding
        row.size, row.mtime, row.ctime = st.st_size, st.st_mtime, st.st_ctime
        row.rule, row.severity, row.why = f.rule, f.severity, f.why
        row.first_seen_at = first_seen.get(path)
        row.checked_at = now
    gone = [] if partial else [p for p in rows if p not in found]
    if gone:
        db.execute(sql_delete(SuspiciousFile).where(SuspiciousFile.path.in_(gone)))
    db.commit()
    counts: dict[str, int] = {"high": 0, "medium": 0, "low": 0}
    for f in found.values():
        counts[f.severity] += 1
    out = {"checked": checked, "found": len(found), "cleared": len(gone),
           "partial": partial, "unreadable": len(errors), **counts}
    return out


def list_items(db: Session, limit: int = 50, offset: int = 0, severity: str | None = None,
               folder: str | None = None, library: str | None = None) -> dict:
    """The Security tab's page: worst first, then the newest found. `folder`: only what is under it
    (scoped to the open folder)."""
    from mediamaster.organize.views import raw_scope

    scope = raw_scope(db, SuspiciousFile.path, folder, library)
    conds = [SuspiciousFile.status == "open", *scope]
    if severity:
        conds.append(SuspiciousFile.severity == severity)
    total = db.scalar(select(func.count()).select_from(SuspiciousFile).where(*conds)) or 0
    rows = list(db.scalars(select(SuspiciousFile).where(*conds)))
    rows.sort(key=lambda r: (SEVERITY_ORDER.get(r.severity, 9), -(r.found_at.timestamp()
                                                                  if r.found_at else 0), r.path))
    page = rows[offset:offset + limit]
    return {"items": [row_out(r) for r in page], "total": total, "limit": limit, "offset": offset,
            "counts": _counts(db, *scope)}


def _counts(db: Session, *scope) -> dict:
    out = {"high": 0, "medium": 0, "low": 0, "total": 0}
    for r in db.scalars(select(SuspiciousFile).where(SuspiciousFile.status == "open", *scope)):
        out[r.severity] = out.get(r.severity, 0) + 1
        out["total"] += 1
    return out


def row_out(r: SuspiciousFile) -> dict:
    p = Path(r.path)
    return {
        "id": r.id,
        "path": r.path,
        "name": p.name,
        "folder": str(p.parent),
        "size": r.size,
        "rule": r.rule,
        "severity": r.severity,
        "why": r.why,
        # Both dates the user asked for: when mediaMaster first saw the file, and the file's own.
        "first_seen_at": iso_utc(r.first_seen_at),
        "file_created_at": iso_utc(datetime.fromtimestamp(r.ctime, tz=UTC)),
        "file_changed_at": iso_utc(datetime.fromtimestamp(r.mtime, tz=UTC)),
        "found_at": iso_utc(r.found_at),
    }


OUTSIDE = "This file is outside your folders, so it was left alone."
NOT_FLAGGED = "This file is not in the suspicious list; scan again."
GONE = "The file is no longer there; scan again."
CONFIRM_FIRST = "Confirm first: preview these files, then delete them."
DELETIONS_OFF = ("Deletions are switched off for the folder {folder}; switch on \u201cdeletions "
                 "allowed\u201d in Settings.")


def _chosen(db: Session, ids: list[int]) -> list[SuspiciousFile]:
    rows = list(db.scalars(select(SuspiciousFile).where(SuspiciousFile.id.in_(sorted(set(ids))),
                                                        SuspiciousFile.status == "open")))
    rows.sort(key=lambda r: r.path)
    return rows


def _refusal(db: Session, r: SuspiciousFile) -> str | None:
    """Why this file cannot be removed now, in plain words, or None."""
    from mediamaster.filemgr.delete import root_of
    from mediamaster.filemgr.locks import is_locked
    from mediamaster.organize import libraries

    p = Path(r.path)
    root = root_of(db, r.path)
    if root is None or not libraries.is_allowed(p, libraries.allowed_roots(db)):
        return OUTSIDE
    if getattr(root, "category", None) == "other":
        return "Other: protect the original download; manage it in the torrent client."
    if getattr(root, "deletions_allowed", True) is False:
        return DELETIONS_OFF.format(folder=root.path)
    if is_locked(r.path, db) is not None:
        return "Locked: unlock it first."
    if not p.is_file() or p.is_symlink():
        return GONE
    try:
        st = os.lstat(p)
    except OSError:
        return GONE
    if st.st_size != r.size or abs(st.st_mtime - r.mtime) >= 1e-3:
        return "This file changed since the scan, so it was left in place; scan again."
    return None


def _quarantine_steps(db: Session, rows: list[SuspiciousFile], today: str, trash: bool) -> list[history.Step]:
    from mediamaster.duplicates import executor
    from mediamaster.filemgr.delete import root_of

    out = []
    for r in rows:
        why = _refusal(db, r)
        dst = "" if why or not trash else str(executor._trash_target(Path(r.path), root_of(db, r.path), today))
        out.append(history.Step("quarantine" if trash else "delete", r.path, dst, r.size, "refused" if why else "ok", why))
    return out


def quarantine(db: Session, ids: list[int], *, preview: bool = False, token: str | None = None) -> dict:
    """Plan and journal the removal of flagged files under the current policy."""
    from mediamaster.settings_store import quarantine_enabled

    trash = quarantine_enabled(db)
    if not trash and not preview and not token:
        raise history.StaleToken(CONFIRM_FIRST)
    from mediamaster.duplicates import executor
    from mediamaster.filemgr.delete import root_of

    rows = _chosen(db, ids)
    if not rows:
        raise ValueError("Choose files from the suspicious list.")
    today = datetime.now(UTC).strftime("%Y-%m-%d")
    steps = _quarantine_steps(db, rows, today, trash)
    if preview:
        ok = sum(1 for s in steps if s.will == "ok")
        if not trash:
            return history.preview_payload(steps, title="Delete suspicious files permanently?")
        return history.preview_payload(
            steps, title=f"Move {ok} suspicious file{'s' if ok != 1 else ''} to quarantine")
    history.check_token(db, steps, token)
    ch = history.Change(db, uuid.uuid4().hex, "remove", "user")
    moved = 0
    refused: list[dict] = []
    for r in rows:
        why = _refusal(db, r)
        if why is not None:
            refused.append({"path": r.path, "reason": why})
            continue
        root = root_of(db, r.path)
        target = executor._trash_target(Path(r.path), root, today) if trash else None
        media = db.scalar(select(MediaFile).where(MediaFile.path == r.path))
        j = ch.journal(media.id if media else None, "quarantine" if trash else "delete",
                       r.path, str(target or ""), r.size,
                       r.mtime)
        try:
            if not trash:
                executor.check_permanent(db, Path(r.path), root, r.size, r.mtime)
            executor._dispose(Path(r.path), root, trash, today, target=target)
        except (OSError, executor.Refused, executor.RemovalRefused) as exc:
            j.status, j.error = "failed", str(exc)
            db.commit()
            refused.append({"path": r.path, "reason": f"It could not be removed ({exc})."})
            continue
        j.status = "done"
        if media is not None:
            media.gone_at = utcnow()
            media.state_reason = "Moved to quarantine." if trash else "Deleted permanently."
        db.delete(r)
        moved += 1
        db.commit()
    label = f"{moved} suspicious file{'s' if moved != 1 else ''}"
    row = ch.finish(f"Moved {label} to quarantine" if trash else f"Deleted {label} permanently")
    return {"moved": moved if trash else 0, "deleted": 0 if trash else moved, "refused": refused, "change_id": row.id if row else None,
            "counts": _counts(db)}


def force_delete(db: Session, ids: list[int], *, preview: bool, token: str | None) -> dict:
    """Compatibility alias with the same deletion policy and confirmation requirements."""
    if not preview and not token:
        raise history.StaleToken(CONFIRM_FIRST)
    result = quarantine(db, ids, preview=preview, token=token)
    return result if preview else {**result, "bytes": 0}


def start_scan_job(who: str = "you") -> dict:
    """The security check as a reader job, like the duplicate scan: it only reads files."""
    from mediamaster.activity.runner import runner
    from mediamaster.db import new_session
    from mediamaster.events import bus

    def body(ctx):
        with new_session() as db:
            out = scan(db, ctx=ctx)
        bus.publish("suspicious", {"status": "scanned", **out})
        return out

    return runner.start("suspicious_scan", "Checking your library for suspicious files", who,
                        items=None, run=body, reader_key="all", busy="refuse")
