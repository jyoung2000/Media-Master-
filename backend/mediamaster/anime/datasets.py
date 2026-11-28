"""Offline anime datasets (SPEC §5.5): download, stream-parse into SQLite, refresh weekly.

Two files are used (see docs/providers.md for why Fribb/anime-lists is not):

- manami-project/anime-offline-database, JSON Lines release asset: titles, synonyms, type,
  episode count, year and the cross-IDs AniDB / AniList / MyAnimeList / Kitsu.
- Anime-Lists/anime-lists `anime-list-master.xml`: AniDB → TVDB / TMDB with default season,
  episode offset and per-episode mapping lists (needed for ENTRIES ↔ SEASONS).

Every download goes through the source scheduler (source "local", SPEC §5.7), is
conditional on the stored ETag / Last-Modified, is parsed line by line / element by element
into one transaction (a failed parse rolls back, so the previous copy stays), and the
downloaded file is then removed from <config_dir>/datasets (SPEC §3.1). Nothing else is
ever deleted here.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterator
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.orm import Session

from mediamaster.organize.normalize import normalize_title
from mediamaster.settings_store import get_setting, set_setting
from mediamaster.sources.base import SourceError

log = logging.getLogger(__name__)

STATE_KEY = "anime.datasets"
REFRESH_SECONDS = 7 * 86400
BATCH = 500
DATASETS = ("aod", "lists")
_FILES = {"aod": "anime-offline-database.jsonl", "lists": "anime-list-master.xml"}
_SITE = {
    "anidb.net": "anidb", "anilist.co": "anilist", "myanimelist.net": "mal",
    "kitsu.app": "kitsu", "kitsu.io": "kitsu",
}
_ID_URL = re.compile(r"^https?://(?:www\.)?([a-z.]+)/anime/(\d+)$")
_ARTICLES = ("the", "a", "an")


# --- title keys ------------------------------------------------------------------------


def index_key(title: str | None) -> str:
    """Key for the anime title index: normalized, season words as digits ("2nd Season",
    "Season 2" → "2"), leading article dropped. Same function for indexing and lookup."""
    words = normalize_title(title, season_words=True).split()
    if len(words) > 1 and words[0] in _ARTICLES:
        words = words[1:]
    return " ".join(words)


def _useful_key(key: str) -> bool:
    """Release names are romaji or English: keys with no ASCII letter or digit (Cyrillic,
    CJK, ...) would never match a file name, so they are not stored (keeps /config small)."""
    return bool(key) and any("a" <= c <= "z" or "0" <= c <= "9" for c in key)


# --- parsers (pure, streaming) ---------------------------------------------------------


def iter_aod(path: Path) -> Iterator[dict]:
    """Yield anime objects from the JSON Lines file; the first line is metadata."""
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            obj = json.loads(line)
            if "sources" not in obj:
                continue  # metadata line ($schema, license, lastUpdate)
            yield obj


def aod_meta(path: Path) -> dict:
    with open(path, encoding="utf-8") as fh:
        first = json.loads(fh.readline() or "{}")
    return {k: first.get(k) for k in ("lastUpdate", "license") if k in first}


def entry_ids(sources: list[str]) -> dict[str, int]:
    out: dict[str, int] = {}
    for url in sources:
        m = _ID_URL.match(url)
        if m and m.group(1) in _SITE and _SITE[m.group(1)] not in out:
            out[_SITE[m.group(1)]] = int(m.group(2))
    return out


def _int(v: str | None) -> int | None:
    v = (v or "").strip()
    return int(v) if v.lstrip("-").isdigit() else None


def _season(v: str | None) -> str | None:
    v = (v or "").strip()
    return v if v == "a" or v.isdigit() else None


def iter_lists(path: Path) -> Iterator[dict]:
    """Yield one mapping per <anime> element of anime-list-master.xml."""
    with open(path, "rb") as fh:
        head = fh.read(4096)
    if b"<!DOCTYPE" in head or b"<!ENTITY" in head:
        raise ValueError("anime-list file contains a DOCTYPE; refused")
    for _ev, el in ET.iterparse(path, events=("end",)):
        if el.tag != "anime":
            continue
        a = el.attrib
        aid = _int(a.get("anidbid"))
        if aid is not None:
            maps = []
            for m in el.iter("mapping"):
                pairs = []
                for part in (m.text or "").split(";"):
                    if "-" in part:
                        x, _, y = part.partition("-")
                        if x.strip().isdigit():
                            pairs.append([int(x), [int(t) for t in y.split("+") if t.strip().isdigit()]])
                maps.append({
                    "anidb_season": _int(m.get("anidbseason")),
                    "tvdb_season": _int(m.get("tvdbseason")),
                    "tmdb_season": _int(m.get("tmdbseason")),
                    "start": _int(m.get("start")), "end": _int(m.get("end")),
                    "offset": _int(m.get("offset")) or 0, "pairs": pairs,
                })
            name = el.findtext("name")
            yield {
                "anidb": aid, "name": name,
                "tvdb": _int(a.get("tvdbid")), "tvdb_season": _season(a.get("defaulttvdbseason")),
                "tvdb_offset": _int(a.get("episodeoffset")) or 0,
                "tmdb_tv": _int(a.get("tmdbtv")), "tmdb_season": _season(a.get("tmdbseason")),
                "tmdb_offset": _int(a.get("tmdboffset")) or 0,
                "tmdb_movie": (a.get("tmdbid") or "").strip() or None,
                "imdb": (a.get("imdbid") or "").strip() or None,
                "mappings": json.dumps(maps, separators=(",", ":")),
            }
        el.clear()


# --- loading into SQLite ---------------------------------------------------------------


def load_aod(db: Session, path: Path) -> int:
    """Replace anime_entry and anime_title from the file, in one transaction."""
    conn = db.connection()
    conn.execute(text("DELETE FROM anime_title"))
    conn.execute(text("DELETE FROM anime_entry"))
    entries: list[dict] = []
    titles: list[dict] = []
    n = 0
    ins_e = text("INSERT INTO anime_entry (id, anidb, anilist, mal, kitsu, title, type, episodes,"
                 " status, year, season, duration_s) VALUES (:id, :anidb, :anilist, :mal, :kitsu,"
                 " :title, :type, :episodes, :status, :year, :season, :duration_s)")
    ins_t = text("INSERT INTO anime_title (key, entry_id, is_main) VALUES (:key, :entry_id, :is_main)")
    for obj in iter_aod(path):
        n += 1
        ids = entry_ids(obj.get("sources") or [])
        season = obj.get("animeSeason") or {}
        dur = obj.get("duration") or {}
        entries.append({
            "id": n, "anidb": ids.get("anidb"), "anilist": ids.get("anilist"),
            "mal": ids.get("mal"), "kitsu": ids.get("kitsu"),
            "title": obj.get("title") or "", "type": obj.get("type") or "UNKNOWN",
            "episodes": obj.get("episodes") or None, "status": obj.get("status"),
            "year": season.get("year"), "season": season.get("season"),
            "duration_s": dur.get("value"),
        })
        seen: set[str] = set()
        for i, t in enumerate([obj.get("title"), *(obj.get("synonyms") or [])]):
            k = index_key(t)
            if k in seen or not _useful_key(k):
                continue
            seen.add(k)
            titles.append({"key": k, "entry_id": n, "is_main": i == 0})
        if len(entries) >= BATCH:
            conn.execute(ins_e, entries)
            entries.clear()
        if len(titles) >= BATCH * 8:
            conn.execute(ins_t, titles)
            titles.clear()
    if entries:
        conn.execute(ins_e, entries)
    if titles:
        conn.execute(ins_t, titles)
    if n == 0:
        raise ValueError("the anime-offline-database file has no entries")
    return n


def load_lists(db: Session, path: Path) -> int:
    conn = db.connection()
    conn.execute(text("DELETE FROM anime_map"))
    ins = text("INSERT OR REPLACE INTO anime_map (anidb, name, tvdb, tvdb_season, tvdb_offset,"
               " tmdb_tv, tmdb_season, tmdb_offset, tmdb_movie, imdb, mappings) VALUES (:anidb,"
               " :name, :tvdb, :tvdb_season, :tvdb_offset, :tmdb_tv, :tmdb_season, :tmdb_offset,"
               " :tmdb_movie, :imdb, :mappings)")
    rows: list[dict] = []
    n = 0
    for r in iter_lists(path):
        rows.append(r)
        n += 1
        if len(rows) >= BATCH:
            conn.execute(ins, rows)
            rows.clear()
    if rows:
        conn.execute(ins, rows)
    if n == 0:
        raise ValueError("the anime-list file has no entries")
    return n


_LOADERS: dict[str, Callable[[Session, Path], int]] = {"aod": load_aod, "lists": load_lists}


def load_files(session_factory: Callable[[], Session], aod: Path | None = None,
               lists: Path | None = None) -> dict[str, int]:
    """Load local files (tests, manual import). Never removes the given files."""
    out = {}
    for name, path in (("aod", aod), ("lists", lists)):
        if path is None:
            continue
        with session_factory() as db:
            out[name] = _LOADERS[name](db, Path(path))
            st = _state(db)
            st[name] = {**st.get(name, {}), "rows": out[name], "status": "ok",
                        "fetched_at": time.time(), "checked_at": time.time(),
                        "message": "Loaded from a local file.",
                        **({"meta": aod_meta(Path(path))} if name == "aod" else {})}
            set_setting(db, STATE_KEY, st)
            db.commit()
    return out


# --- state -----------------------------------------------------------------------------


def _state(db: Session) -> dict:
    return dict(get_setting(db, STATE_KEY) or {})


def dataset_status(db: Session) -> dict:
    st = _state(db)
    entries = db.execute(text("SELECT COUNT(*) FROM anime_entry")).scalar() or 0
    maps = db.execute(text("SELECT COUNT(*) FROM anime_map")).scalar() or 0
    ready = entries > 0
    if ready:
        upd = ((st.get("aod") or {}).get("meta") or {}).get("lastUpdate")
        msg = (f"The local anime dataset has {entries:,} anime and {maps:,} season mappings"
               + (f" (dataset dated {upd})." if upd else ".") + " It works offline.")
    else:
        err = (st.get("aod") or {}).get("message")
        msg = ("The local anime dataset has not been downloaded yet. "
               + (f"Last attempt: {err}" if err else "It downloads in the background."))
    return {"ready": ready, "entries": entries, "mappings": maps, "message": msg,
            "datasets": {k: {kk: v for kk, v in (st.get(k) or {}).items() if kk != "etag"}
                         for k in DATASETS}}


# --- download + refresh ----------------------------------------------------------------


def _downloads_dir(config_dir: Path) -> Path:
    d = Path(config_dir) / "datasets"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _remove_download(path: Path, config_dir: Path) -> None:
    """Remove a dataset file this app downloaded itself (SPEC §3.1: parsed, then deleted).
    Refuses anything outside <config_dir>/datasets or not named *.download."""
    base = (Path(config_dir) / "datasets").resolve()
    p = Path(path).resolve()
    if p.parent != base or not p.name.endswith(".download"):
        raise ValueError(f"refusing to remove {p}: not a dataset download")
    from mediamaster.duplicates.executor import discard_app_file

    discard_app_file(p, base, (".download",))


async def refresh(scheduler, session_factory: Callable[[], Session], config_dir: Path,
                  urls: dict[str, str], *, force: bool = False) -> dict[str, str]:
    """Refresh each dataset when due (weekly) with a conditional GET. One attempt each, no
    retry loop; a failure keeps the previous copy. Returns {dataset: outcome}."""
    out: dict[str, str] = {}
    for name in DATASETS:
        with session_factory() as db:
            st = _state(db).get(name, {})
        now = time.time()
        due_at = ((st.get("checked_at") or 0) + REFRESH_SECONDS if st.get("rows")
                  else (st.get("failed_at") or 0) + 86400)
        if not force and now < due_at:
            out[name] = "fresh"
            continue
        dest = _downloads_dir(config_dir) / f"{_FILES[name]}.download"
        try:
            res = await scheduler.download("local", urls[name], str(dest),
                                           etag=st.get("etag") if st.get("rows") else None,
                                           last_modified=st.get("last_modified") if st.get("rows") else None)
            if res["status"] == 304:
                st.update(checked_at=now, status="ok", message="Unchanged since the last download.")
                out[name] = "unchanged"
            else:
                def _parse() -> tuple[int, dict]:
                    with session_factory() as db:
                        n = _LOADERS[name](db, dest)
                        db.commit()
                    return n, (aod_meta(dest) if name == "aod" else {})

                n, meta = await asyncio.to_thread(_parse)
                st.update(rows=n, etag=res.get("etag"), last_modified=res.get("last_modified"),
                          fetched_at=now, checked_at=now, status="ok",
                          message=f"Downloaded and loaded {n:,} rows.")
                if meta:
                    st["meta"] = meta
                out[name] = "loaded"
        except SourceError as exc:
            _failed(st, now, exc.message)
            out[name] = "failed"
        except (ValueError, ET.ParseError, OSError) as exc:
            log.warning("dataset %s could not be loaded: %s", name, exc)
            _failed(st, now, "The downloaded file could not be read; the previous copy is kept.")
            out[name] = "failed"
        finally:
            if dest.exists():
                _remove_download(dest, config_dir)
        with session_factory() as db:
            all_st = _state(db)
            all_st[name] = st
            set_setting(db, STATE_KEY, all_st)
            db.commit()
    return out


def _failed(st: dict, now: float, message: str) -> None:
    """One attempt per day after a failure (never a retry loop, SPEC §5.3 AniDB note)."""
    st.update(status="failed", message=message, failed_at=now)
    if st.get("rows"):
        st["checked_at"] = now - REFRESH_SECONDS + 86400


def next_due(db: Session) -> float:
    """Seconds until the next dataset is due: 0 when one was never loaded (a day after a
    failed first attempt), else when its weekly check falls due."""
    st = _state(db)
    now = time.time()
    waits = []
    for name in DATASETS:
        s = st.get(name) or {}
        if not s.get("rows"):
            waits.append(max(0.0, (s.get("failed_at") or 0) + 86400 - now))
        else:
            waits.append(max(0.0, (s.get("checked_at") or 0) + REFRESH_SECONDS - now))
    return min(waits)


class DatasetTimer:
    """One sleeping task: wakes when the next refresh is due (no polling, SPEC §3.1)."""

    def __init__(self, scheduler_getter, session_factory, settings, enabled_check) -> None:
        self._sched = scheduler_getter
        self._sf = session_factory
        self._settings = settings
        self._enabled = enabled_check
        self._task: asyncio.Task | None = None

    def start(self) -> None:
        self._task = asyncio.get_running_loop().create_task(self._run())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass

    async def _run(self) -> None:
        first = True
        while True:
            with self._sf() as db:
                wait = next_due(db)
            if first:
                wait = max(wait, self._settings.datasets_first_delay_seconds)
                first = False
            await asyncio.sleep(max(wait, 60.0))
            if not self._enabled():
                await asyncio.sleep(REFRESH_SECONDS)
                continue
            urls = {"aod": self._settings.anime_offline_db_url,
                    "lists": self._settings.anime_lists_url}
            try:
                await refresh(self._sched(), self._sf, self._settings.config_dir, urls)
            except Exception:  # noqa: BLE001 - never loop on errors: wait a full day
                log.exception("dataset refresh failed")
                await asyncio.sleep(86400)
