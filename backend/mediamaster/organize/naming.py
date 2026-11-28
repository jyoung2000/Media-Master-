"""Naming templates, presets and sanitization (SPEC §6.1, §6.2, §6.4).

A template is a relative path pattern. The nesting is fixed (SPEC §4.9): a movie template
has two segments (folder / file); a TV template has three (series folder / season folder /
file). A season-0 folder is always written as "Specials".
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Any

TOKENS = (
    "title", "original_title", "year", "id", "id_source", "season", "episode", "absolute",
    "episode_title", "resolution", "source", "video_codec", "audio_codec", "audio_channels",
    "hdr", "edition", "release_group", "audio_langs", "sub_langs", "part", "ext",
)  # fmt: skip

_EP_FILE = "{title} - S{season:02d}E{episode:02d}< - {episode_title}>.{ext}"
_SEASON = "Season {season:02d}"
_MOVIE_FILE = "{title}< ({year})>< - {edition}>< - pt{part}>.{ext}"


@dataclass(frozen=True)
class Preset:
    id: str
    name: str
    movie: str
    tv: str


PRESETS: dict[str, Preset] = {
    p.id: p
    for p in [
        Preset("plain", "Plain (works with every server)",
               "{title}< ({year})>/" + _MOVIE_FILE,
               "{title}< ({year})>/" + _SEASON + "/" + _EP_FILE),
        Preset("plex", "Plex",
               "{title}< ({year})>< {{{id_source}-{id}}}>/" + _MOVIE_FILE,
               "{title}< ({year})>< {{{id_source}-{id}}}>/" + _SEASON + "/" + _EP_FILE),
        Preset("jellyfin", "Jellyfin",
               "{title}< ({year})>< [{id_source}id-{id}]>/" + _MOVIE_FILE,
               "{title}< ({year})>< [{id_source}id-{id}]>/" + _SEASON + "/" + _EP_FILE),
        Preset("emby", "Emby",
               "{title}< ({year})>< [{id_source}id={id}]>/" + _MOVIE_FILE,
               "{title}< ({year})>< [{id_source}id={id}]>/" + _SEASON + "/" + _EP_FILE),
        Preset("kodi", "Kodi",
               "{title}< ({year})>/" + _MOVIE_FILE,
               "{title}< ({year})>/" + _SEASON + "/" + _EP_FILE),
    ]
}
# SPEC §6.2 anime presets; used from Phase 4 (anime layout).
ANIME_SEASONS = ("{title} ({year})/Season {season:02d}/"
                 "{title} - S{season:02d}E{episode:02d}< - {episode_title}>.{ext}")
ANIME_ENTRIES = "{title} ({year})< [{id_source}-{id}]>/{title} - {episode:02d}< - {episode_title}>.{ext}"

DEFAULT_PRESET = "plain"
_FIELD = re.compile(r"\{\{|\}\}|\{([a-z_]+)(?::([^}]*))?\}")
_ILLEGAL = re.compile(r'[<>"/\\|?*\x00-\x1f]')
MAX_COMPONENT_BYTES = 255
MAX_PATH_BYTES = 4000


class TemplateError(ValueError):
    pass


def _fmt(value: Any, spec: str | None, prev: str) -> str:
    if isinstance(value, list):
        if not value:
            return ""
        sep = "-E" if prev.endswith("E") else "-"
        return sep.join(_fmt(v, spec, prev) for v in value)
    if value is None or value == "":
        return ""
    if spec:
        try:
            return format(value, spec)
        except (ValueError, TypeError):
            return str(value)
    return str(value)


def _render_plain(segment: str, values: dict[str, Any]) -> tuple[str, bool]:
    """Render fields; returns (text, any_field_empty)."""
    out: list[str] = []
    empty = False
    pos = 0
    for m in _FIELD.finditer(segment):
        out.append(segment[pos:m.start()])
        tok = m.group(0)
        if tok == "{{":
            out.append("{")
        elif tok == "}}":
            out.append("}")
        else:
            name = m.group(1)
            if name not in TOKENS:
                raise TemplateError(f"Unknown token {{{name}}}.")
            s = _fmt(values.get(name), m.group(2), "".join(out))
            if not s:
                empty = True
            out.append(s)
        pos = m.end()
    out.append(segment[pos:])
    return "".join(out), empty


def render(template: str, values: dict[str, Any]) -> str:
    """Render tokens and optional `<...>` segments (dropped when a token inside is empty)."""
    out: list[str] = []
    i = 0
    while i < len(template):
        lt = template.find("<", i)
        if lt < 0:
            out.append(_render_plain(template[i:], values)[0])
            break
        gt = template.find(">", lt)
        if gt < 0:
            raise TemplateError("An optional part opened with < is never closed with >.")
        out.append(_render_plain(template[i:lt], values)[0])
        text, empty = _render_plain(template[lt + 1:gt], values)
        if not empty:
            out.append(text)
        i = gt + 1
    return "".join(out)


def sanitize_component(name: str, colon: str = " - ") -> str:
    name = unicodedata.normalize("NFC", name)
    name = re.sub(r"\s*:\s*", colon, name)
    name = _ILLEGAL.sub("", name)
    name = re.sub(r"\s{2,}", " ", name).strip()
    name = name.rstrip(" .")
    # A leading dot would make a hidden file or folder ("../.." gives "...."); audit M14.
    name = name.lstrip(" .")
    if name in ("", ".", ".."):
        name = "_"
    b = name.encode("utf-8")
    if len(b) > MAX_COMPONENT_BYTES:
        stem, dot, ext = name.rpartition(".")
        keep = ext if dot and len(ext) <= 8 else ""
        budget = MAX_COMPONENT_BYTES - len(keep.encode()) - (1 if keep else 0)
        cut = (stem if keep else name).encode("utf-8")[:budget].decode("utf-8", "ignore").rstrip(" .")
        name = f"{cut}.{keep}" if keep else cut
    return name


def render_path(template: str, values: dict[str, Any], category: str, colon: str = " - ") -> list[str]:
    """Render and sanitize each path segment; enforces the fixed nesting of SPEC §4.9."""
    # Split on "/" outside braces and optional segments before rendering, so a "/" in a
    # title can never create a folder.
    segments = split_segments(template)
    flat = category in ("movie", "anime_entries")
    want = 2 if flat else 3
    if len(segments) != want:
        raise TemplateError(
            "A movie template needs a folder and a file name (one /)." if category == "movie"
            else "A one-folder-per-entry template needs a folder and a file name (one /)."
            if category == "anime_entries"
            else "A TV template needs a series folder, a season folder and a file name (two /)."
        )
    parts = []
    for idx, seg in enumerate(segments):
        if not flat and idx == 1 and values.get("season") == 0:
            parts.append("Specials")
            continue
        parts.append(sanitize_component(render(seg, values), colon))
    if len("/".join(parts).encode()) > MAX_PATH_BYTES:
        raise TemplateError("The rendered path is too long.")
    return parts


def split_segments(template: str) -> list[str]:
    segs, cur, depth_b, depth_o = [], [], 0, 0
    i = 0
    while i < len(template):
        c = template[i]
        if template.startswith("{{", i) or template.startswith("}}", i):
            cur.append(template[i:i + 2])
            i += 2
            continue
        if c == "{":
            depth_b += 1
        elif c == "}":
            depth_b -= 1
        elif c == "<":
            depth_o += 1
        elif c == ">":
            depth_o -= 1
        if c == "/" and depth_b == 0 and depth_o == 0:
            segs.append("".join(cur))
            cur = []
        else:
            cur.append(c)
        i += 1
    segs.append("".join(cur))
    return segs


def validate(template: str, category: str) -> None:
    sample = SAMPLE_VALUES["movie" if category == "movie" else "tv"]
    render_path(template, sample, category)


SAMPLE_VALUES: dict[str, dict[str, Any]] = {
    "movie": dict(title="The Matrix", original_title="The Matrix", year=1999, id="603",
                  id_source="tmdb", resolution="1080p", source="BluRay", video_codec="H.264",
                  ext="mkv", edition=None, part=None, release_group="GROUP"),
    "tv": dict(title="Breaking Bad", original_title="Breaking Bad", year=2008, id="1396",
               id_source="tmdb", season=1, episode=[1, 2], episode_title="Pilot",
               resolution="1080p", ext="mkv", release_group="GRP"),
}
SAMPLE_NAMES = {
    "movie": "The.Matrix.1999.1080p.BluRay.x264-GROUP.mkv",
    "tv": "Breaking.Bad.S01E01E02.1080p.BluRay.x264-GRP.mkv",
}
