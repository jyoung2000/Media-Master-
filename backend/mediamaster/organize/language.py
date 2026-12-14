"""Languages of a file's tracks (SPEC §7).

ffprobe gives a language tag per audio and subtitle stream; external subtitles carry
theirs in the file name (`Movie.en.srt`, `Movie.eng.forced.srt`). Every code is
normalized to ISO 639-3 (the same codes the parser uses for name hints), so "en",
"eng", "English" and "ENG" are one language. Untagged / `und` tracks are counted, not
guessed (v1 does not guess; Phase 7 may add speech detection).
"""

from __future__ import annotations

import json
from pathlib import PurePosixPath

from sqlalchemy import select
from sqlalchemy.orm import Session

from mediamaster.models import MediaFile
from mediamaster.pipeline.media_types import SUBTITLE_EXTENSIONS

# ISO 639-1 → 639-3 for the languages media files actually carry.
_ALPHA2 = {
    "en": "eng", "ja": "jpn", "de": "deu", "fr": "fra", "es": "spa", "it": "ita", "pt": "por",
    "ru": "rus", "zh": "zho", "ko": "kor", "nl": "nld", "sv": "swe", "no": "nor", "nb": "nob",
    "nn": "nno", "da": "dan", "fi": "fin", "pl": "pol", "cs": "ces", "sk": "slk", "hu": "hun",
    "ro": "ron", "bg": "bul", "el": "ell", "tr": "tur", "ar": "ara", "he": "heb", "hi": "hin",
    "th": "tha", "vi": "vie", "id": "ind", "ms": "msa", "uk": "ukr", "hr": "hrv", "sr": "srp",
    "sl": "slv", "et": "est", "lv": "lav", "lt": "lit", "fa": "fas", "ta": "tam", "te": "tel",
    "is": "isl", "ca": "cat", "eu": "eus", "gl": "glg", "tl": "tgl", "bn": "ben", "ur": "urd",
}  # fmt: skip
# ISO 639-2/B (what Matroska often stores) → 639-3.
_ALPHA3B = {
    "ger": "deu", "fre": "fra", "chi": "zho", "dut": "nld", "cze": "ces", "gre": "ell",
    "per": "fas", "rum": "ron", "slo": "slk", "alb": "sqi", "arm": "hye", "baq": "eus",
    "bur": "mya", "geo": "kat", "ice": "isl", "mac": "mkd", "mao": "mri", "may": "msa",
    "tib": "bod", "wel": "cym",
}  # fmt: skip
_NAMES = {
    "english": "eng", "japanese": "jpn", "german": "deu", "deutsch": "deu", "french": "fra",
    "spanish": "spa", "italian": "ita", "portuguese": "por", "russian": "rus", "chinese": "zho",
    "korean": "kor", "dutch": "nld", "swedish": "swe", "norwegian": "nor", "danish": "dan",
    "finnish": "fin", "polish": "pol", "czech": "ces", "hungarian": "hun", "turkish": "tur",
    "arabic": "ara", "hebrew": "heb", "hindi": "hin", "greek": "ell", "ukrainian": "ukr",
}  # fmt: skip
KNOWN3 = set(_ALPHA2.values()) | set(_ALPHA3B.values())
UNDETERMINED = {"und", "unk", "mis", "zxx", ""}
# Words after the stem of an external subtitle that are flags, not languages.
SUB_FLAGS = {"forced", "sdh", "cc", "hi", "default", "full", "signs", "songs"}


def normalize(code: str | None) -> str | None:
    """Any common spelling → ISO 639-3, or None when unknown / undetermined."""
    if not code:
        return None
    c = str(code).strip().lower().replace("_", "-").split("-")[0]
    if c in UNDETERMINED:
        return None
    if len(c) == 2:
        return _ALPHA2.get(c)
    if len(c) == 3:
        return _ALPHA3B.get(c, c)
    return _NAMES.get(c)


def normalize_list(codes: list[str] | None) -> list[str]:
    out: list[str] = []
    for c in codes or []:
        n = normalize(c)
        if n and n not in out:
            out.append(n)
    return out


def external_sub_language(name: str, video_stem: str | None = None) -> tuple[str | None, set[str]]:
    """`Movie.eng.forced.srt` → ("eng", {"forced"}). The language is the last dotted word
    after the video's stem that reads as a language; flags are kept."""
    p = PurePosixPath(name)
    if p.suffix.lower() not in SUBTITLE_EXTENSIONS:
        return None, set()
    stem = p.name[: -len(p.suffix)]
    if video_stem and stem.startswith(video_stem):
        stem = stem[len(video_stem):]
    words = [w for w in stem.replace("-", ".").replace("_", ".").split(".") if w]
    flags = {w.lower() for w in words if w.lower() in SUB_FLAGS}
    for w in reversed(words):
        lw = w.lower()
        if lw in SUB_FLAGS:
            continue
        code = None
        if len(lw) == 2 or lw in _NAMES or (len(lw) == 3 and (lw in KNOWN3 or lw in _ALPHA3B)):
            code = normalize(lw)
        if code:
            return code, flags
        if video_stem:  # only words after the stem count; the first non-language word ends it
            break
    return None, flags


def file_languages(db: Session, m: MediaFile, media: dict | None = None, *,
                   sidecars: list[str] | None = None) -> dict:
    """Audio and subtitle languages of one video, from ffprobe plus external subtitles.

    Returns {"audio": [...], "subs": [...], "audio_untagged": n, "sub_untagged": n,
    "probed": bool, "primary": ...}. "primary" is the first audio track's language, or None
    when that track has no tag (later tracks never stand in for it).
    """
    if media is None:
        media = json.loads(m.media_info) if m.media_info else {}
    probed = bool(media) and "error" not in media
    audio = normalize_list(media.get("audio_langs"))
    subs = normalize_list(media.get("sub_langs"))
    sub_untagged = int(media.get("sub_untagged") or 0)
    stem = PurePosixPath(m.path).stem
    if sidecars is None:
        sidecars = list(db.scalars(select(MediaFile.path).where(MediaFile.parent_id == m.id,
                                                                 MediaFile.role == "sidecar",
                                                                 MediaFile.gone_at.is_(None))))
    for s in sidecars:
        name = PurePosixPath(s).name
        if PurePosixPath(name).suffix.lower() not in SUBTITLE_EXTENSIONS:
            continue
        code, _flags = external_sub_language(name, stem if name.startswith(stem) else None)
        if code is None:
            sub_untagged += 1
        elif code not in subs:
            subs.append(code)
    # Summaries cached before the review fix have no "audio_primary": unknown, not guessed.
    primary = normalize(media.get("audio_primary")) if probed else None
    return {"audio": audio, "subs": subs, "primary": primary,
            "audio_untagged": int(media.get("audio_untagged") or 0),
            "sub_untagged": sub_untagged, "probed": probed}
