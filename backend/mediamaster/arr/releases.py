"""Filter interactive results. Never override a manager rejection or grab a season pack."""

from __future__ import annotations

import re

from fastapi import HTTPException

from mediamaster.arr.library import Item

# Common subtitle tags in release names. Other languages still match by full name.
CODES = {
    "english": "eng|en", "french": "fra|fre|fr", "spanish": "spa|esp|es",
    "german": "ger|deu|de", "japanese": "jpn|ja", "italian": "ita|it",
    "korean": "kor|ko", "chinese": "chi|zho|zh", "portuguese": "por|pt",
    "dutch": "dut|nld|nl", "arabic": "ara|ar", "russian": "rus|ru",
    "hindi": "hin|hi", "polish": "pol|pl", "turkish": "tur|tr",
}


def subtitle_label(release: dict, language: str) -> bool:
    lang = language.casefold()
    code = CODES.get(lang)
    name = f"(?:{re.escape(lang)}|{code})" if code else re.escape(lang)
    sub = r"(?:subs?|subtitles?|subbed)"
    tags = [release["title"], *(f.get("name") or "" for f in release.get("customFormats") or [])]
    pattern = rf"\b(?:{name}[\W_]*{sub}|{sub}[\W_]*{name})\b"
    return any(re.search(pattern, t.replace("_", " "), re.I) for t in tags)


def matches_target(item: Item, release: dict) -> bool:
    if item.key.startswith("m:"):
        return release.get("mappedMovieId") == item.remote_id
    if release.get("fullSeason") or release.get("mappedSeriesId") != int(item.key.split(":")[1]):
        return False
    mapped = release.get("mappedEpisodeInfo")
    if mapped:
        return [ep["id"] for ep in mapped] == [item.remote_id]
    # Older Sonarr versions expose the mapped numbers without episode objects.
    season, episode = item.code[1:].split("E")
    return (release.get("mappedSeasonNumber") == int(season)
            and release.get("mappedEpisodeNumbers") == [int(episode)])


def quality_map(profile: dict) -> dict:
    # The API returns lowest preference first. Qualities in a group rank equally.
    out = {}
    for rank, group in enumerate(profile["items"]):
        for quality in group.get("items") or [group]:
            out[quality["quality"]["id"]] = (rank, group["allowed"])
    return out


def score(resource: dict, profile: dict) -> int:
    weights = {f["format"]: f["score"] for f in profile.get("formatItems") or []}
    return sum(weights.get(f["id"], 0) for f in resource.get("customFormats") or [])


def candidates(item: Item, profile: dict, releases: list[dict], audio: str | None, subtitles: str | None):
    ranks = quality_map(profile)
    current_rank = None
    if item.state == "owned":
        quality = ((item.current or {}).get("quality") or {}).get("quality") or {}
        if quality.get("id") not in ranks:
            raise HTTPException(409, "Current quality is unknown. Refresh the file in the manager first.")
        current_rank = ranks[quality["id"]][0]
        minimum = score(item.current, profile) + max(1, profile.get("minUpgradeFormatScore", 1))

    results = []
    for release in releases:
        if not isinstance(release.get("title"), str) or not release["title"] or not matches_target(item, release):
            continue
        approved = (release.get("approved") is True and release.get("downloadAllowed") is True
                    and not release.get("rejected") and not release.get("temporarilyRejected")
                    and not release.get("rejections")
                    and isinstance(release.get("guid"), str) and release["guid"].strip()
                    and type(release.get("indexerId")) is int and release["indexerId"] > 0)
        if not approved and current_rank is None:
            continue
        quality = (release.get("quality") or {}).get("quality") or {}
        rank, allowed = ranks.get(quality.get("id"), (-1, False))
        value = score(release, profile)
        if allowed is not True or value < profile.get("minFormatScore", 0):
            continue
        if current_rank is not None and (rank < current_rank or (rank == current_rank and value < minimum)):
            continue
        languages = [lang["name"] for lang in release.get("languages") or [] if lang.get("name")]
        if (audio and audio not in languages) or (subtitles and not subtitle_label(release, subtitles)):
            continue
        # Fresh installations ship with upgrades off. Show the comparison, but never
        # issue a download credential for an unapproved or comparison-only result.
        allowed_to_grab = bool(approved and (current_rank is None or profile.get("upgradeAllowed")))
        info = {"title": release["title"], "quality": quality["name"], "size": release.get("size"),
                "indexer": release.get("indexer"), "languages": languages, "score": value,
                "requestable": allowed_to_grab}
        grab = {"guid": release["guid"], "indexerId": release["indexerId"]} if allowed_to_grab else None
        results.append((allowed_to_grab, rank, value, info, grab))
    results.sort(key=lambda r: r[:3], reverse=True)
    return [(info, grab) for _, _, _, info, grab in results[:30]]
