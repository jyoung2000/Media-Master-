"""File type tables shared by discovery and parsing."""

import os
import re

VIDEO_EXTENSIONS = frozenset(
    {
        ".mkv", ".mp4", ".m4v", ".avi", ".mov", ".wmv", ".mpg", ".mpeg", ".ts", ".m2ts",
        ".webm", ".flv", ".ogm", ".divx", ".vob", ".3gp", ".rmvb",
    }
)  # fmt: skip

# Music and photos (SPEC §8.1): duplicate detection covers these as well as video. Several
# photo types are also sidecar types (a poster next to a film); only a standalone file with
# no video of its own is treated as a photo, never a film's artwork.
AUDIO_EXTENSIONS = frozenset(
    {
        ".mp3", ".flac", ".m4a", ".m4b", ".aac", ".ogg", ".oga", ".opus", ".wav", ".wma",
        ".aiff", ".aif", ".ape", ".alac", ".mka", ".dsf", ".dff", ".wv", ".mpc", ".ra",
    }
)  # fmt: skip
PHOTO_EXTENSIONS = frozenset(
    {
        ".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".tif", ".tiff", ".heic", ".heif",
        ".avif", ".jxl", ".cr2", ".cr3", ".nef", ".arw", ".dng", ".orf", ".rw2", ".raf",
    }
)  # fmt: skip

SUBTITLE_EXTENSIONS = frozenset({".srt", ".ass", ".ssa", ".sub", ".idx", ".sup", ".vtt", ".smi"})
SIDECAR_EXTENSIONS = SUBTITLE_EXTENSIONS | frozenset(
    {".nfo", ".jpg", ".jpeg", ".png", ".tbn", ".txt", ".xml", ".edl", ".chapters"}
)
DISC_IMAGE_EXTENSIONS = frozenset({".iso", ".img", ".bin", ".nrg"})
DISC_FOLDER_MARKERS = frozenset({"video_ts", "bdmv", "hvdvd_ts"})


def media_kind(path: str) -> str | None:
    """"video", "audio" or "image" from the file's extension; None for anything else.

    Video wins over the other tables (".img" is a disc image, never a photo), so a file is
    only ever one kind.
    """
    ext = os.path.splitext(str(path))[1].lower()
    if ext in VIDEO_EXTENSIONS or ext in DISC_IMAGE_EXTENSIONS:
        return "video"
    if ext in AUDIO_EXTENSIONS:
        return "audio"
    if ext in PHOTO_EXTENSIONS:
        return "image"
    return None


# Default ignore patterns for watch rules (SPEC §4.1): matched against the
# stem and against folder names, case-insensitive, whole word.
DEFAULT_IGNORE_PATTERNS = ("sample", "trailer", "extras", "featurettes")

# Extras words count only where release names put them: at the end of the
# stem ("Movie.2010-sample", "Movie (2010) - Trailer"), at the start followed
# by a separator ("sample-movie.2010"), or as a whole folder name. A title
# word such as "Trailer Park Boys" or "Extra Ordinary" must not match.
_EXTRA_WORDS = (
    r"sample|trailer|teaser|featurettes?|extras|behind[ ._-]the[ ._-]scenes|"
    r"deleted[ ._-]scenes?|bloopers|making[ ._-]of|ncop\d*|nced\d*"
)
_EXTRA_RE = re.compile(
    rf"(?:^(?:{_EXTRA_WORDS})(?:$|-)|[ ._-](?:{_EXTRA_WORDS})\d*$|-\s*(?:{_EXTRA_WORDS})\b)",
    re.IGNORECASE,
)


def is_extra_name(name: str) -> bool:
    """True for samples, trailers and other extras (never the main feature)."""
    return bool(_EXTRA_RE.search(name.strip()))


# Plain-words reason for a sample, trailer or extra that is left alone (UI_SPEC §5; audit M8).
EXTRA_REASON = "This looks like a sample or an extra, so it was left alone."
