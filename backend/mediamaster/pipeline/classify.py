"""Category classification (SPEC §4.3). First rule that fires wins.

1. Watch-rule hint other than ``auto``.
2. Anime score >= threshold.
3. Season or episode present -> ``tv``.
4. Otherwise ``movie``.

The local anime title index (SPEC §5.5) is passed in as ``title_index``; without it
``title_index`` is ``None`` and that signal contributes nothing.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from mediamaster.pipeline.parse import ParsedName

CATEGORIES = ("movie", "tv", "anime")
HINTS = ("auto", *CATEGORIES)

# Signal weights. No single release-name signal reaches the threshold on its
# own: a leading [Group] tag is also used by some western releases, and
# absolute numbering is also used by daily or long-running TV. Two signals,
# or a title-index hit plus one signal, are needed (wrong sort < question).
W_GROUP_TAG = 40
W_CRC32 = 35
W_ABSOLUTE = 30
W_TITLE_INDEX = 50
DEFAULT_ANIME_THRESHOLD = 60


@dataclass
class Classification:
    category: str
    rule: str  # "hint", "anime_score", "episode", "default"
    anime_score: int
    signals: list[str] = field(default_factory=list)


def anime_score(p: ParsedName, title_index: Callable[[str], bool] | None = None) -> tuple[int, list[str]]:
    score, signals = 0, []
    if p.leading_group_tag:
        score += W_GROUP_TAG
        signals.append("group_tag")
    if p.crc32:
        score += W_CRC32
        signals.append("crc32")
    if p.absolute_episode is not None and p.season is None:
        score += W_ABSOLUTE
        signals.append("absolute_number")
    if title_index is not None and p.title and title_index(p.title):
        score += W_TITLE_INDEX
        signals.append("title_index")
    return score, signals


def classify(
    p: ParsedName,
    hint: str = "auto",
    threshold: int = DEFAULT_ANIME_THRESHOLD,
    title_index: Callable[[str], bool] | None = None,
) -> Classification:
    if hint not in HINTS:
        raise ValueError(f"unknown category hint: {hint!r}")
    score, signals = anime_score(p, title_index)
    if hint != "auto":
        return Classification(hint, "hint", score, signals)
    if score >= threshold:
        return Classification("anime", "anime_score", score, signals)
    if p.season is not None or p.episodes or p.air_date is not None:
        return Classification("tv", "episode", score, signals)
    return Classification("movie", "default", score, signals)
