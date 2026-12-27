"""Title normalization and similarity (SPEC §4.8 "Title normalization").

Pure functions, no I/O. Similarity is a token-set ratio built on difflib, so no extra
dependency is needed (SPEC §3.1 dependency budget).
"""

from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher
from functools import lru_cache

_ROMAN = {
    "i": "1", "ii": "2", "iii": "3", "iv": "4", "v": "5", "vi": "6", "vii": "7",
    "viii": "8", "ix": "9", "x": "10", "xi": "11", "xii": "12", "xiii": "13",
}  # fmt: skip
_ARTICLES = ("the", "a", "an")
_TAGS = re.compile(
    r"\b(1080p|2160p|720p|480p|4k|uhd|bluray|blu ray|web ?dl|webrip|hdtv|x264|x265|h ?264|"
    r"h ?265|hevc|remux|proper|repack|extended|unrated|director'?s cut)\b"
)
_SEASON_WORDS = re.compile(
    r"\b(?:(\d+)(?:st|nd|rd|th) season|season (\d+)|part (\d+)|cour (\d+))\b"
)


def fold(text: str) -> str:
    """Case and diacritic folding."""
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    return text.casefold()


@lru_cache(maxsize=8192)
def normalize_title(title: str | None, *, season_words: bool = False) -> str:
    """Folded, punctuation-free, `&`→and, roman numerals→digits, tags stripped,
    trailing article moved back ("Office, The" → "the office")."""
    if not title:
        return ""
    t = fold(title)
    # "Office, The" / "Office, The (US)"
    m = re.match(r"^(.*?),\s*(the|a|an)\b(.*)$", t)
    if m:
        t = f"{m.group(2)} {m.group(1)}{m.group(3)}"
    t = t.replace("&", " and ").replace("+", " and ")
    t = t.replace("'", "").replace("’", "")
    t = re.sub(r"[^\w\s]", " ", t)
    t = t.replace("_", " ")
    t = _TAGS.sub(" ", t)
    if season_words:
        t = _SEASON_WORDS.sub(lambda mm: next(g for g in mm.groups() if g), t)
    words = [_ROMAN.get(w, w) for w in t.split()]
    return " ".join(words)


def movie_subtitle(value: str | None) -> str | None:
    # Folder hints such as "Alien (1979) SD" also populate alternative_title.
    if not value or value.strip().casefold() in {"sd", "hd", "fhd", "uhd", "4k", "8k", "720p", "1080p", "2160p"}:
        return None
    return value.strip()


def key_title(title: str | None) -> str:
    """Grouping key: normalized and without a leading article."""
    words = normalize_title(title).split()
    if len(words) > 1 and words[0] in _ARTICLES:
        words = words[1:]
    return " ".join(words)


def _ratio(a: str, b: str) -> float:
    if not a and not b:
        return 1.0
    return SequenceMatcher(None, a, b, autojunk=False).ratio()


def token_set_ratio(a: str, b: str) -> float:
    """0..1, the classic token-set ratio: compares the shared tokens with each side."""
    ta, tb = set(a.split()), set(b.split())
    if not ta or not tb:
        return 0.0
    inter = " ".join(sorted(ta & tb))
    da = " ".join(sorted(ta - tb))
    db = " ".join(sorted(tb - ta))
    sa = f"{inter} {da}".strip()
    sb = f"{inter} {db}".strip()
    best = max(_ratio(sa, sb), _ratio(inter, sa) if inter else 0.0, _ratio(inter, sb) if inter else 0.0)
    # A bare subset ("matrix" vs "the matrix reloaded") must not score as a full match:
    # weight the subset ratios by how much of the longer side they cover.
    full = _ratio(" ".join(sorted(ta)), " ".join(sorted(tb)))
    cover = len(ta & tb) / max(len(ta), len(tb))
    return max(full, min(best, 0.5 + 0.5 * cover))


def similarity(query: str | None, titles: list[str | None]) -> float:
    """Best similarity of a parsed title against every known title of a candidate."""
    q = key_title(query)
    if not q:
        return 0.0
    best = 0.0
    for t in titles:
        k = key_title(t)
        if not k:
            continue
        if k == q:
            return 1.0
        best = max(best, token_set_ratio(q, k))
    return best
