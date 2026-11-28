#!/usr/bin/env python3
"""Build the accuracy corpus (SPEC §4.8 "Proof", §14) and the synthetic catalogue it is
judged against. Deterministic; rerun after editing the title lists:

    python tests/corpus/build_corpus.py

Writes tests/corpus/catalogue.json, movies.yaml, tv.yaml and junk.yaml. Names only, no
media. Titles and years are real; IDs other than a few well-known TMDB ones, episode
counts and episode titles are made up (synthetic, not live-verified).

Each case: name (+ folders), the expected identity (`tmdb:movie/<id>` / `tmdb:tv/<id>` with
season and episodes) or `review` when no tool could know (junk, a remade title without a
year, an episode that does not exist), and `well_named` (title + year, or a series name with
SxxEyy, that a careful person would sort without asking).
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent

# (id, title, year, extra) — extra: original, alt, imdb, runtime
MOVIES = [
    (603, "The Matrix", 1999, {"imdb": "tt0133093", "runtime": 136, "popularity": 80}),
    (604, "The Matrix Reloaded", 2003, {"runtime": 138}),
    (605, "The Matrix Revolutions", 2003, {"runtime": 129}),
    (624860, "The Matrix Resurrections", 2021, {}),
    (27205, "Inception", 2010, {"imdb": "tt1375666", "runtime": 148, "popularity": 90}),
    (78, "Blade Runner", 1982, {"runtime": 117}),
    (335984, "Blade Runner 2049", 2017, {"runtime": 164}),
    (910001, "Movie Name", 2010, {}),
    (1678, "Godzilla", 1954, {}),
    (929, "Godzilla", 1998, {}),
    (124905, "Godzilla", 2014, {"popularity": 50}),
    (940721, "Godzilla Minus One", 2023, {}),
    (841, "Dune", 1984, {}),
    (438631, "Dune", 2021, {"popularity": 70}),
    (693134, "Dune: Part Two", 2024, {"popularity": 95}),
    (910002, "Some Film", 2015, {}),
    (194, "Amélie", 2001, {"original": "Le Fabuleux Destin d'Amélie Poulain"}),
    (910003, "Real Movie", 2020, {}),
    (910004, "Real Film", 2021, {}),
    (101, "Léon: The Professional", 1994, {"original": "Léon", "alt": ["The Professional"]}),
    (348, "Alien", 1979, {}),
    (679, "Aliens", 1986, {}),
    (8077, "Alien³", 1992, {"alt": ["Alien 3"]}),
    (1366, "Rocky", 1976, {}),
    (1367, "Rocky II", 1979, {}),
    (1371, "Rocky III", 1982, {}),
    (1374, "Rocky IV", 1985, {}),
    (11, "Star Wars", 1977, {"alt": ["Star Wars: Episode IV - A New Hope"]}),
    (1891, "The Empire Strikes Back", 1980, {}),
    (620, "Ghostbusters", 1984, {}),
    (43074, "Ghostbusters", 2016, {}),
    (425909, "Ghostbusters: Afterlife", 2021, {}),
    (5548, "RoboCop", 1987, {}),
    (97020, "RoboCop", 2014, {}),
    (861, "Total Recall", 1990, {}),
    (64635, "Total Recall", 2012, {}),
    (1091, "The Thing", 1982, {}),
    (60935, "The Thing", 2011, {}),
    (13804, "Fast & Furious", 2009, {}),
    (51497, "Fast Five", 2011, {}),
    (9799, "The Fast and the Furious", 2001, {}),
    (584, "2 Fast 2 Furious", 2003, {}),
    (807, "Se7en", 1995, {"alt": ["Seven"]}),
    (10681, "WALL·E", 2008, {"alt": ["WALL-E"]}),
    (557, "Spider-Man", 2002, {}),
    (558, "Spider-Man 2", 2004, {}),
    (634649, "Spider-Man: No Way Home", 2021, {}),
    (120, "The Lord of the Rings: The Fellowship of the Ring", 2001, {}),
    (121, "The Lord of the Rings: The Two Towers", 2002, {}),
    (122, "The Lord of the Rings: The Return of the King", 2003, {}),
    (12444, "Harry Potter and the Deathly Hallows: Part 1", 2010, {}),
    (12445, "Harry Potter and the Deathly Hallows: Part 2", 2011, {}),
    (954, "Mission: Impossible", 1996, {}),
    (575264, "Mission: Impossible - Dead Reckoning Part One", 2023, {}),
    (872585, "Oppenheimer", 2023, {}),
    (346698, "Barbie", 2023, {}),
    (496243, "Parasite", 2019, {"original": "기생충"}),
    (129, "Spirited Away", 2001, {"original": "千と千尋の神隠し", "alt": ["Sen to Chihiro no Kamikakushi"]}),
    (680, "Pulp Fiction", 1994, {}),
    (238, "The Godfather", 1972, {}),
    (240, "The Godfather Part II", 1974, {}),
    (949, "Heat", 1995, {}),
    (33542, "Heat", 1986, {}),
    (36557, "Casino Royale", 2006, {}),
    (12208, "Casino Royale", 1967, {}),
    (744, "Top Gun", 1986, {}),
    (361743, "Top Gun: Maverick", 2022, {}),
    (578, "Jaws", 1975, {}),
    (579, "Jaws 2", 1978, {}),
    (105, "Back to the Future", 1985, {}),
    (165, "Back to the Future Part II", 1989, {}),
    (157336, "Interstellar", 2014, {}),
    (49047, "Gravity", 2013, {}),
    (329865, "Arrival", 2016, {}),
    (152601, "Her", 2013, {}),
    (14160, "Up", 2009, {}),
    (354912, "Coco", 2017, {}),
    (508442, "Soul", 2020, {}),
    (577922, "Tenet", 2020, {}),
    (77, "Memento", 2000, {}),
    (1124, "The Prestige", 2006, {}),
    (475557, "Joker", 2019, {}),
    (889737, "Joker: Folie à Deux", 2024, {}),
    (346364, "It", 2017, {}),
    (948, "Halloween", 1978, {}),
    (2082, "Halloween", 2007, {}),
    (424139, "Halloween", 2018, {}),
    (4232, "Scream", 1996, {}),
    (646385, "Scream", 2022, {}),
    (9587, "Little Women", 1994, {}),
    (331482, "Little Women", 2019, {}),
    (332562, "A Star Is Born", 2018, {}),
    (23642, "A Star Is Born", 1976, {}),
    (414906, "The Batman", 2022, {}),
    (268, "Batman", 1989, {}),
    (272, "Batman Begins", 2005, {}),
    (155, "The Dark Knight", 2008, {}),
    (76341, "Mad Max: Fury Road", 2015, {}),
    (9659, "Mad Max", 1979, {}),
    (545611, "Everything Everywhere All at Once", 2022, {}),
    (120467, "The Grand Budapest Hotel", 2014, {}),
    (6977, "No Country for Old Men", 2007, {}),
    (7345, "There Will Be Blood", 2007, {}),
    (146, "Crouching Tiger, Hidden Dragon", 2000, {"original": "卧虎藏龙"}),
    (1417, "Pan's Labyrinth", 2006, {"original": "El laberinto del fauno"}),
    (598, "City of God", 2002, {"original": "Cidade de Deus"}),
    (8587, "The Lion King", 1994, {}),
    (420818, "The Lion King", 2019, {}),
    (812, "Aladdin", 1992, {}),
    (420817, "Aladdin", 2019, {}),
    (10020, "Beauty and the Beast", 1991, {}),
    (321612, "Beauty and the Beast", 2017, {}),
    (374720, "Dunkirk", 2017, {}),
    (530915, "1917", 2019, {}),
    (8065, "21", 2008, {}),
    (1271, "300", 2006, {}),
    (12244, "9", 2009, {}),
    (8681, "Taken", 2008, {}),
    (82675, "Taken 2", 2012, {}),
    (19995, "Avatar", 2009, {}),
    (76600, "Avatar: The Way of Water", 2022, {}),
]

# (id, title, year, seasons, extra)
SERIES = [
    (1396, "Breaking Bad", 2008, {0: 2, 1: 7, 2: 13, 3: 13, 4: 13, 5: 16},
     {"imdb": "tt0903747", "tvdb": 81189, "tvmaze": 169, "popularity": 90,
      "titles": {"1x1": "Pilot", "1x2": "Cat's in the Bag"}}),
    (60059, "Better Call Saul", 2015, {1: 10, 2: 10, 3: 10, 4: 10, 5: 10, 6: 13},
     {"tvdb": 273181, "tvmaze": 618}),
    (910101, "Show Name", 2019, {0: 1, 1: 10},
     {"tvdb": 990101, "tvmaze": 990101, "titles": {"1x1": "Pilot", "1x2": "Second", "0x1": "Special"}}),
    (910102, "Show Name: The Return", 2023, {1: 8}, {"tvmaze": 990102}),
    (2224, "The Daily Show", 1996, {30: 150, 31: 330},
     {"tvdb": 71256, "tvmaze": 249, "daily_from": "2026-01-05", "ended": False}),
    (2316, "The Office", 2005, {1: 6, 2: 22, 3: 25, 4: 19, 5: 28, 6: 26, 7: 26, 8: 24, 9: 25},
     {"countries": ["US"], "alt": ["The Office (US)", "The Office US"], "tvdb": 73244, "tvmaze": 526,
      "popularity": 60, "titles": {"1x1": "Pilot"}}),
    (2996, "The Office", 2001, {0: 2, 1: 6, 2: 6},
     {"countries": ["GB"], "alt": ["The Office (UK)", "The Office UK"], "tvdb": 78107, "tvmaze": 1033}),
    (910103, "Trailer Park Boys", 2001, {1: 6, 2: 7, 3: 8}, {"countries": ["CA"], "tvmaze": 990103}),
    (910104, "Long Show", 2000, {**{s: 10 for s in range(1, 20)}, 20: 160}, {"tvmaze": 990104}),
    (910105, "Real Show", 2020, {1: 8}, {"tvmaze": 990105}),
    (121, "Doctor Who", 1963, {s: 10 for s in range(1, 27)}, {"countries": ["GB"], "tvdb": 76107}),
    (57243, "Doctor Who", 2005, {s: 13 for s in range(1, 14)}, {"countries": ["GB"], "tvdb": 78804,
                                                                "tvmaze": 210}),
    (501, "Battlestar Galactica", 1978, {1: 24}, {"tvdb": 71173}),
    (1972, "Battlestar Galactica", 2004, {1: 13, 2: 20, 3: 20, 4: 20}, {"tvdb": 73545, "tvmaze": 166}),
    (1438, "House of Cards", 1990, {1: 4}, {"countries": ["GB"], "tvdb": 79451}),
    (1425, "House of Cards", 2013, {s: 13 for s in range(1, 6)} | {6: 8},
     {"countries": ["US"], "tvdb": 262980, "tvmaze": 175}),
    (34307, "Shameless", 2011, {s: 12 for s in range(1, 12)}, {"countries": ["US"], "tvdb": 161511,
                                                               "tvmaze": 150}),
    (2000, "Shameless", 2004, {s: 14 for s in range(1, 12)}, {"countries": ["GB"], "tvdb": 75928}),
    (1399, "Game of Thrones", 2011, {1: 10, 2: 10, 3: 10, 4: 10, 5: 10, 6: 10, 7: 7, 8: 6},
     {"tvdb": 121361, "tvmaze": 82, "popularity": 95}),
    (1438001, "The Wire", 2002, {1: 13, 2: 12, 3: 12, 4: 13, 5: 10}, {"tvdb": 79126, "tvmaze": 179}),
    (1668, "Friends", 1994, {s: 24 for s in range(1, 11)}, {"tvdb": 79168, "tvmaze": 431}),
    (1400, "Seinfeld", 1989, {s: 22 for s in range(1, 10)}, {"tvdb": 79169, "tvmaze": 530}),
    (456, "The Simpsons", 1989, {s: 22 for s in range(1, 37)}, {"tvdb": 71663, "tvmaze": 83, "ended": False}),
    (66732, "Stranger Things", 2016, {1: 8, 2: 9, 3: 8, 4: 9, 5: 8}, {"tvdb": 305288, "tvmaze": 2993}),
    (65494, "The Crown", 2016, {s: 10 for s in range(1, 7)}, {"countries": ["GB"], "tvmaze": 1680}),
    (19885, "Sherlock", 2010, {0: 1, 1: 3, 2: 3, 3: 3, 4: 3}, {"countries": ["GB"], "tvdb": 176941,
                                                             "tvmaze": 335}),
    (60622, "Fargo", 2014, {1: 10, 2: 10, 3: 10, 4: 11, 5: 10}, {"tvmaze": 1545}),
    (63247, "Westworld", 2016, {1: 10, 2: 10, 3: 8, 4: 8}, {"tvmaze": 1371}),
    (4607, "Lost", 2004, {1: 25, 2: 24, 3: 23, 4: 14, 5: 17, 6: 18}, {"tvdb": 73739, "tvmaze": 123}),
    (70523, "Dark", 2017, {1: 10, 2: 8, 3: 8}, {"countries": ["DE"], "tvmaze": 17861}),
    (71446, "Money Heist", 2017, {1: 15, 2: 9, 3: 8, 4: 8, 5: 10},
     {"countries": ["ES"], "original": "La casa de papel", "tvmaze": 27436}),
    (87108, "Chernobyl", 2019, {1: 5}, {"tvmaze": 30770}),
    (76331, "Succession", 2018, {1: 10, 2: 10, 3: 9, 4: 10}, {"tvmaze": 26476}),
    (100088, "The Last of Us", 2023, {1: 9, 2: 7}, {"tvmaze": 46562, "ended": False}),
    (97546, "Ted Lasso", 2020, {1: 10, 2: 12, 3: 12}, {"tvmaze": 44458}),
    (95396, "Severance", 2022, {1: 9, 2: 10}, {"tvmaze": 44933, "ended": False}),
    (82856, "The Mandalorian", 2019, {1: 8, 2: 8, 3: 8}, {"tvmaze": 38963}),
    (1973, "24", 2001, {s: 24 for s in range(1, 9)}, {"tvdb": 76290, "tvmaze": 167}),
    (62560, "Mr. Robot", 2015, {1: 10, 2: 12, 3: 10, 4: 13}, {"tvmaze": 1871}),
    (1416, "Grey's Anatomy", 2005, {s: 20 for s in range(1, 22)}, {"tvmaze": 67, "ended": False}),
    (549, "Law & Order", 1990, {s: 22 for s in range(1, 21)}, {"tvmaze": 1212}),
    (2734, "Law & Order: Special Victims Unit", 1999, {s: 22 for s in range(1, 26)}, {"tvmaze": 7}),
    (1431, "CSI: Crime Scene Investigation", 2000, {s: 23 for s in range(1, 16)}, {"tvmaze": 133}),
    (1871, "Top Gear", 2002, {s: 8 for s in range(1, 23)}, {"countries": ["GB"], "tvmaze": 1286}),
    (14658, "Survivor", 2000, {s: 14 for s in range(1, 46)}, {"tvmaze": 1199, "ended": False}),
]

RES = ["1080p.BluRay.x264-GRP", "720p.WEB-DL.DD5.1.H264-FGT", "2160p.UHD.BluRay.x265-TERMiNAL",
       "720p.HDTV.x264-KILLERS", "1080p.WEB.h264-EDITH"]


def scene(title: str) -> str:
    t = title.replace(": ", " ").replace(" - ", " ").replace("&", "and")
    t = re.sub(r"[^\w\s.·'-]", "", t).replace("'", "")
    return re.sub(r"\s+", ".", t.strip())


def plain(title: str) -> str:
    return title.replace(": ", " - ").replace(":", "")


def ident_movie(mid: int) -> str:
    return f"tmdb:movie/{mid}"


def build() -> dict:
    movies = []
    for mid, title, year, extra in MOVIES:
        movies.append({"id": mid, "title": title, "year": year, **extra})
    series = []
    for sid, title, year, seasons, extra in SERIES:
        series.append({"id": sid, "title": title, "year": year,
                       "seasons": {str(k): v for k, v in seasons.items()}, **extra})
    return {"_provenance": "synthetic, not live-verified: real titles and years; IDs, episode "
                           "counts and episode titles made up", "movies": movies, "series": series}


def fold(t: str) -> str:
    import unicodedata

    t = unicodedata.normalize("NFKD", t)
    t = "".join(c for c in t if not unicodedata.combining(c)).lower()
    return " ".join(re.split(r"[^a-z0-9]+", t)).strip()


def movie_cases() -> list[dict]:
    out = []
    by_title: dict[str, list] = {}
    for mid, title, year, extra in MOVIES:
        by_title.setdefault(fold(title), []).append((mid, year))
    for i, (mid, title, year, extra) in enumerate(MOVIES):
        ex = ident_movie(mid)
        res = RES[i % len(RES)]
        out.append({"name": f"{scene(title)}.{year}.{res}.mkv", "expect": ex, "well_named": True})
        out.append({"name": f"{plain(title)} ({year}).mkv", "folders": [f"{plain(title)} ({year})"],
                    "expect": ex, "well_named": True})
        out.append({"name": f"{scene(title).lower()}.{year}.720p.web.h264-grp.mkv", "expect": ex,
                    "well_named": True})
        if i % 2 == 0:
            abbr = "".join(w[0] for w in re.findall(r"\w+", title.lower()))[:4] or "x"
            out.append({"name": f"{abbr}-1080p.mkv", "folders": [f"{scene(title)}.{year}.REPACK.{res}"],
                        "expect": ex, "well_named": True})
        # No year: fine for a unique title, a question for a remade one.
        unique = len(by_title[fold(title)]) == 1
        if i % 3 == 0:
            out.append({"name": f"{scene(title)}.1080p.WEB-DL.mkv",
                        "expect": ex if unique else "review", "well_named": False})
    return out


def _ep_title(s: dict, season: int, ep: int) -> str:
    return (s.get("titles") or {}).get(f"{season}x{ep}", f"Episode {ep}")


def tv_cases() -> list[dict]:
    out = []
    names: dict[str, int] = {}
    for _sid, title, *_ in SERIES:
        names[fold(title)] = names.get(fold(title), 0) + 1
    for i, (sid, title, year, seasons, extra) in enumerate(SERIES):
        if "daily_from" in extra:
            continue
        regular = sorted(k for k in seasons if k > 0)
        season = regular[min(1, len(regular) - 1)]
        ep = min(3, seasons[season])
        ex = f"tmdb:tv/{sid}"
        unique = names[fold(title)] == 1
        noyear = ex if unique else "review"
        s = {"titles": extra.get("titles", {})}
        et = _ep_title(s, season, ep)
        res = RES[i % len(RES)]
        out += [
            {"name": f"{scene(title)}.S{season:02d}E{ep:02d}.{res}.mkv", "expect": noyear,
             "season": season, "episodes": [ep], "well_named": unique},
            {"name": f"{plain(title)} - S{season:02d}E{ep:02d} - {et}.mkv",
             "folders": [f"Season {season}", f"{plain(title)} ({year})"], "expect": ex,
             "season": season, "episodes": [ep], "well_named": True},
            {"name": f"{scene(title).lower()}.s{season:02d}e{ep:02d}.1080p.web.mkv", "expect": noyear,
             "season": season, "episodes": [ep], "well_named": unique},
            {"name": f"{plain(title)} ({year}) - {season}x{ep:02d} - {et}.mkv", "expect": ex,
             "season": season, "episodes": [ep], "well_named": True},
        ]
        if seasons[season] > ep:
            out.append({"name": f"{scene(title)}.{year}.S{season:02d}E{ep:02d}E{ep + 1:02d}.720p.mkv",
                        "expect": ex, "season": season, "episodes": [ep, ep + 1], "well_named": True})
        out.append({"name": f"{scene(title)}.{year}.S{season:02d}E99.720p.mkv", "expect": "review",
                    "well_named": False})
        if 0 in seasons:
            out.append({"name": f"{plain(title)} - S00E01.mkv",
                        "folders": ["Specials", f"{plain(title)} ({year})"], "expect": ex,
                        "season": 0, "episodes": [1], "well_named": True})
        cc = (extra.get("countries") or ["US"])[0]
        same_name_countries = {(x[4].get("countries") or ["US"])[0] for x in SERIES if fold(x[1]) == fold(title)}
        if not unique and len(same_name_countries) > 1:
            tag = "UK" if cc == "GB" else cc
            out.append({"name": f"{scene(title)}.{tag}.S{season:02d}E{ep:02d}.720p.mkv", "expect": ex,
                        "season": season, "episodes": [ep], "well_named": True})
    out.append({"name": "The.Daily.Show.2026.11.27.Guest.720p.WEB.h264-EDITH.mkv",
                "expect": "tmdb:tv/2224", "season": 31, "episodes": [327], "well_named": True})
    out.append({"name": "The.Daily.Show.2026.03.02.Guest.Name.1080p.WEB.h264.mkv",
                "expect": "tmdb:tv/2224", "season": 31, "episodes": [57], "well_named": True})
    out.append({"name": "Long Show - S20E150.mkv", "folders": ["Season 20", "Long Show"],
                "expect": "tmdb:tv/910104", "season": 20, "episodes": [150], "well_named": True})
    return out


JUNK = [
    "video.mkv", "IMG_1234.mp4", "DSC00042.MOV", "untitled.avi", "movie.mkv", "file.mkv",
    "20231225_183012.mp4", "GOPR0012.MP4", "asdkjhqwe.mkv", "Family Vacation 2019.mp4",
    "My Wedding (2015).mkv", "Birthday Party.mov", "Screen Recording 2024-01-03.mov",
    "VID-20220101-WA0001.mp4", "clip01.avi", "output.mkv", "test.mp4", "new.mkv", "final final.mkv",
    "Copy of video (2).mp4", "camera1_record.mp4", "lecture-week-3.mp4", "recording.webm",
    "Zoom Meeting 2023.mp4", "dashcam_0001.mov", "track1.mkv", "export_hd.mp4", "IMG_0001 2.MOV",
    "ABCD1234.mkv", "out_compressed.mp4", "Skateboarding Trip 2018.mp4", "Holiday Lights 2020.mkv",
    "Grandma's 90th.mp4", "Project Presentation.mp4", "Concert Bootleg 2011.avi",
    "Garden Timelapse.mp4", "Kittens.mp4", "Drone Footage Lake.mp4", "Unknown Show S01E01.mkv",
    "Nonexistent Series S02E05 720p.mkv",
]


def junk_cases() -> list[dict]:
    return [{"name": n, "expect": "review", "well_named": False} for n in JUNK]


def main() -> None:
    (HERE / "catalogue.json").write_text(json.dumps(build(), indent=1, ensure_ascii=False) + "\n")
    for name, cases in (("movies", movie_cases()), ("tv", tv_cases()), ("junk", junk_cases())):
        doc = {"_provenance": "names only, generated by build_corpus.py; expected identities refer "
                              "to catalogue.json", "cases": cases}
        (HERE / f"{name}.yaml").write_text(yaml.safe_dump(doc, allow_unicode=True, sort_keys=False, width=120))
    total = len(movie_cases()) + len(tv_cases()) + len(junk_cases())
    print(f"corpus: {total} cases")


if __name__ == "__main__":
    main()
