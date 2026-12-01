"""Keeper ranking (SPEC §8.3) with the reason for every place, in plain words.

Default order (configurable in setting `duplicate_rank`): resolution → source → HDR / Dolby
Vision → preferred video codec → audio (lossless, channels) → preferred audio language →
preferred subtitle language → bitrate → size. Proper / repack beats the original at the same
tier (all quality steps equal, before bitrate and size). Ties keep the file that has been in
the library longest.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

DEFAULT_ORDER = ["resolution", "source", "hdr", "codec", "audio", "audio_language",
                 "subtitle_language", "bitrate", "size"]
QUALITY_END = "bitrate"  # proper / repack is decided just before this step

_SOURCES = [  # (score, label, pattern) — first match wins
    (6, "Remux", re.compile(r"\bremux\b", re.I)),
    (5, "BluRay", re.compile(r"\b(blu-?ray|bdrip|brrip|bdremux|bd)\b", re.I)),
    (4, "WEB-DL", re.compile(r"\bweb[ .-]?dl\b|\bweb\b(?![ .-]?rip)", re.I)),
    (3, "WEBRip", re.compile(r"\bweb[ .-]?rip\b", re.I)),
    (2, "HDTV", re.compile(r"\b(hdtv|pdtv|dsr|tvrip)\b", re.I)),
    (1, "DVD", re.compile(r"\b(dvd|dvdrip|dvd-?r|dvd9|dvd5)\b", re.I)),
]
_DV = re.compile(r"\b(dv|dovi|dolby[ .-]?vision)\b", re.I)
_HDR = re.compile(r"\bhdr(10)?(\+|plus)?\b", re.I)
_PROPER = re.compile(r"\b(proper|repack|rerip|real)\b", re.I)
_LOSSLESS = {"truehd", "flac", "alac", "mlp", "dts-hd ma", "dtshd", "dts-hd", "lpcm"}
_CODECS = {"h265": "hevc", "x265": "hevc", "hevc": "hevc", "h.265": "hevc", "h264": "h264",
           "x264": "h264", "avc": "h264", "h.264": "h264", "av1": "av1", "vp9": "vp9",
           "xvid": "mpeg4", "divx": "mpeg4", "mpeg-2": "mpeg2video", "mpeg2": "mpeg2video"}
_LANG2 = {"en": "eng", "de": "ger", "fr": "fre", "es": "spa", "it": "ita", "ja": "jpn",
          "ko": "kor", "zh": "chi", "pt": "por", "ru": "rus", "nl": "dut", "sv": "swe"}
_LANG_ALIASES = {"deu": "ger", "fra": "fre", "zho": "chi", "nld": "dut"}

LABELS = {"resolution": "resolution", "source": "source", "hdr": "HDR / Dolby Vision",
          "codec": "preferred video codec", "audio": "audio", "audio_language":
          "preferred audio language", "subtitle_language": "preferred subtitle language",
          "bitrate": "bitrate", "size": "size", "proper": "proper / repack"}


def _lang(code: str | None) -> str | None:
    if not code:
        return None
    c = code.lower()
    c = _LANG2.get(c, c)
    return _LANG_ALIASES.get(c, c)


@dataclass
class Specs:
    path: str
    size: int
    first_seen: datetime | None = None
    kind: str = "video"  # video | audio | image
    height: int | None = None
    width: int | None = None
    source: tuple[int, str] = (0, "")
    hdr: tuple[int, str] = (0, "")
    codec: str | None = None
    lossless: bool = False
    channels: int = 0
    audio_codec: str | None = None
    audio_langs: list[str] = field(default_factory=list)
    sub_langs: list[str] = field(default_factory=list)
    duration: float | None = None
    proper: bool = False

    @property
    def bitrate(self) -> int:
        return int(self.size * 8 / self.duration) if self.duration else 0

    def to_dict(self) -> dict:
        return {"kind": self.kind, "resolution": _resolution(self),
                "source": self.source[1] or None, "hdr": self.hdr[1] or None,
                "video_codec": self.codec, "audio_codec": self.audio_codec,
                "lossless_audio": self.lossless, "channels": self.channels or None,
                "audio_langs": self.audio_langs, "sub_langs": self.sub_langs,
                "duration": self.duration, "bitrate": self.bitrate or None, "size": self.size,
                "proper": self.proper}


# The steps that mean anything for music and photos: a film's resolution, source and HDR say
# nothing about an MP3, and showing "unknown" for them would be noise, not a reason.
KIND_CRITERIA = {
    "audio": ("audio", "audio_language", "bitrate", "size"),
    "image": ("resolution", "size"),
}


def _resolution(s: Specs) -> str | None:
    if s.kind == "image":
        return f"{s.width} × {s.height}" if s.width and s.height else None
    return f"{s.height}p" if s.height else None


def specs_for(path: str, size: int, info: dict | None, parsed: dict | None,
              first_seen: datetime | None, sidecar_names: list[str] | None = None,
              kind: str = "video") -> Specs:
    """Facts from ffprobe (when the file could be read) and the release name."""
    info = info if info and not info.get("error") else {}
    parsed = parsed or {}
    name = Path(path).name
    s = Specs(path=path, size=size, first_seen=first_seen, kind=kind)
    h = info.get("height")
    if not h and parsed.get("resolution"):
        m = re.match(r"(\d{3,4})", str(parsed["resolution"]))
        h = int(m.group(1)) if m else None
    s.height = int(h) if h else None
    w = info.get("width")
    s.width = int(w) if w else None
    spaced = re.sub(r"[._]", " ", name)
    s.source = next(((sc, lb) for sc, lb, rx in _SOURCES if rx.search(spaced)), (0, ""))
    hdr = str(parsed.get("hdr") or "")
    if "DV" in hdr or _DV.search(spaced):
        s.hdr = (2, "Dolby Vision")
    elif hdr or _HDR.search(spaced):
        s.hdr = (1, "HDR")
    codec = info.get("video_codec") or parsed.get("video_codec")
    s.codec = _CODECS.get(str(codec).lower(), str(codec).lower()) if codec else None
    acodecs = [str(c).lower() for c in (info.get("audio_codecs") or []) if c]
    if not acodecs and parsed.get("audio_codec"):
        acodecs = [str(parsed["audio_codec"]).lower()]
    s.audio_codec = acodecs[0] if acodecs else None
    s.lossless = any(c in _LOSSLESS or c.startswith("pcm") or "truehd" in c or "dts-hd" in c
                     or "flac" in c for c in acodecs)
    s.channels = int(info.get("channels") or 0)
    s.audio_langs = [x for x in (_lang(a) for a in info.get("audio_langs") or []) if x]
    subs = [x for x in (_lang(a) for a in info.get("sub_langs") or []) if x]
    for sc in sidecar_names or []:  # "Film.en.srt" → eng
        parts = sc.split(".")
        if len(parts) >= 3:
            lg = _lang(parts[-2])
            if lg and lg not in subs and len(parts[-2]) in (2, 3):
                subs.append(lg)
    s.sub_langs = subs
    try:
        s.duration = float(info.get("duration")) if info.get("duration") else None
    except (TypeError, ValueError):
        s.duration = None
    s.proper = bool(_PROPER.search(spaced)) or bool((parsed.get("version") or 1) > 1)
    return s


def _value(s: Specs, crit: str, prefs: dict) -> tuple:
    if crit == "resolution":
        if s.kind == "image":
            return ((s.width or 0) * (s.height or 0),)
        return (s.height or 0,)
    if crit == "source":
        return (s.source[0],)
    if crit == "hdr":
        return (s.hdr[0],)
    if crit == "codec":
        return (1 if s.codec and s.codec == prefs.get("codec") else 0,)
    if crit == "audio":
        return (1 if s.lossless else 0, s.channels)
    if crit == "audio_language":
        return (1 if _lang(prefs.get("audio_language")) in s.audio_langs else 0,)
    if crit == "subtitle_language":
        return (1 if _lang(prefs.get("subtitle_language")) in s.sub_langs else 0,)
    if crit == "bitrate":
        return (s.bitrate,)
    if crit == "size":
        return (s.size,)
    if crit == "proper":
        return (1 if s.proper else 0,)
    return (0,)


def _describe(s: Specs, crit: str) -> str:
    if crit == "resolution":
        return _resolution(s) or ("unknown size" if s.kind == "image" else "unknown resolution")
    if crit == "source":
        return s.source[1] or "unknown source"
    if crit == "hdr":
        return s.hdr[1] or "no HDR"
    if crit == "codec":
        return s.codec or "unknown codec"
    if crit == "audio":
        ch = f" {s.channels} ch" if s.channels else ""
        return ("lossless" if s.lossless else (s.audio_codec or "unknown audio")) + ch
    if crit == "audio_language":
        return ", ".join(s.audio_langs) or "no audio language"
    if crit == "subtitle_language":
        return ", ".join(s.sub_langs) or "no subtitles"
    if crit == "bitrate":
        return f"{s.bitrate / 1e6:.1f} Mb/s" if s.bitrate else "unknown bitrate"
    if crit == "size":
        return _bytes(s.size)
    if crit == "proper":
        return "proper / repack" if s.proper else "original release"
    return ""


def _bytes(n: int) -> str:
    v = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if v < 1000 or unit == "TB":
            return f"{v:.0f} {unit}" if unit == "B" else f"{v:.1f} {unit}"
        v /= 1000
    return f"{n} B"


def criteria(cfg: dict | None, kind: str = "video") -> list[str]:
    order = [c for c in (cfg or {}).get("order") or DEFAULT_ORDER if c in LABELS and c != "proper"]
    if kind in KIND_CRITERIA:
        # Music and photos: only their own steps, and no proper / repack (a release word).
        keep = KIND_CRITERIA[kind]
        return [c for c in order if c in keep] or ["size"]
    if QUALITY_END in order:
        order.insert(order.index(QUALITY_END), "proper")
    else:
        order.append("proper")
    return order


def rank(specs: list[Specs], cfg: dict | None = None,
         kind: str = "video") -> list[tuple[Specs, list[str], str]]:
    """Best first. Returns (specs, facts, why) for each file."""
    cfg = cfg or {}
    order = criteria(cfg, kind)

    def key(s: Specs) -> tuple:
        k: tuple = ()
        for c in order:
            k += _value(s, c, cfg)
        seen = s.first_seen.timestamp() if s.first_seen else float("inf")
        return k + (-seen,)

    ordered = sorted(specs, key=key, reverse=True)
    out = []
    best = ordered[0]
    for i, s in enumerate(ordered):
        facts = [_describe(s, c) for c in order if c not in ("proper",) or s.proper]
        other = ordered[1] if i == 0 and len(ordered) > 1 else best
        why = "Same quality on every step; kept the copy that has been in the library longest."
        for c in order:
            a, b = _value(s, c, cfg), _value(other, c, cfg)
            if a != b:
                if i == 0:
                    why = f"Kept: better {LABELS[c]} ({_describe(s, c)} vs {_describe(other, c)})."
                else:
                    why = (f"Ranked below the keeper on {LABELS[c]} "
                           f"({_describe(s, c)} vs {_describe(other, c)}).")
                break
        else:
            if i > 0:
                why = "Same quality as the keeper; the keeper has been in the library longer."
        out.append((s, facts, why))
    return out
