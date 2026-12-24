"""The organization backup file (Phase 10 part 4, plan §6.1, §6.2, §6.4).

One file, `mediamaster-backup-<date>.mmbackup`: gzip-compressed JSON Lines, UTF-8, no media. Lines,
in order: the header, one `file` line per file, one `rule` line per rule, and the trailer, whose
sha256 is over the uncompressed bytes of every line before it.

- `BackupWriter` writes one backup. Records are spooled to `<dest>.part` as they are added, and
  `finish()` writes the gzip file (header, spool, trailer) with an exclusive create, so a backup is
  never overwritten. The caller removes the spool (`spool_path`) when it is done with it.
- `read_backup(path)` is the strict reader. It refuses the whole file, with `BackupRefused`, on any
  problem: a truncated or damaged file, a newer version, a file over a limit, a path that leaves its
  folder. It executes nothing: the file is parsed as JSON and every field is checked for type and
  length. Each file record is returned with `path`, rebuilt from its root and `rel`.
- `rebuild_path(root, rel)` applies the name rules of plan §6.4 to `rel`.

Standard library only.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import math
import os
import re
import unicodedata
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

FORMAT = "mediamaster-backup"
VERSION = 1
MAX_FILE = 128 * 1024 * 1024  # uncompressed bytes of the whole file (R2-I1: the memory of an import)
MAX_FILE_RECORDS = 300_000  # file records one import holds in memory (P4-M4: refused by the header)
MAX_RULE_RECORDS = 10_000
MAX_LINE = 64 * 1024  # bytes of one line, without its newline
MAX_STRING = 4 * 1024  # bytes of one string field
MAX_TITLE = 1024  # bytes of one title (plan §6.4)
MAX_PATH = 4096  # bytes of one path
MAX_PART = 255  # bytes of one part of a path
MAX_DEPTH = 16  # nesting of a rule's value
MAX_RULE_NODES = 4096  # values (lists, dicts, scalars) in one rule's value
MAX_RULE_NODES_TOTAL = 200_000  # values in all the rules of one import (R2-I1)
MAX_EXTERNAL_IDS = 16  # external ids of one match
MAX_EPISODES = 1_000_000  # episode numbers in the matches of one import, all records together (R3-M5)
# the keys this format defines; every other key of a record is dropped as it is decoded (R2-I1)
FILE_KEYS = ("type", "uid", "parent_uid", "name", "category", "root", "rel", "status", "match", "size",
             "mtime", "fingerprint", "dev", "inode", "locked", "locked_by")
MATCH_KEYS = ("source", "external_ids", "title", "year", "season", "absolute", "episodes")
RULE_RECORD_KEYS = ("type", "key", "value")
HEADER_ALLOWANCE = 64 * 1024  # room kept for the header and the trailer in the writer's size check
CATEGORIES = ("movie", "tv", "anime", "mixed", "other")  # a library folder's category
FILE_CATEGORIES = ("movie", "tv", "anime", "new")  # a file's category (plan §6.2)
RULE_KEYS = ("naming", "routing_rules", "files_prefs", "folder_locks")
EXTENSION = ".mmbackup"
SPOOL_SUFFIX = ".part"

# The refusal words. Only the first two are quoted by the plan; the rest say the same thing in the
# same plain form (a refusal never changes anything).
INCOMPLETE = "This backup is incomplete or damaged. Nothing was changed."
NEWER = "This backup was made by a newer mediaMaster. Update mediaMaster to import it."
TOO_LARGE = "This backup is too large to import. Nothing was changed."
BAD_PATH = "This backup is refused: a file in it would be put outside its folder. Nothing was changed."

_HEX32 = re.compile(r"^[0-9a-f]{32}$")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_INSTALL = re.compile(r"^[0-9a-f]{1,128}$")
_DRIVE = re.compile(r"^[A-Za-z]:")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


class BackupRefused(Exception):
    """The backup is refused whole. `str(exc)` is the words shown to the user; `reason` says what
    was found (for the log and the API detail), and is not shown in the words."""

    def __init__(self, words: str, reason: str | None = None) -> None:
        super().__init__(words)
        self.words = words
        self.reason = reason


class RecordError(ValueError):
    """A record that does not fit the format. `kind` is "path" (a path that leaves its folder or
    has a bad name), "size" (over a limit) or "damaged" (wrong type or shape)."""

    def __init__(self, kind: str, reason: str) -> None:
        super().__init__(reason)
        self.kind = kind
        self.reason = reason


@dataclass
class Backup:
    header: dict[str, Any]
    files: list[dict[str, Any]]
    rules: list[dict[str, Any]]


# --- field checks -----------------------------------------------------------------------------


def _str(value: Any, what: str, *, max_bytes: int = MAX_STRING, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise RecordError("damaged", f"{what} is not text")
    if not allow_empty and value == "":
        raise RecordError("damaged", f"{what} is empty")
    if len(value.encode("utf-8", "surrogatepass")) > max_bytes:
        raise RecordError("size", f"{what} is longer than {max_bytes} bytes")
    return value


def _opt_str(value: Any, what: str, *, max_bytes: int = MAX_STRING) -> str | None:
    return None if value is None else _str(value, what, max_bytes=max_bytes)


def _int(value: Any, what: str, *, lo: int | None = None, hi: int | None = None) -> int:
    if type(value) is not int:  # bool is an int in Python: refused here
        raise RecordError("damaged", f"{what} is not a whole number")
    if (lo is not None and value < lo) or (hi is not None and value > hi):
        raise RecordError("damaged", f"{what} is out of range")
    return value


def _opt_int(value: Any, what: str) -> int | None:
    return None if value is None else _int(value, what)


def _bool(value: Any, what: str) -> bool:
    if type(value) is not bool:
        raise RecordError("damaged", f"{what} is not true or false")
    return value


def _number(value: Any, what: str) -> float:
    if type(value) not in (int, float) or not math.isfinite(value):
        raise RecordError("damaged", f"{what} is not a number")
    return float(value)


def _abs_path(value: Any, what: str) -> str:
    text = _str(value, what, max_bytes=MAX_PATH)
    if not text.startswith("/") or _CONTROL.search(text) or "\\" in text:
        raise RecordError("path", f"{what} is not an absolute path")
    return text


class _Nodes:
    """The budgets of one import, shared by the reader and the writer. `rule` counts the values of the
    rule being checked (reset by check_rule; MAX_RULE_NODES); `total` the values of all the rules
    (MAX_RULE_NODES_TOTAL, R2-I1); `episodes` the episode numbers of all the matches (MAX_EPISODES)."""

    def __init__(self) -> None:
        self.total = 0
        self.rule = 0
        self.episodes = 0

    def take(self) -> None:
        self.total += 1
        self.rule += 1
        if self.rule > MAX_RULE_NODES or self.total > MAX_RULE_NODES_TOTAL:
            raise RecordError("size", "the rules hold more data than one import can keep")

    def take_episodes(self, n: int) -> None:
        if self.episodes + n > MAX_EPISODES:
            raise RecordError("size", "the matches hold more episode numbers than one import can keep")
        self.episodes += n


def _known(rec: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
    """A fresh dict with only the keys of the format: an unknown key is never held (R2-I1)."""
    return {k: rec[k] for k in keys if k in rec}


def _json_value(value: Any, depth: int = 0, nodes: "_Nodes | None" = None) -> Any:
    if depth > MAX_DEPTH:
        raise RecordError("size", "a rule is nested too deeply")
    if nodes is not None:
        nodes.take()
    if value is None or type(value) in (bool, int):
        return value
    if type(value) is float:
        return _number(value, "a number in a rule")
    if isinstance(value, str):
        return _str(value, "text in a rule", allow_empty=True)
    if isinstance(value, list):
        return [_json_value(v, depth + 1, nodes) for v in value]
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if not isinstance(k, str):
                raise RecordError("damaged", "a key in a rule is not text")
            out[_str(k, "a key in a rule", allow_empty=True)] = _json_value(v, depth + 1, nodes)
        return out
    raise RecordError("damaged", "a rule holds a value that is not plain data")


# --- paths --------------------------------------------------------------------------------------


def check_rel(rel: Any) -> list[str]:
    """The parts of `rel` (below its root) if every part passes the name rules of plan §6.4 and §8.2:
    no `..`, no `.`, no leading `/`, no drive letter, no control character, no backslash, NFC, at
    most 255 bytes a part. Raises RecordError('path') otherwise."""
    text = _str(rel, "rel", max_bytes=MAX_PATH)
    if text.startswith("/"):
        raise RecordError("path", "rel is an absolute path")
    if _DRIVE.match(text):
        raise RecordError("path", "rel starts with a drive letter")
    if _CONTROL.search(text):
        raise RecordError("path", "rel holds a control character")
    if "\\" in text:
        raise RecordError("path", "rel holds a backslash")
    if unicodedata.normalize("NFC", text) != text:
        raise RecordError("path", "rel is not NFC")
    parts = text.split("/")
    for part in parts:
        if part == "..":
            raise RecordError("path", "rel holds '..'")
        if part in ("", "."):
            raise RecordError("path", "rel holds an empty or '.' part")
        if len(part.encode("utf-8")) > MAX_PART:
            raise RecordError("path", f"a part of rel is longer than {MAX_PART} bytes")
    return parts


def rebuild_path(root: str, rel: str) -> str:
    """The absolute path of `rel` below `root`. The result must be inside `root`."""
    root = _abs_path(root, "root")
    parts = check_rel(rel)
    root_n = os.path.normpath(root)
    full = os.path.normpath(os.path.join(root_n, *parts))
    if len(full.encode("utf-8")) > MAX_PATH:
        raise RecordError("size", "the path is longer than 4,096 bytes")
    if full == root_n or os.path.commonpath([root_n, full]) != root_n:
        raise RecordError("path", "the path is not inside its folder")
    return full


# --- records ------------------------------------------------------------------------------------


def check_header(h: Any) -> dict[str, Any]:
    if not isinstance(h, dict):
        raise RecordError("damaged", "the header is not an object")
    if h.get("format") != FORMAT:
        raise RecordError("damaged", "the file is not a mediaMaster backup")
    version = h.get("version")
    if type(version) is not int:
        raise RecordError("damaged", "the version is not a whole number")
    if version > VERSION:
        raise _Newer()
    if version != VERSION:
        raise RecordError("damaged", "the version is not one this mediaMaster reads")
    counts = h.get("counts")
    if not isinstance(counts, dict):
        raise RecordError("damaged", "the counts are missing")
    _int(counts.get("files"), "counts.files", lo=0)
    _int(counts.get("rules"), "counts.rules", lo=0)
    if counts["files"] > MAX_FILE_RECORDS or counts["rules"] > MAX_RULE_RECORDS:
        # refused before any record is read: every record of an accepted file is held in memory (P4-M4)
        raise RecordError("size", "the header counts more records than one import can hold")
    _str(h.get("created_at"), "created_at", max_bytes=64)
    _str(h.get("app_version"), "app_version", max_bytes=64)
    install = _str(h.get("install_id"), "install_id", max_bytes=128)
    if not _INSTALL.match(install):
        raise RecordError("damaged", "install_id is not hex")
    roots = h.get("roots")
    if not isinstance(roots, list) or len(roots) > 10000:
        raise RecordError("damaged", "the folders are missing")
    for r in roots:
        if not isinstance(r, dict):
            raise RecordError("damaged", "a folder is not an object")
        if r.get("category") not in CATEGORIES:
            raise RecordError("damaged", "a folder has no category")
        _abs_path(r.get("path"), "a folder's path")
        for flag in ("new_titles", "organize_in_place", "deletions_allowed"):
            _bool(r.get(flag), f"a folder's {flag}")
        _opt_str(r.get("checked_at"), "checked_at", max_bytes=64)
    return h


class _Newer(RecordError):
    def __init__(self) -> None:
        super().__init__("newer", "the version is newer than this mediaMaster reads")


def check_file(rec: Any, roots: set[str] | None = None, nodes: "_Nodes | None" = None) -> dict[str, Any]:
    """Validate one `file` record (plan §6.2). `roots` (the header's folder paths) must hold its root
    when given. `nodes` (the import's budgets) is charged for the record's episode numbers once the
    record is otherwise valid. Returns the record."""
    if not isinstance(rec, dict):
        raise RecordError("damaged", "a file record is not an object")
    _str(rec.get("uid"), "uid", max_bytes=32)
    if not _HEX32.match(rec["uid"]):
        raise RecordError("damaged", "uid is not an id")
    parent = rec.get("parent_uid")
    if parent is not None and (not isinstance(parent, str) or not _HEX32.match(parent)):
        raise RecordError("damaged", "parent_uid is not an id")
    name = _str(rec.get("name"), "name", max_bytes=MAX_PATH)
    if name in (".", "..") or "/" in name or _CONTROL.search(name):
        raise RecordError("path", "name is not a file name")
    if rec.get("category") not in FILE_CATEGORIES:
        raise RecordError("damaged", "category is not one of movie, tv, anime, new")
    root = _abs_path(rec.get("root"), "root")
    if roots is not None and root not in roots:
        raise RecordError("path", "the file's folder is not one of the backup's folders")
    check_rel(rec.get("rel"))
    _str(rec.get("status"), "status", max_bytes=32)
    match = rec.get("match")
    eps = _check_match(match) if match is not None else None
    _int(rec.get("size"), "size", lo=0)
    _number(rec.get("mtime"), "mtime")
    fp = rec.get("fingerprint")
    if fp is not None and (not isinstance(fp, str) or not _HEX64.match(fp)):
        raise RecordError("damaged", "fingerprint is not a sha256")
    for k in ("dev", "inode"):
        if rec.get(k) is not None:
            _int(rec.get(k), k)
    _bool(rec.get("locked"), "locked")
    locked_by = rec.get("locked_by")
    if locked_by is not None:
        _abs_path(locked_by, "locked_by")
    out = _known(rec, FILE_KEYS)  # a fresh record: no unknown key is held (R2-I1)
    if match is not None:
        out["match"] = _known(match, MATCH_KEYS)
        if eps is not None:
            out["match"]["episodes"] = eps
            if nodes is not None:
                nodes.take_episodes(len(eps))
    return out


def _check_match(m: Any) -> tuple[int, ...] | None:
    """Validate one match; returns its episode numbers as a tuple (compact: no list is held)."""
    if not isinstance(m, dict):
        raise RecordError("damaged", "match is not an object")
    _str(m.get("source"), "match source", max_bytes=64)
    ext = m.get("external_ids")
    if not isinstance(ext, dict):
        raise RecordError("damaged", "external_ids is not an object")
    if len(ext) > MAX_EXTERNAL_IDS:
        raise RecordError("size", "a match has more external ids than the format allows")
    for k, v in ext.items():
        _str(k, "an external id name", max_bytes=64)
        if type(v) is not int and not isinstance(v, str):
            raise RecordError("damaged", "an external id is not text or a number")
        if isinstance(v, str):
            _str(v, "an external id", max_bytes=256)
    _str(m.get("title"), "match title", max_bytes=MAX_TITLE, allow_empty=True)
    _opt_int(m.get("year"), "year")
    _opt_int(m.get("season"), "season")
    _opt_int(m.get("absolute"), "absolute")
    eps = m.get("episodes")
    if eps is None:
        return None
    if not isinstance(eps, list) or len(eps) > 1000:
        raise RecordError("damaged", "episodes is not a list")
    for e in eps:
        _int(e, "an episode", lo=0)
    return tuple(eps)


def check_rule(rec: Any, nodes: "_Nodes | None" = None) -> dict[str, Any]:
    if not isinstance(rec, dict):
        raise RecordError("damaged", "a rule record is not an object")
    nodes = nodes if nodes is not None else _Nodes()
    nodes.rule = 0  # the per-rule budget starts again with each rule (R3-M3)
    key = rec.get("key")
    if key not in RULE_KEYS:
        raise RecordError("damaged", "a rule has a key this mediaMaster does not know")
    value = _json_value(rec.get("value"), 0, nodes)
    out = _known(rec, RULE_RECORD_KEYS)
    out["value"] = value
    return out


def _dumps(obj: Any) -> bytes:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")


# --- writer -------------------------------------------------------------------------------------


class BackupWriter:
    """Writes one backup. `add_file` and `add_rule` validate and spool a record; `finish()` writes
    the file. Nothing is overwritten: the final file and the spool are created exclusively."""

    def __init__(self, dest: str | Path, *, created_at: str, app_version: str, install_id: str,
                 roots: list[dict[str, Any]]) -> None:
        self.dest = Path(dest)
        self.spool_path = Path(str(self.dest) + SPOOL_SUFFIX)
        self._header = check_header({
            "type": "header", "format": FORMAT, "version": VERSION, "created_at": created_at,
            "app_version": app_version, "install_id": install_id, "counts": {"files": 0, "rules": 0},
            "roots": roots,
        })
        self._root_paths = {r["path"] for r in roots}
        self._nodes = _Nodes()  # the reader's budgets, so an export the reader would refuse is refused here
        self._spool = open(self.spool_path, "xb")  # noqa: SIM115 - closed in finish()
        self._bytes = 0
        self.files = 0
        self.rules = 0

    def _line(self, obj: dict[str, Any]) -> None:
        data = _dumps(obj) + b"\n"
        if len(data) - 1 > MAX_LINE:
            raise RecordError("size", "a record is longer than 64 KiB")
        if self._bytes + len(data) > MAX_FILE - HEADER_ALLOWANCE:
            raise RecordError("size", "the backup is larger than 128 MiB")
        self._spool.write(data)
        self._bytes += len(data)

    def add_file(self, rec: dict[str, Any]) -> None:
        if self.files >= MAX_FILE_RECORDS:
            raise RecordError("size", "more files than one import can hold")
        saved = self._nodes.episodes  # a refused record charges no budget
        try:
            rec = check_file({"type": "file", **{k: v for k, v in rec.items() if k != "type"}},
                             self._root_paths, self._nodes)
            self._line(rec)
        except RecordError:
            self._nodes.episodes = saved
            raise
        self.files += 1

    def add_rule(self, rec: dict[str, Any]) -> None:
        if self.rules >= MAX_RULE_RECORDS:
            raise RecordError("size", "more rules than one import can hold")
        rec = check_rule({"type": "rule", **{k: v for k, v in rec.items() if k != "type"}}, self._nodes)
        self._line(rec)
        self.rules += 1

    def finish(self) -> Path:
        self._spool.close()
        header = dict(self._header, counts={"files": self.files, "rules": self.rules})
        header_bytes = _dumps(header) + b"\n"
        if len(header_bytes) - 1 > MAX_LINE:
            raise RecordError("size", "the header is longer than 64 KiB")
        digest = hashlib.sha256(header_bytes)
        lines = 1 + self.files + self.rules
        with open(self.dest, "xb") as raw, gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as gz:
            gz.write(header_bytes)
            with open(self.spool_path, "rb") as sp:
                while chunk := sp.read(1 << 20):
                    digest.update(chunk)
                    gz.write(chunk)
            gz.write(_dumps({"type": "trailer", "lines": lines, "sha256": digest.hexdigest()}) + b"\n")
        return self.dest


def write_backup(dest: str | Path, *, created_at: str, app_version: str, install_id: str,
                 roots: list[dict[str, Any]], files: list[dict[str, Any]],
                 rules: list[dict[str, Any]]) -> Path:
    """Write a whole backup from lists (the spool is removed by this function)."""
    w = BackupWriter(dest, created_at=created_at, app_version=app_version, install_id=install_id, roots=roots)
    for f in files:
        w.add_file(f)
    for r in rules:
        w.add_rule(r)
    out = w.finish()
    _remove_spool(w.spool_path)
    return out


def _remove_spool(path: Path) -> None:
    from mediamaster.duplicates.executor import discard_app_file

    discard_app_file(path, path.parent, (SPOOL_SUFFIX,))


# --- reader -------------------------------------------------------------------------------------


def _lines(gz) -> Any:
    """The raw lines of the uncompressed file (each with its newline), within the limits."""
    total = 0
    while True:
        raw = gz.readline(MAX_LINE + 2)
        if raw == b"":
            return
        # raw holds at most MAX_LINE + 2 bytes: a line whose content (without its newline) is over
        # 64 KiB is refused, whether or not its newline was reached.
        if len(raw) > MAX_LINE + 1 or (len(raw) == MAX_LINE + 1 and not raw.endswith(b"\n")):
            raise BackupRefused(TOO_LARGE, "a line is longer than 64 KiB")
        if not raw.endswith(b"\n"):
            raise BackupRefused(INCOMPLETE, "the file ends in the middle of a line")
        total += len(raw)
        if total > MAX_FILE:
            raise BackupRefused(TOO_LARGE, "the file is larger than 128 MiB uncompressed")
        yield raw


def _parse(raw: bytes) -> dict[str, Any]:
    try:
        text = raw[:-1].decode("utf-8")
        obj = json.loads(text, parse_constant=_no_constant)
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise BackupRefused(INCOMPLETE, "a line is not valid JSON") from None
    if not isinstance(obj, dict):
        raise BackupRefused(INCOMPLETE, "a line is not an object")
    return obj


def _no_constant(name: str) -> Any:
    raise ValueError(f"{name} is not allowed")


def _refuse_record(exc: RecordError) -> BackupRefused:
    if exc.kind == "path":
        return BackupRefused(BAD_PATH, exc.reason)
    if exc.kind == "size":
        return BackupRefused(TOO_LARGE, exc.reason)
    if exc.kind == "newer":
        return BackupRefused(NEWER, exc.reason)
    return BackupRefused(INCOMPLETE, exc.reason)


def read_backup(path: str | Path) -> Backup:
    """Read and check the backup at `path`. Raises BackupRefused on any problem; returns the header,
    the file records (each with `path`) and the rule records. Nothing is written or executed."""
    header: dict[str, Any] | None = None
    files: list[dict[str, Any]] = []
    rules: list[dict[str, Any]] = []
    digest = None
    lines_read = 0
    trailer: dict[str, Any] | None = None
    nodes = _Nodes()
    try:
        with open(path, "rb") as raw_f, gzip.GzipFile(fileobj=raw_f, mode="rb") as gz:
            for raw in _lines(gz):
                if trailer is not None:
                    raise BackupRefused(INCOMPLETE, "data after the trailer")
                obj = _parse(raw)
                kind = obj.get("type")
                if header is None:
                    if kind != "header":
                        raise BackupRefused(INCOMPLETE, "the first line is not the header")
                    try:
                        header = check_header(obj)
                    except RecordError as exc:
                        raise _refuse_record(exc) from None
                    digest = hashlib.sha256(raw)
                    lines_read = 1
                    root_paths = {r["path"] for r in header["roots"]}
                    continue
                if kind == "trailer":
                    trailer = obj
                    continue
                digest.update(raw)
                lines_read += 1
                try:
                    if kind == "file":
                        if len(files) >= header["counts"]["files"]:  # refused before the record is held
                            raise BackupRefused(INCOMPLETE, "more file records than the header counts")
                        rec = check_file(obj, root_paths, nodes)
                        rec["path"] = rebuild_path(rec["root"], rec["rel"])
                        files.append(rec)
                    elif kind == "rule":
                        if len(rules) >= header["counts"]["rules"]:
                            raise BackupRefused(INCOMPLETE, "more rule records than the header counts")
                        rules.append(check_rule(obj, nodes))
                    else:
                        raise RecordError("damaged", "a line has an unknown type")
                except RecordError as exc:
                    raise _refuse_record(exc) from None
    except BackupRefused:
        raise
    except (OSError, EOFError, zlib.error, gzip.BadGzipFile) as exc:
        raise BackupRefused(INCOMPLETE, f"the file cannot be read: {exc.__class__.__name__}") from None
    if header is None or trailer is None:
        raise BackupRefused(INCOMPLETE, "the trailer is missing")
    if trailer.get("lines") != lines_read or trailer.get("sha256") != digest.hexdigest():
        raise BackupRefused(INCOMPLETE, "the trailer does not match the file")
    if header["counts"]["files"] != len(files) or header["counts"]["rules"] != len(rules):
        raise BackupRefused(INCOMPLETE, "the counts in the header do not match the lines")
    return Backup(header=header, files=files, rules=rules)
