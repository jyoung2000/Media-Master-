"""Offline anime lookups and the ENTRIES ↔ SEASONS translation (SPEC §5.4, §5.5).

Reads the tables built by mediamaster.anime.datasets. Pure SQL reads, no network.

`translate()` returns a `Mapped` episode or an explicit `Unmappable`; it never guesses an
offset. Rules, in order (Anime-Lists semantics):

1. an explicit episode pair in a mapping list (";3-4;" means AniDB 3 → target 4; a
   target of 0 means "no counterpart");
2. a mapping range (start / end / offset) for that AniDB season;
3. the entry's default target season plus its episode offset. A default of "a" (counted
   from the start of the show at the target) or of season 0 without explicit pairs is
   Unmappable offline.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from sqlalchemy import text
from sqlalchemy.orm import Session

from mediamaster.anime.datasets import index_key

TARGETS = ("tmdb", "tvdb")
EPISODIC = ("TV", "ONA", "OVA", "SPECIAL", "UNKNOWN")
SERIES_TYPES = ("TV", "ONA")


@dataclass(frozen=True)
class Entry:
    id: int
    anidb: int | None
    anilist: int | None
    mal: int | None
    kitsu: int | None
    title: str
    type: str
    episodes: int | None
    status: str | None
    year: int | None

    @property
    def ext_id(self) -> str:
        for site in ("anidb", "anilist", "mal", "kitsu"):
            v = getattr(self, site)
            if v is not None:
                return f"{site}/{v}"
        return f"entry/{self.id}"

    @property
    def has_ids(self) -> bool:
        return any(v is not None for v in (self.anidb, self.anilist, self.mal, self.kitsu))

    def ids(self) -> dict[str, str]:
        return {k: str(getattr(self, k)) for k in ("anidb", "anilist", "mal", "kitsu")
                if getattr(self, k) is not None}


@dataclass(frozen=True)
class Mapped:
    target: str  # tmdb | tvdb
    series_id: int
    season: int
    episodes: tuple[int, ...]


@dataclass(frozen=True)
class EntryEpisode:
    anidb: int
    episode: int


@dataclass(frozen=True)
class Unmappable:
    reason: str


@dataclass
class MapRow:
    anidb: int
    name: str | None
    series: dict[str, int | None] = field(default_factory=dict)  # target -> series id
    season: dict[str, str | None] = field(default_factory=dict)  # target -> "1" | "a" | None
    offset: dict[str, int] = field(default_factory=dict)
    mappings: list[dict] = field(default_factory=list)
    tmdb_movie: str | None = None


_ENTRY_COLS = "id, anidb, anilist, mal, kitsu, title, type, episodes, status, year"


def _entry(row) -> Entry:
    return Entry(*row)


class AnimeDB:
    """Read access to the offline tables through one Session."""

    def __init__(self, db: Session) -> None:
        self.db = db

    def ready(self) -> bool:
        return bool(self.db.execute(text("SELECT 1 FROM anime_entry LIMIT 1")).first())

    def entry(self, entry_id: int) -> Entry | None:
        row = self.db.execute(text(f"SELECT {_ENTRY_COLS} FROM anime_entry WHERE id = :i"),
                              {"i": entry_id}).first()
        return _entry(row) if row else None

    def by_ext(self, site: str, value: int | str) -> Entry | None:
        if site not in ("anidb", "anilist", "mal", "kitsu") or not str(value).isdigit():
            return None
        row = self.db.execute(text(f"SELECT {_ENTRY_COLS} FROM anime_entry WHERE {site} = :v "
                                   "ORDER BY id LIMIT 1"), {"v": int(value)}).first()
        return _entry(row) if row else None

    def by_ext_id(self, ext_id: str) -> Entry | None:
        site, _, value = ext_id.partition("/")
        if site == "entry" and value.isdigit():
            return self.entry(int(value))
        return self.by_ext(site, value)

    def lookup(self, title: str | None) -> list[tuple[Entry, bool]]:
        """Entries whose title or synonym has this index key: (entry, is_main_title)."""
        key = index_key(title)
        if not key:
            return []
        rows = self.db.execute(text(
            f"SELECT {', '.join('e.' + c.strip() for c in _ENTRY_COLS.split(','))}, "
            "MAX(t.is_main) FROM anime_title t JOIN anime_entry e ON e.id = t.entry_id "
            "WHERE t.key = :k GROUP BY e.id ORDER BY e.id"), {"k": key}).all()
        return [(_entry(r[:-1]), bool(r[-1])) for r in rows]

    def has_title(self, title: str | None) -> bool:
        key = index_key(title)
        if not key:
            return False
        return bool(self.db.execute(text("SELECT 1 FROM anime_title WHERE key = :k LIMIT 1"),
                                    {"k": key}).first())

    def titles(self, entry_id: int) -> list[str]:
        return list(self.db.execute(text("SELECT key FROM anime_title WHERE entry_id = :i"),
                                    {"i": entry_id}).scalars())

    def map_row(self, anidb: int | None) -> MapRow | None:
        if anidb is None:
            return None
        r = self.db.execute(text(
            "SELECT anidb, name, tvdb, tvdb_season, tvdb_offset, tmdb_tv, tmdb_season, "
            "tmdb_offset, tmdb_movie, mappings FROM anime_map WHERE anidb = :a"),
            {"a": anidb}).first()
        return _maprow(r) if r else None

    def series_rows(self, target: str, series_id: int) -> list[MapRow]:
        col = "tvdb" if target == "tvdb" else "tmdb_tv"
        rows = self.db.execute(text(
            "SELECT anidb, name, tvdb, tvdb_season, tvdb_offset, tmdb_tv, tmdb_season, "
            f"tmdb_offset, tmdb_movie, mappings FROM anime_map WHERE {col} = :s ORDER BY anidb"),
            {"s": series_id}).all()
        return [_maprow(r) for r in rows]


def _maprow(r) -> MapRow:
    return MapRow(
        anidb=r[0], name=r[1],
        series={"tvdb": r[2], "tmdb": r[5]},
        season={"tvdb": r[3], "tmdb": r[6]},
        offset={"tvdb": r[4] or 0, "tmdb": r[7] or 0},
        tmdb_movie=r[8], mappings=json.loads(r[9] or "[]"),
    )


# --- translation -----------------------------------------------------------------------


def target_for(row: MapRow | None, prefer: str = "tmdb") -> str | None:
    """The series source to lay this entry out by: the preferred one when mapped, else the
    other. None when the entry belongs to no series at either."""
    if row is None:
        return None
    for t in (prefer, *[x for x in TARGETS if x != prefer]):
        if row.series.get(t) and row.season.get(t) is not None:
            return t
    return None


def _target_label(target: str) -> str:
    return "TMDB" if target == "tmdb" else "TVDB"


def entry_to_season(row: MapRow | None, episode: int, target: str,
                    anidb_season: int = 1, straight_through: bool = False) -> Mapped | Unmappable:
    """ENTRIES → SEASONS for one episode of an AniDB entry."""
    if row is None:
        return Unmappable("This anime has no season mapping in the offline dataset.")
    series = row.series.get(target)
    if not series:
        return Unmappable(f"This anime is not linked to a {_target_label(target)} series in "
                          "the offline mapping.")
    key = f"{target}_season"
    for m in row.mappings:
        if m.get("anidb_season") != anidb_season or m.get(key) is None:
            continue
        for src, dst in m.get("pairs") or []:
            if src == episode:
                dst = [d for d in dst if d > 0]
                if not dst:
                    return Unmappable(f"Episode {episode} has no counterpart at "
                                      f"{_target_label(target)}.")
                return Mapped(target, series, m[key], tuple(dst))
        start, end = m.get("start"), m.get("end")
        if start is not None and episode >= start and (end is None or episode <= end):
            return Mapped(target, series, m[key], (episode + (m.get("offset") or 0),))
    if anidb_season != 1:
        return Unmappable("Specials need an explicit episode mapping.")
    season = row.season.get(target)
    if season is None:
        return Unmappable(f"This anime has no {_target_label(target)} season in the mapping.")
    if season == "a" and straight_through:
        # The source counts the show from the start (Dragon Ball Z, Yu-Gi-Oh! at TVDB/TMDB) and so do
        # the files: season 1, the episode counted from the start.
        return Mapped(target, series, 1, (episode + row.offset.get(target, 0),))
    if season == "a":
        return Unmappable(f"{_target_label(target)} counts this show's episodes from the start, "
                          "and the offline mapping has no season for this episode.")
    if season == "0":
        return Unmappable(f"This entry is filed under specials at {_target_label(target)}, and "
                          "the offline mapping has no episode number for it.")
    return Mapped(target, series, int(season), (episode + row.offset.get(target, 0),))


def season_to_entry(adb: AnimeDB, target: str, series_id: int, season: int,
                    episode: int) -> EntryEpisode | Unmappable:
    """SEASONS → ENTRIES: which AniDB entry and episode a series episode belongs to."""
    rows = adb.series_rows(target, series_id)
    if not rows:
        return Unmappable(f"No anime in the offline mapping belongs to this "
                          f"{_target_label(target)} series.")
    key = f"{target}_season"
    hits: set[tuple[int, int]] = set()
    for r in rows:
        for m in r.mappings:
            if m.get("anidb_season") != 1 or m.get(key) != season:
                continue
            for src, dst in m.get("pairs") or []:
                if episode in dst:
                    hits.add((r.anidb, src))
            start, end, off = m.get("start"), m.get("end"), m.get("offset") or 0
            if start is not None and episode - off >= start and (end is None or episode - off <= end):
                hits.add((r.anidb, episode - off))
    if not hits:
        best: tuple[int, MapRow] | None = None
        for r in rows:
            if r.season.get(target) != str(season):
                continue
            off = r.offset.get(target, 0)
            if off < episode and (best is None or off > best[0]):
                best = (off, r)
        if best is not None:
            off, r = best
            ent = adb.by_ext("anidb", r.anidb)
            n = episode - off
            if ent is not None and ent.episodes and n > ent.episodes:
                return Unmappable(f"Season {season} episode {episode} is past the last entry "
                                  "the offline mapping knows for that season.")
            hits.add((r.anidb, n))
    if len(hits) == 1:
        a, e = hits.pop()
        return EntryEpisode(a, e)
    if not hits:
        return Unmappable(f"Season {season} episode {episode} has no entry in the offline "
                          "mapping.")
    return Unmappable(f"Season {season} episode {episode} fits more than one entry.")


def translate(adb: AnimeDB, identity: Entry | tuple[str, int], episode: int, from_scheme: str,
              to_scheme: str, *, target: str = "tmdb",
              season: int | None = None) -> Mapped | EntryEpisode | Unmappable:
    """SPEC §5.5 translate(identity, episode, from_scheme, to_scheme).

    ENTRIES → SEASONS: `identity` is an Entry; returns Mapped or Unmappable.
    SEASONS → ENTRIES: `identity` is (target, series_id) and `season` is required; returns
    EntryEpisode or Unmappable. Same scheme: the episode is returned unchanged."""
    f, t = from_scheme.lower(), to_scheme.lower()
    if f == "entries" and t == "seasons":
        assert isinstance(identity, Entry)
        return entry_to_season(adb.map_row(identity.anidb), episode, target)
    if f == "seasons" and t == "entries":
        tgt, sid = identity  # type: ignore[misc]
        if season is None:
            return Unmappable("A season number is needed.")
        return season_to_entry(adb, tgt, sid, season, episode)
    if f == t == "entries" and isinstance(identity, Entry) and identity.anidb is not None:
        return EntryEpisode(identity.anidb, episode)
    if f == t == "seasons" and isinstance(identity, tuple) and season is not None:
        return Mapped(identity[0], identity[1], season, (episode,))
    return Unmappable("Unknown numbering scheme.")


def series_chain(adb: AnimeDB, row: MapRow, target: str) -> list[tuple[Entry, MapRow]] | None:
    """The TV entries of the same target series in viewing order (default season, offset),
    used to walk absolute episode numbers into sequels (SPEC §4.8). None when the order is
    not clean: an entry without an episode count, a season "a"/0, or two entries in one
    place."""
    sid = row.series.get(target)
    if not sid:
        return None
    out: list[tuple[int, int, Entry, MapRow]] = []
    for r in adb.series_rows(target, sid):
        ent = adb.by_ext("anidb", r.anidb)
        if ent is None or ent.type not in SERIES_TYPES:
            continue
        s = r.season.get(target)
        if s is None or not s.isdigit() or s == "0":
            return None
        if not ent.episodes:
            return None
        out.append((int(s), r.offset.get(target, 0), ent, r))
    out.sort(key=lambda t: (t[0], t[1]))
    keys = [(s, o) for s, o, _e, _r in out]
    if len(set(keys)) != len(keys):
        return None
    return [(e, r) for _s, _o, e, r in out]
