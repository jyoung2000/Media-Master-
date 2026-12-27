"""Discovery (SPEC §4.1): walk a watch rule's folder and yield release units.

A release unit is a video plus the sidecars sharing its stem, or a folder
holding one release. Disc folders (``VIDEO_TS``, ``BDMV``) and disc images
are yielded as skipped units with a reason. The walk is a generator over
``os.scandir`` with an explicit stack: memory is bounded by the largest
single directory, never by the tree (SPEC §3.1). Symlinked directories are
not followed. Nothing here writes to the filesystem.
"""

from __future__ import annotations

import fnmatch
import os
import re
import stat as stat_mod
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

from mediamaster.pipeline.media_types import (
    DEFAULT_IGNORE_PATTERNS,
    DISC_FOLDER_MARKERS,
    DISC_IMAGE_EXTENSIONS,
    EXTRA_REASON,
    SIDECAR_EXTENSIONS,
    VIDEO_EXTENSIONS,
)

# Subfolders that belong to the release folder they sit in.
_ATTACHED_DIRS = re.compile(
    r"^(samples?|subs?|subtitles?|extras|featurettes?|trailers?|behind[ ._-]the[ ._-]scenes|"
    r"deleted[ ._-]scenes|interviews|shorts|other|proof|screens?|covers?|artwork|scans)$",
    re.IGNORECASE,
)
# Attached folders whose videos are extras, never the main feature.
_EXTRA_DIRS = re.compile(
    r"^(samples?|extras|featurettes?|trailers?|behind[ ._-]the[ ._-]scenes|deleted[ ._-]scenes|"
    r"interviews|shorts|other)$",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class RuleSpec:
    path: Path
    recursive: bool = True
    include_extensions: frozenset[str] = VIDEO_EXTENSIONS
    ignore_patterns: tuple[str, ...] = DEFAULT_IGNORE_PATTERNS
    min_size_bytes: int = 0
    stability_seconds: int = 60


@dataclass
class FileEntry:
    path: Path
    dev: int
    inode: int
    size: int
    mtime: float
    ctime: float
    role: str = "other"  # video | sidecar | extra | other | disc

    @property
    def key(self) -> tuple[int, int, int, float]:
        """The do-work-once key (SPEC §3.1)."""
        return (self.dev, self.inode, self.size, self.mtime)


@dataclass
class ReleaseUnit:
    kind: str  # file | folder | disc | leftover
    path: Path  # the release folder, the video file, or the leftover file
    main: FileEntry | None
    members: list[FileEntry] = field(default_factory=list)
    skipped_reason: str | None = None
    stable: bool = True

    @property
    def folders(self) -> list[str]:
        """Folder names from the main file upwards (nearest first), set by the walker."""
        return self._folders

    _folders: list[str] = field(default_factory=list, repr=False)


def _ignore_matcher(patterns: tuple[str, ...]):
    """Compile ignore patterns.

    A pattern with glob characters is matched with fnmatch against the whole
    name. A plain word follows the release-name positions used for extras
    ("Movie-sample.mkv", "Movie (2010) - Trailer.mkv", a folder named
    "Sample"), so a title word like "Trailer Park Boys" never matches.
    """
    globs = [p.lower() for p in patterns if any(c in p for c in "*?[")]
    words = [re.escape(p.strip()) for p in patterns if p.strip() and not any(c in p for c in "*?[")]
    word_re = None
    if words:
        w = "|".join(words)
        word_re = re.compile(
            rf"(?:^(?:{w})(?:$|-)|[ ._-](?:{w})\d*$|-\s*(?:{w})\b)", re.IGNORECASE
        )

    def matches(name: str) -> bool:
        low = name.lower()
        stem = os.path.splitext(name)[0]
        if any(fnmatch.fnmatchcase(low, g) for g in globs):
            return True
        if word_re is not None and word_re.search(stem.strip()):
            return True
        return False

    return matches


# A time this far ahead of the clock is a wrong date (a camera, a NAS or a tool with a bad clock), not a
# write in progress: every write stamps the current time.
FUTURE_SKEW = 300


def is_stable(entry: FileEntry, now: float, window: int) -> bool:
    """A file is stable when neither its data nor its inode changed for ``window`` s.

    On Linux every write updates mtime, and renames, links and ``cp -p``
    metadata updates touch ctime, so "unchanged for N seconds" (SPEC §4.1)
    needs no extra state: the newest of mtime and ctime must be N seconds old.
    Ignore future timestamps so a clock mismatch cannot keep a scan waiting indefinitely.
    """
    times = [t for t in (entry.mtime, entry.ctime) if t <= now + FUTURE_SKEW]
    if not times:
        return True
    return now - max(times) >= window


def _entry(path: Path, st: os.stat_result) -> FileEntry:
    return FileEntry(path, st.st_dev, st.st_ino, st.st_size, st.st_mtime, st.st_ctime)


class WalkSink:
    """What a walk listed, for the folder's size figures (B-M4): every regular file of each folder the walk
    listed, hidden files included, so the figures need no second walk. `complete` is False when the walk
    did not list the whole folder (a hidden folder is skipped, or the rule is not recursive); the caller
    then walks the folder itself."""

    def __init__(self) -> None:
        self.files: list[tuple[str, int]] = []  # (path, size), regular files only, no symlinks
        self.complete = True

    def hidden(self, d: Path, e: os.DirEntry) -> None:
        try:
            if e.is_dir(follow_symlinks=False):
                self.complete = False
            elif e.is_file(follow_symlinks=False):
                self.files.append((os.path.join(str(d), e.name), e.stat(follow_symlinks=False).st_size))
        except OSError:
            pass


def _scan_dir(d: Path, sink: WalkSink | None = None) -> tuple[list[tuple[str, os.stat_result]], list[str]]:
    from mediamaster.dataset_safety import protected

    files: list[tuple[str, os.stat_result]] = []
    dirs: list[str] = []
    if protected(d):
        return files, dirs
    try:
        with os.scandir(d) as it:
            for e in it:
                if protected(d / e.name):
                    continue
                if e.name.startswith("."):
                    if sink is not None:
                        sink.hidden(d, e)
                    continue  # hidden files and in-progress rsync temp files
                try:
                    if e.is_dir(follow_symlinks=False):
                        dirs.append(e.name)
                    elif e.is_file(follow_symlinks=True):
                        st = e.stat(follow_symlinks=True)
                        files.append((e.name, st))
                        if sink is not None and not e.is_symlink():
                            sink.files.append((os.path.join(str(d), e.name), st.st_size))
                except OSError:
                    continue
    except OSError:
        return [], []
    files.sort()
    dirs.sort()
    return files, dirs


def _walk_attached(d: Path, sink: WalkSink | None = None) -> list[FileEntry]:
    out: list[FileEntry] = []
    stack = [d]
    while stack:
        cur = stack.pop()
        files, dirs = _scan_dir(cur, sink)
        out.extend(_entry(cur / n, st) for n, st in files)
        stack.extend(cur / n for n in reversed(dirs))
    return out


def _folders_for(path: Path, root: Path) -> list[str]:
    """Folder names between ``root`` (exclusive) and ``path`` (exclusive), nearest first."""
    try:
        rel = path.relative_to(root)
    except ValueError:
        return []
    return list(reversed(rel.parts[:-1]))


def _is_disc_dir(name: str, subdirs: list[str]) -> bool:
    return name.lower() in DISC_FOLDER_MARKERS or any(s.lower() in DISC_FOLDER_MARKERS for s in subdirs)


def walk_rule(spec: RuleSpec, now: float, sink: WalkSink | None = None) -> Iterator[ReleaseUnit]:
    root = spec.path
    if sink is not None and not spec.recursive:
        sink.complete = False  # only the top folder is listed
    ignored = _ignore_matcher(spec.ignore_patterns)
    include = {e.lower() for e in spec.include_extensions}
    stack: list[tuple[Path, bool]] = [(root, False)]

    def finish(u: ReleaseUnit) -> ReleaseUnit:
        anchor = u.main.path if u.main else u.path
        u._folders = _folders_for(anchor, root)
        if u.skipped_reason is None:
            u.stable = all(is_stable(m, now, spec.stability_seconds) for m in u.members)
        return u

    while stack:
        d, in_extras = stack.pop()
        in_extras = in_extras or (d != root and (bool(_EXTRA_DIRS.match(d.name)) or ignored(d.name)))
        files, subdirs = _scan_dir(d, sink)
        if d != root and _is_disc_dir(d.name, subdirs):
            members = _walk_attached(d, sink)
            yield finish(
                ReleaseUnit("disc", d, None, [_role(m, "disc") for m in members], "disc folder")
            )
            continue

        videos: list[FileEntry] = []
        extras: list[FileEntry] = []
        sidecars: list[FileEntry] = []
        others: list[FileEntry] = []
        for name, st in files:
            if not stat_mod.S_ISREG(st.st_mode):
                continue
            e = _entry(d / name, st)
            ext = os.path.splitext(name)[1].lower()
            if ext in DISC_IMAGE_EXTENSIONS:
                e.role = "disc"
                yield finish(ReleaseUnit("disc", e.path, None, [e], "disc image"))
            elif ext in include:
                if in_extras or ignored(name) or st.st_size < spec.min_size_bytes:
                    e.role = "extra"
                    extras.append(e)
                else:
                    e.role = "video"
                    videos.append(e)
            elif ext in SIDECAR_EXTENSIONS:
                e.role = "sidecar"
                sidecars.append(e)
            else:
                others.append(e)

        attached_dirs = [s for s in subdirs if _ATTACHED_DIRS.match(s) or ignored(s)]
        free_dirs = [s for s in subdirs if s not in attached_dirs]

        if d != root and len(videos) == 1:
            # A folder holding one release: everything here plus attached subfolders.
            members = [*videos, *sidecars, *extras, *others]
            for s in attached_dirs:
                for m in _walk_attached(d / s, sink):
                    members.append(_classify_member(m, include, ignored))
            yield finish(ReleaseUnit("folder", d, videos[0], members))
        else:
            claimed: set[Path] = set()
            for v in videos:
                stem = os.path.splitext(v.path.name)[0].lower()
                group = [v]
                for c in [*sidecars, *extras, *others]:
                    cname = c.path.name.lower()
                    if c.path not in claimed and (
                        cname.startswith(stem + ".") or cname.startswith(stem + "-")
                    ):
                        group.append(c)
                        claimed.add(c.path)
                yield finish(ReleaseUnit("file", v.path, v, group))
            for c in [*sidecars, *extras, *others]:
                if c.path not in claimed:
                    reason = EXTRA_REASON if c.role == "extra" else "no video"
                    yield finish(ReleaseUnit("leftover", c.path, None, [c], reason))
            # Attached folders with no single release to belong to are walked
            # as ordinary folders so nothing is silently dropped.
            free_dirs = subdirs

        if spec.recursive:
            stack.extend((d / s, in_extras) for s in reversed(free_dirs))


def _role(e: FileEntry, role: str) -> FileEntry:
    e.role = role
    return e


def _classify_member(e: FileEntry, include: set[str], ignored) -> FileEntry:
    ext = e.path.suffix.lower()
    if ext in include:
        e.role = "extra"  # a second video inside an attached folder is never the feature
    elif ext in SIDECAR_EXTENSIONS:
        e.role = "sidecar"
    else:
        e.role = "other"
    return e
