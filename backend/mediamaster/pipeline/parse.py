"""Name parsing (SPEC §4.2).

guessit runs on the filename and on up to two parent folders, then the
results are merged: the file wins for episode numbers, the folder wins for
title and year when the filename is terse. An anime pre-parser runs first
and extracts the leading ``[Group]``, the trailing ``[CRC32]``, an absolute
episode number, a version suffix (``v2``) and batch ranges. Explicit
provider IDs (``{tmdb-603}``, ``tt0133093``, ``[tvdbid-81189]``,
``[anidb-69]``) are pulled out before guessit sees the name (SPEC §4.8).

Parsing is pure: no I/O, no network.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from functools import lru_cache
from pathlib import PurePath
from typing import Any

from mediamaster.pipeline.media_types import VIDEO_EXTENSIONS, is_extra_name

# --- explicit provider IDs -------------------------------------------------

_ID_SOURCES = {
    "tmdb": "tmdb",
    "tmdbid": "tmdb",
    "tvdb": "tvdb",
    "tvdbid": "tvdb",
    "imdb": "imdb",
    "imdbid": "imdb",
    "anidb": "anidb",
    "anidbid": "anidb",
    "anilist": "anilist",
    "anilistid": "anilist",
    "mal": "mal",
    "malid": "mal",
    "kitsu": "kitsu",
    "kitsuid": "kitsu",
    "tvmaze": "tvmaze",
    "tvmazeid": "tvmaze",
}
_ID_TAG = re.compile(
    r"[\[{(]\s*(" + "|".join(sorted(_ID_SOURCES, key=len, reverse=True)) + r")\s*[-=:]\s*"
    r"(tt\d{7,9}|\d{1,10})\s*[\]})]",
    re.IGNORECASE,
)
_IMDB_BARE = re.compile(r"(?<![A-Za-z0-9])(tt\d{7,9})(?![A-Za-z0-9])")

# --- anime pre-parser ------------------------------------------------------

_LEADING_TAG = re.compile(r"^\s*\[([^\[\]]{1,60})\]\s*")
_CRC = re.compile(r"[\[(]([0-9A-Fa-f]{8})[\])]")
# "Title - 12", "Title - 012v2", "Title - 01-12", "Title - 01~12"
_DASH_EP = re.compile(
    r"^(?P<title>.+?)\s+-\s+(?P<ep>\d{1,4})(?:v(?P<ver>\d))?"
    r"(?:\s*[-~]\s*(?P<ep2>\d{1,4})(?:v\d)?)?"
    r"(?P<end>(?:\s*(?:END|FINAL))?)(?=$|[\s\[\(._])(?P<rest>.*)$",
    re.IGNORECASE,
)
# "(01-26)" or "[01-12]" batch range anywhere in the name
_BRACKET_RANGE = re.compile(r"[\[(]\s*(\d{1,4})\s*[-~]\s*(\d{1,4})\s*[\])]")
_TITLE_SEASON = re.compile(r"\s+S(\d{1,2})$", re.IGNORECASE)
_BRACKETS = re.compile(r"[\[(][^\[\]()]*[\])]")
_WEBSITE = re.compile(r"(www\.|\.com|\.org|\.net|\.to\b|\.cc\b)", re.IGNORECASE)

# --- post-processing ------------------------------------------------------

_EDITION_WORDS = re.compile(
    r"^(final cut|director'?s cut|extended( cut| edition)?|unrated|uncut|theatrical( cut)?|"
    r"remastered|special edition|ultimate edition|imax|criterion|collector'?s edition)$",
    re.IGNORECASE,
)
_PART_WORD = re.compile(
    r"\bpart[ ._-]+(one|two|three|four|five|six|seven|eight|nine|ten)\b", re.IGNORECASE
)
_GENERIC_FOLDER = re.compile(
    r"^(season[ ._-]*\d{1,3}|s\d{1,3}|specials?|extras?|featurettes?|subs?|subtitles?|"
    r"samples?|disc[ ._-]*\d+|cd[ ._-]*\d+|staging|downloads?|complete|inbox|"
    r"movies?|tv|tv shows?|series|shows?|anime)$",
    re.IGNORECASE,
)
_SEASON_FOLDER = re.compile(r"^(?:season|series|staffel|saison)[ ._-]*(\d{1,3})$|^s(\d{1,3})$", re.I)
_SPECIALS_FOLDER = re.compile(r"^specials?$", re.IGNORECASE)
_HDR_MAP = {"Dolby Vision": "DV", "HDR10": "HDR10", "HDR10+": "HDR10+", "HLG": "HLG"}


# Camera / disc / device names whose digits are not episode numbers.
_DEVICE_NAME = re.compile(r"^(?:IMG|VID|MVI|DSC|DSCF|DJI|GOPR|PXL|VTS)[_-]?\d+(?:_\d+)*$", re.I)
_ISO_DATE = re.compile(r"(?<!\d)((?:19|20)\d\d)[.\-_ ](0[1-9]|1[0-2])[.\-_ ](0[1-9]|[12]\d|3[01])(?!\d)")
_BARE_NUMBER = re.compile(r"^\s*(\d{1,3})\s*$")


@dataclass
class ParsedName:
    title: str | None = None
    year: int | None = None
    season: int | None = None
    episodes: list[int] = field(default_factory=list)
    absolute_episode: int | None = None
    episode_title: str | None = None
    air_date: str | None = None
    release_group: str | None = None
    resolution: str | None = None
    source: str | None = None
    video_codec: str | None = None
    audio_codec: str | None = None
    hdr: str | None = None
    edition: str | None = None
    part: int | None = None
    crc32: str | None = None
    version: int | None = None
    country: str | None = None
    language_hints: list[str] = field(default_factory=list)
    external_ids: dict[str, str] = field(default_factory=dict)
    # Phase 3: guessit's alternative title ("Ghostbusters - Afterlife" → "Afterlife"); the
    # identifier also tries "title alt_title" for "Title - Subtitle" names.
    alt_title: str | None = None
    # Signals kept for classification (SPEC §4.3); not user-visible.
    leading_group_tag: bool = False
    is_extra: bool = False
    guess_type: str | None = None  # guessit's own movie / episode guess
    # The file's own name carried no title (or only a scene abbreviation): the title is the
    # folder's. Such files are asked about one by one, not as a group (audit M9).
    title_from_folder: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@lru_cache(maxsize=1)
def _guessit():
    # Imported lazily: guessit compiles its rule set on first use (~1 s,
    # tens of MB). The idle server never pays for it (SPEC §3.1).
    from guessit import guessit

    return guessit


def _strip_ext(name: str) -> str:
    p = PurePath(name)
    suffix = p.suffix.lower()
    if suffix in VIDEO_EXTENSIONS or suffix in {".srt", ".ass", ".ssa", ".nfo", ".sub", ".idx"}:
        return name[: -len(p.suffix)]
    return name


def extract_ids(text: str) -> tuple[dict[str, str], str]:
    """Return provider IDs found in ``text`` and the text with them removed."""
    ids: dict[str, str] = {}

    def take(m: re.Match) -> str:
        src = _ID_SOURCES[m.group(1).lower()]
        ids.setdefault(src, m.group(2))
        return " "

    text = _ID_TAG.sub(take, text)

    def take_imdb(m: re.Match) -> str:
        ids.setdefault("imdb", m.group(1))
        return " "

    text = _IMDB_BARE.sub(take_imdb, text)
    return ids, re.sub(r"\s{2,}", " ", text).strip()


@dataclass
class _Pre:
    group: str | None = None
    crc32: str | None = None
    title: str | None = None
    episodes: list[int] = field(default_factory=list)
    version: int | None = None
    season: int | None = None
    rest: str = ""


def anime_preparse(stem: str) -> _Pre:
    """Extract anime release conventions from a name without its extension."""
    pre = _Pre()
    s = stem.replace("_", " ").strip()
    m = _LEADING_TAG.match(s)
    if m and not _WEBSITE.search(m.group(1)) and not re.fullmatch(r"\d{1,4}\s*[-~]\s*\d{1,4}", m.group(1)):
        pre.group = m.group(1).strip()
        s = s[m.end() :]
    elif m and _WEBSITE.search(m.group(1)):
        s = s[m.end() :].lstrip(" -")
    crcs = _CRC.findall(s)
    if crcs:
        pre.crc32 = crcs[-1].upper()
    if pre.group or pre.crc32:
        body = _CRC.sub(" ", s).strip()
        dm = _DASH_EP.match(body)
        if dm:
            title = dm.group("title").strip(" -.")
            sm = _TITLE_SEASON.search(title)
            if sm:
                pre.season = int(sm.group(1))
                title = title[: sm.start()].strip()
            pre.title = title or None
            a = int(dm.group("ep"))
            b = int(dm.group("ep2")) if dm.group("ep2") else a
            if b >= a and b - a < 2000:
                pre.episodes = list(range(a, b + 1))
            if dm.group("ver"):
                pre.version = int(dm.group("ver"))
            pre.rest = dm.group("rest")
        else:
            rm = _BRACKET_RANGE.search(body)
            if rm:
                a, b = int(rm.group(1)), int(rm.group(2))
                if b > a and b - a < 2000:
                    pre.episodes = list(range(a, b + 1))
                    pre.title = _BRACKETS.sub(" ", body[: rm.start()]).strip(" -.") or None
    return pre


def _first(v: Any) -> Any:
    if isinstance(v, list):
        return v[0] if v else None
    return v


def _join(v: Any) -> str | None:
    if v is None:
        return None
    if isinstance(v, list):
        return " ".join(str(x) for x in v) or None
    return str(v)


def _lang_codes(v: Any) -> list[str]:
    out: list[str] = []
    for lang in v if isinstance(v, list) else [v]:
        if lang is None:
            continue
        code = getattr(lang, "alpha3", None) or str(lang)
        if code and code not in out:
            out.append(code)
    return out


def _guess(text: str, kind: str | None = None) -> dict[str, Any]:
    opts: dict[str, Any] = {}
    if kind:
        opts["type"] = kind
    try:
        return dict(_guessit()(text, opts))
    except Exception:  # guessit can raise on pathological input; never crash a scan
        return {}


def _from_guess(g: dict[str, Any], raw: str) -> ParsedName:
    p = ParsedName()
    p.title = _join(g.get("title"))
    p.year = _first(g.get("year"))
    season = g.get("season")
    p.season = _first(season)
    ep = g.get("episode")
    if ep is not None:
        p.episodes = [int(e) for e in (ep if isinstance(ep, list) else [ep])]
    p.episode_title = _join(g.get("episode_title"))
    p.alt_title = _join(g.get("alternative_title"))
    if g.get("date") is not None:
        p.air_date = str(g["date"])
    p.release_group = _join(g.get("release_group"))
    p.resolution = _first(g.get("screen_size"))
    p.source = _first(g.get("source"))
    p.video_codec = _first(g.get("video_codec"))
    p.audio_codec = _first(g.get("audio_codec"))
    others = g.get("other") or []
    others = others if isinstance(others, list) else [others]
    hdrs = [_HDR_MAP[o] for o in others if o in _HDR_MAP]
    if hdrs:
        p.hdr = " ".join(dict.fromkeys(hdrs))
    elif g.get("color_depth") == "10-bit" and re.search(r"\bHDR\b", raw, re.IGNORECASE):
        p.hdr = "HDR"
    p.edition = _join(g.get("edition"))
    part = g.get("part") if g.get("part") is not None else g.get("cd")
    p.part = _first(part)
    if g.get("crc32"):
        p.crc32 = str(g["crc32"]).upper()
    p.version = _first(g.get("version"))
    if g.get("country") is not None:
        c = g["country"]
        p.country = getattr(c, "alpha2", None) or str(c)
    langs = _lang_codes(g.get("language")) + [
        f"sub:{c}" for c in _lang_codes(g.get("subtitle_language"))
    ]
    if "Dual Audio" in others and "dual-audio" not in langs:
        langs.append("dual-audio")
    p.language_hints = langs
    p.is_extra = any(o in ("Sample", "Trailer") for o in others)
    p.guess_type = g.get("type")
    return p


def _norm(s: str | None) -> str:
    return re.sub(r"[^a-z0-9]+", "", (s or "").lower())


def _fixups(p: ParsedName, raw: str) -> None:
    # "Final Cut" and friends are editions, not episode titles (SPEC §4.8).
    if (
        p.episode_title
        and not p.episodes
        and p.season is None
        and p.air_date is None
        and _EDITION_WORDS.match(p.episode_title.strip())
    ):
        p.edition = p.edition or p.episode_title
        p.episode_title = None
        p.guess_type = "movie"
    # "Part Two" spelled out belongs to the title ("Dune Part Two"); numeric
    # "Part 2" / "CD2" stays a part.
    wm = _PART_WORD.search(raw)
    if wm and p.title and p.part is not None:
        word = wm.group(1).title()
        if f"part {word.lower()}" not in p.title.lower():
            p.title = f"{p.title} Part {word}"
        p.part = None
    # guessit sometimes reads a trailing word as a group ("Extended Edition")
    if p.release_group and p.release_group.lower() in {"edition", "batch", "complete"}:
        p.release_group = None


def _number_fixups(p: ParsedName, raw: str) -> None:
    if _DEVICE_NAME.match(raw.strip()):
        p.season, p.episodes, p.title = None, [], None
        return
    # guessit can read "(2017)" as both year and season 2017 and take a
    # neighbouring number as the episode. Without an explicit S2017 /
    # "Season 2017" token that numbering is bogus.
    if (
        p.season is not None
        and p.season >= 1900
        and p.season == p.year
        and not re.search(rf"(?:\bS|season[ ._-]*){p.season}", raw, re.I)
    ):
        p.season, p.episodes = None, []
    bm = _BARE_NUMBER.match(raw)
    if bm:  # "3.mkv" inside a season folder
        p.episodes, p.title, p.season = [int(bm.group(1))], None, None
        p.guess_type = "episode"
        return
    dm = _ISO_DATE.search(raw)
    if dm and p.season is None:
        p.air_date = f"{dm.group(1)}-{dm.group(2)}-{dm.group(3)}"
        if p.year is not None and str(p.year) == dm.group(1):
            p.year = None
    # A number right after the title, followed by the year, belongs to the
    # title ("Blade Runner 2049 (2017)").
    if p.title and p.year is not None and p.season is None and not p.episodes:
        spaced = re.sub(r"[._]+", " ", raw)
        nm = re.match(
            re.escape(p.title) + r"\s+(\d{1,4})\s+[\[(]?" + str(p.year) + r"\b", spaced, re.I
        )
        if nm:
            p.title = f"{p.title} {nm.group(1)}"


def parse_filename(name: str) -> ParsedName:
    """Parse a single file or folder name (no path)."""
    stem = _strip_ext(name)
    ids, cleaned = extract_ids(stem)
    pre = anime_preparse(cleaned)
    g = _guess(cleaned if PurePath(name).suffix.lower() not in VIDEO_EXTENSIONS else cleaned + PurePath(name).suffix)
    p = _from_guess(g, cleaned)
    p.external_ids = ids
    if pre.group:
        p.release_group = pre.group
        p.leading_group_tag = True
    if pre.crc32:
        p.crc32 = pre.crc32
    if pre.episodes:
        # Anime convention "[Group] Title - 12": the dash split is more
        # reliable than guessit for titles containing numbers ("Mob Psycho 100").
        p.episodes = pre.episodes
        if pre.title:
            p.title = pre.title
        p.season = pre.season
        if pre.version:
            p.version = pre.version
        rest = pre.rest
        # Language hints come only from the tags after the episode number;
        # title words ("Oshi no Ko") must not read as languages.
        tail = _from_guess(_guess(rest), rest) if rest.strip() else ParsedName()
        p.language_hints = tail.language_hints
        et = re.match(r"^\s*-\s*([^\[\]()]+?)\s*(?:[\[(]|$)", rest)
        p.episode_title = et.group(1).strip() if et else None
        if p.year is not None and p.title and str(p.year) not in (p.title or "") and str(p.year) not in cleaned:
            p.year = None
        p.guess_type = "episode"
    _fixups(p, cleaned)
    _number_fixups(p, cleaned)
    p.is_extra = p.is_extra or is_extra_name(stem)
    # Leading number in a terse episode name: "05 - Pilot.mkv" → episode 5,
    # episode title "Pilot"; the series title must come from the folder.
    if (
        p.episodes
        and p.season is None
        and p.title
        and not p.episode_title
        and re.match(rf"^\s*0*{p.episodes[0]}\s*[-.]\s*", cleaned)
    ):
        p.episode_title, p.title = p.title, None
    if p.episodes and p.season is None and p.air_date is None:
        p.absolute_episode = p.episodes[0]
    return p


@lru_cache(maxsize=1024)
def _folder_info(folders: tuple[str, ...]) -> tuple[ParsedName | None, int | None, bool]:
    """Pick the nearest non-generic folder; also report a season folder.

    Cached: every episode in a folder shares the result. Callers must not
    mutate the returned ParsedName.
    """
    season: int | None = None
    specials = False
    for name in folders:  # nearest first
        sm = _SEASON_FOLDER.match(name.strip())
        if sm:
            if season is None:
                season = int(sm.group(1) or sm.group(2))
            continue
        if _SPECIALS_FOLDER.match(name.strip()):
            specials = True
            continue
        if _GENERIC_FOLDER.match(name.strip()):
            continue
        fp = parse_filename(name)
        if fp.title:
            if season is None and fp.season is not None and not fp.episodes:
                season = fp.season
            return fp, season, specials
    return None, season, specials


def _terse(file_title: str | None, folder: ParsedName) -> bool:
    if not file_title:
        return True
    ft, dt = _norm(file_title), _norm(folder.title)
    if not dt:
        return False
    if ft == dt:
        return True
    # Scene-style abbreviation ("mn-1080p.mkv" inside "Movie.Name.2010...")
    if len(ft) <= 6 and " " not in file_title.strip() and file_title.islower():
        return True
    # The folder carries a longer form of the same title.
    return ft in dt and len(dt) > len(ft)


def parse_path(filename: str, folders: list[str] | None = None) -> ParsedName:
    """Parse a file using up to two parent folder names (nearest first)."""
    p = parse_filename(filename)
    if not folders:
        return p
    fp, folder_season, specials = _folder_info(tuple(folders[:2]))
    if fp is not None:
        if _terse(p.title, fp):
            if fp.title:
                if not p.title or _norm(p.title) != _norm(fp.title):
                    p.title_from_folder = True
                p.title = fp.title
                p.alt_title = p.alt_title or fp.alt_title
            if p.year is None:
                p.year = fp.year
        elif p.year is None and fp.year and _norm(fp.title) == _norm(p.title):
            p.year = fp.year
        p.external_ids = {**fp.external_ids, **p.external_ids}
        if not p.release_group and fp.release_group:
            p.release_group = fp.release_group
        if not p.leading_group_tag and fp.leading_group_tag and not p.release_group:
            p.leading_group_tag = True
        for attr in ("resolution", "source", "video_codec", "audio_codec", "hdr", "edition", "country"):
            if getattr(p, attr) is None and getattr(fp, attr) is not None:
                setattr(p, attr, getattr(fp, attr))
        if p.season is None and p.episodes and fp.season is not None and not fp.episodes:
            p.season = fp.season
        if fp.guess_type == "episode" and fp.season is not None and p.guess_type is None:
            p.guess_type = "episode"
    if p.season is None and p.episodes and p.air_date is None:
        if folder_season is not None:
            p.season = folder_season
        elif specials:
            p.season = 0
    if p.season is not None:
        p.absolute_episode = None
    return p
