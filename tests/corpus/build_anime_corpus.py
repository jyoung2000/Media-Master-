"""Build tests/corpus/anime.yaml from the real dataset sample (tests/fixtures/anime_datasets).

Run: python3 tests/corpus/build_anime_corpus.py  (stdlib only; rewrites anime.yaml)

The release names are generated here (typical fansub patterns). The expected identities
are NOT computed by mediamaster's code: they are read straight from the Anime-Lists XML
attributes and manami JSON fields of the real sample with this file's own small parser
(series = tmdbtv, season = tmdbseason, episode = n + tmdboffset; One Piece through its
TMDB range mappings). Cases whose answer needs the sequel walk or a season claim are
hand-written below from the same XML lines. So the corpus checks mediamaster against the
real mapping data, but the name patterns are still this build's own (self-consistency on
naming, not on identities).
"""

from __future__ import annotations

import json
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
SAMPLE = HERE.parent / "fixtures" / "anime_datasets"

PATTERNS = [
    ("[SubsPlease] {t} - {e:02d} (1080p) [{crc}].mkv", None),
    ("[Erai-raws] {t} - {e:02d} [1080p][Multiple Subtitle][{crc}].mkv", None),
    ("{t} - {e:02d} [1080p].mkv", "{t}"),
    ("[Judas] {t} - {e:03d} [1080p][HEVC x265 10bit][Multi-Subs].mkv", None),
    ("{t} - {e:02d} [BD 1080p] [{crc}].mkv", None),
]


def crc(*parts) -> str:
    h = 0
    for p in parts:
        for ch in str(p):
            h = (h * 131 + ord(ch)) & 0xFFFFFFFF
    return f"{h:08X}"


def load_entries() -> dict[int, dict]:
    out = {}
    for line in (SAMPLE / "anime-offline-database-sample.jsonl").read_text().splitlines()[1:]:
        d = json.loads(line)
        aid = next((int(s.rsplit("/", 1)[1]) for s in d["sources"] if "anidb.net/anime/" in s),
                   None)
        if aid:
            out[aid] = d
    return out


def load_xml() -> dict[int, dict]:
    xml = (SAMPLE / "anime-list-sample.xml").read_text()
    out = {}
    for m in re.finditer(r'<anime anidbid="(\d+)"([^>]*)>(.*?)</anime>', xml, re.S):
        attrs = dict(re.findall(r'(\w+)="([^"]*)"', m.group(2)))
        maps = [dict(re.findall(r'(\w+)="([^"]*)"', mm))
                for mm in re.findall(r"<mapping ([^>]*?)/?>", m.group(3))]
        out[int(m.group(1))] = {**attrs, "maps": maps, "body": m.group(3)}
    return out


def english_titles(d: dict, taken: set[str]) -> list[str]:
    out = []
    for s in d.get("synonyms", []):
        if (re.fullmatch(r"[A-Za-z][A-Za-z0-9 :'!-]{6,60}", s) and len(s.split()) >= 2
                and s.lower() not in taken and not re.search(r"\b(S\d|TV|OVA|Season|Part)\b", s)):
            out.append(s)
        if len(out) == 2:
            break
    return out


def main() -> None:
    entries, xml = load_entries(), load_xml()
    counts: dict[str, int] = {}
    for d in entries.values():
        for t in [d["title"], *d.get("synonyms", [])]:
            counts[t.lower()] = counts.get(t.lower(), 0) + 1
    shared = {t for t, n in counts.items() if n > 1}
    cases: list[dict] = []
    pi = 0
    for aid, d in sorted(entries.items()):
        x = xml.get(aid)
        if x is None or d["type"] not in ("TV", "MOVIE"):
            continue
        if d["type"] == "MOVIE":
            year = d["animeSeason"].get("year")
            for t in [d["title"], *english_titles(d, shared)][:2]:
                cases.append({"name": f"[Group] {t} ({year}) [BD 1080p].mkv",
                              "expect": f"local:anidb/{aid}", "well_named": True})
            continue
        season, off, series = x.get("tmdbseason"), x.get("tmdboffset") or "0", x.get("tmdbtv")
        own_maps = [m for m in x["maps"] if m.get("anidbseason") == "1" and "tmdbseason" in m]
        if not series or not season.isdigit() or season == "0" or own_maps:
            continue
        # Entries that are not the first of their series are named by their own title only.
        n_eps = d["episodes"]
        titles = [d["title"], *english_titles(d, shared)]
        if d["title"].lower() in shared:
            continue
        for t in titles:
            for e in sorted({1, max(1, n_eps // 2), n_eps}):
                pat, folder = PATTERNS[pi % len(PATTERNS)]
                pi += 1
                case = {"name": pat.format(t=t, e=e, crc=crc(aid, t, e)),
                        "expect": f"local:tmdb/tv/{series}", "season": int(season),
                        "episodes": [e + int(off)], "well_named": True}
                if folder:
                    case["folders"] = [folder.format(t=t)]
                cases.append(case)
    # One Piece (AniDB 69): TMDB counts it in seasons through range mappings.
    op = xml[69]
    for e in (1, 61, 62, 500, 1000, 1071):
        for m in op["maps"]:
            if m.get("anidbseason") == "1" and "tmdbseason" in m and m.get("start"):
                if int(m["start"]) <= e <= int(m.get("end") or 10**6):
                    cases.append({"name": f"[Judas] One Piece - {e:04d} [1080p][HEVC x265].mkv",
                                  "expect": "local:tmdb/tv/37854", "season": int(m["tmdbseason"]),
                                  "episodes": [e + int(m.get("offset") or 0)], "well_named": True})
                    break
    cases += HAND
    doc = {"_provenance": "names generated by build_anime_corpus.py; expected identities read "
                          "from the real dataset sample in tests/fixtures/anime_datasets "
                          "(see that README for source, licence and date)",
           "cases": cases}
    import yaml  # dev dependency

    (HERE / "anime.yaml").write_text(yaml.safe_dump(doc, sort_keys=False, allow_unicode=True))
    print(len(cases), "cases")


# Hand-written from the XML lines (comment = the attributes that decide the answer).
HAND = [
    # Sequel walk: 9541 has 25 episodes; 10944 is tmdb season 2 → episode 30 = S02E05.
    {"name": "[Group] Shingeki no Kyojin - 30 [1080p].mkv", "expect": "local:tmdb/tv/1429",
     "season": 2, "episodes": [5], "well_named": True},
    # 14444: tmdbseason="3" tmdboffset="12".
    {"name": "[Group] Shingeki no Kyojin Season 3 Part 2 - 01 [1080p].mkv",
     "expect": "local:tmdb/tv/1429", "season": 3, "episodes": [13], "well_named": True},
    # 16177: tmdbseason="4" tmdboffset="16".
    {"name": "[SubsPlease] Shingeki no Kyojin - The Final Season Part 2 - 05 (1080p) [AAAA0001].mkv",
     "expect": "local:tmdb/tv/1429", "season": 4, "episodes": [21], "well_named": True},
    # 17061 (Part 2): tmdbseason="1" tmdboffset="12"; walk from 16947 (12 eps).
    {"name": "[Group] Spy x Family - 15 [1080p].mkv", "expect": "local:tmdb/tv/120089",
     "season": 1, "episodes": [15], "well_named": True},
    # Season claim read through TVDB: 18086 is tvdb season 2 → tmdbseason="1" tmdboffset="11".
    {"name": "[SubsPlease] Oshi no Ko S2 - 05 (1080p) [ABCD1234].mkv",
     "expect": "local:tmdb/tv/203737", "season": 1, "episodes": [16], "well_named": True},
    # 14792: tvdb season 2, tmdbseason="1" tmdboffset="26".
    {"name": "[Group] Re Zero kara Hajimeru Isekai Seikatsu S2 - 05 [1080p].mkv",
     "expect": "local:tmdb/tv/65942", "season": 1, "episodes": [31], "well_named": True},
    # 10944: tvdb/tmdb season 2.
    {"name": "[Group] Shingeki no Kyojin S2 - 03 [1080p].mkv", "expect": "local:tmdb/tv/1429",
     "season": 2, "episodes": [3], "well_named": True},
    # Unmappable / ambiguous: designed to land in review.
    {"name": "[Group] Hunter x Hunter - 05 [720p].mkv", "expect": "review", "well_named": False},
    {"name": "[Group] Hunter x Hunter (2011) - 100 [720p].mkv", "expect": "review",
     "well_named": False},  # 8550: tmdbseason="a", no ranges
    {"name": "[Group] Naruto - 100 [DVD].mkv", "expect": "review",
     "well_named": False},  # 239: tmdbseason="a", TMDB has no ranges
    # 4880: tmdbseason="12" start="243" end="275" offset="-242".
    {"name": "[Group] Naruto Shippuuden - 250 [720p].mkv", "expect": "local:tmdb/tv/31910",
     "season": 12, "episodes": [8], "well_named": True},
    {"name": "[Group] Rizelmine - 13 [DVD].mkv", "expect": "review", "well_named": False},
    {"name": "[Group] Cowboy Bebop - 27 [DVD].mkv", "expect": "review", "well_named": False},
    {"name": "[Group] One Piece - 05 [480p].mkv", "expect": "local:tmdb/tv/37854", "season": 1,
     "episodes": [5], "well_named": True},
    {"name": "[Group] Kimi no Na wa. (2019) [BD 1080p].mkv", "expect": "review",
     "well_named": False},  # wrong year
    {"name": "[Group] Totally Made Up Anime - 01 [1080p] [DEADBEEF].mkv", "expect": "review",
     "well_named": False},
    {"name": "[Group] Some Anime - NCOP [1080p].mkv", "expect": "review", "well_named": False},
    {"name": "[Group] Sousou no Frieren - 40 [1080p].mkv", "expect": "review",
     "well_named": False},  # 28 episodes, no sequel in the mapping
]

if __name__ == "__main__":
    main()
