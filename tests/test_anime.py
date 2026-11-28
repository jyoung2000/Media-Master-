"""Phase 4: offline anime — golden cases, accuracy gates, title index, dataset refresh.

All offline. The dataset is the real, hand-trimmed sample in tests/fixtures/anime_datasets
(source, licence and download date in tests/fixtures/README.md).
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import httpx
import pytest
import yaml

from mediamaster.anime import datasets
from mediamaster.anime.mapping import AnimeDB, EntryEpisode, Mapped, Unmappable, translate
from mediamaster.anime.resolve import AnimeResolver, title_index_check
from mediamaster.organize.identify import FileClaim, GroupInput
from mediamaster.pipeline.classify import classify
from mediamaster.pipeline.parse import parse_path
from sources_util import FakeClock, make_scheduler, session_factory

HERE = Path(__file__).resolve().parent
SAMPLE = HERE / "fixtures" / "anime_datasets"
AOD = SAMPLE / "anime-offline-database-sample.jsonl"
LISTS = SAMPLE / "anime-list-sample.xml"
GOLDEN = yaml.safe_load((HERE / "golden" / "anime.yaml").read_text())
CORPUS = yaml.safe_load((HERE / "corpus" / "anime.yaml").read_text())["cases"]
PRECISION_GATE = 0.99
AUTO_RATE_GATE = 0.90


@pytest.fixture(scope="module")
def sf(tmp_path_factory):
    f = session_factory(tmp_path_factory.mktemp("anime") / "db.sqlite")
    counts = datasets.load_files(f, AOD, LISTS)
    assert counts["aod"] >= 60 and counts["lists"] >= 50
    return f


def _group(name: str, folders=None, fid: int = 1) -> GroupInput:
    p = parse_path(name, folders or [])
    return GroupInput("anime", p.title, p.year, [FileClaim(fid, p)], p.country,
                      dict(p.external_ids), p.alt_title, p.part)


# --- golden: ENTRIES <-> SEASONS and Unmappable -----------------------------------------


@pytest.mark.parametrize("case", GOLDEN["translate"], ids=lambda c: f"{c['anidb']}e{c['episode']}{c['to']}")
def test_golden_entries_to_seasons(sf, case):
    with sf() as db:
        adb = AnimeDB(db)
        ent = adb.by_ext("anidb", case["anidb"])
        if ent is None:
            got = Unmappable("not in the dataset")
        else:
            got = translate(adb, ent, case["episode"], "ENTRIES", "SEASONS", target=case["to"])
    if case.get("unmappable"):
        assert isinstance(got, Unmappable), (case, got)
        assert got.reason  # plain words for the review queue
    else:
        assert got == Mapped(case["to"], case["series"], case["season"], tuple(case["episodes"])), \
            (case, got)


@pytest.mark.parametrize("case", GOLDEN["seasons_to_entries"],
                         ids=lambda c: f"{c['target']}{c['series']}s{c['season']}e{c['episode']}")
def test_golden_seasons_to_entries(sf, case):
    with sf() as db:
        got = translate(AnimeDB(db), (case["target"], case["series"]), case["episode"],
                        "SEASONS", "ENTRIES", season=case["season"])
    if case.get("unmappable"):
        assert isinstance(got, Unmappable), (case, got)
    else:
        assert got == EntryEpisode(case["anidb"], case["entry_episode"]), (case, got)


@pytest.mark.parametrize("case", GOLDEN["resolve"], ids=lambda c: c["name"][:50])
def test_golden_resolve(sf, case):
    layout = "entries" if case.get("layout") == "entries" else "seasons"
    prefer = "tvdb" if case.get("layout") == "tvdb" else "tmdb"
    dec = asyncio.run(AnimeResolver(sf, layout=layout, prefer=prefer).resolve(_group(case["name"])))
    if case.get("unknown"):
        assert dec is None
        return
    assert dec is not None
    if "review" in case:
        assert dec.status == "needs_review" and case["review"] in (dec.reason or ""), dec.reason
        return
    assert dec.status == "matched", dec.reason
    assert dec.details.ext_id == case["series"]
    if case.get("title"):
        assert (dec.details.title, dec.details.year) == (case["title"], case["year"])
    if case.get("movie"):
        assert dec.details.kind == "movie"
        return
    pl = dec.placements[1]
    assert (pl.season, pl.episodes) == (case["season"], case["episodes"]), pl


def test_golden_count():
    n = len(GOLDEN["translate"]) + len(GOLDEN["seasons_to_entries"]) + len(GOLDEN["resolve"])
    unm = sum(1 for c in GOLDEN["translate"] + GOLDEN["seasons_to_entries"] if c.get("unmappable"))
    line = (f"GOLDEN anime: {n} cases ({len(GOLDEN['translate'])} ENTRIES->SEASONS, "
            f"{len(GOLDEN['seasons_to_entries'])} SEASONS->ENTRIES, {unm} Unmappable, "
            f"{len(GOLDEN['resolve'])} names)")
    print(line)
    report = os.environ.get("MEDIAMASTER_ACCURACY_REPORT")
    if report:
        with open(report, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    assert n >= 40 and unm >= 6


# --- accuracy gates (SPEC §4.8) -------------------------------------------------------


def _run_corpus(sf) -> list[dict]:
    check = title_index_check(sf)
    resolver = AnimeResolver(sf)
    out = []
    for i, c in enumerate(CORPUS):
        p = parse_path(c["name"], c.get("folders") or [])
        cat = classify(p, title_index=check).category
        r = {**c, "category": cat, "got": "review", "got_season": None, "got_episodes": None}
        if cat == "anime":
            g = GroupInput("anime", p.title, p.year, [FileClaim(i, p)], p.country,
                           dict(p.external_ids), p.alt_title, p.part)
            dec = asyncio.run(resolver.resolve(g))
            if dec is not None and dec.status == "matched" and dec.details is not None:
                r["got"] = f"{dec.details.source}:{dec.details.ext_id}"
                pl = dec.placements.get(i)
                if pl is not None and dec.details.kind == "series":
                    r["got_season"], r["got_episodes"] = pl.season, pl.episodes
            r["reason"] = dec.reason if dec is not None else "not in the dataset"
        out.append(r)
    return out


def _correct(r: dict) -> bool:
    if r["got"] != r["expect"]:
        return False
    if "season" in r:
        return r["got_season"] == r["season"] and r["got_episodes"] == r["episodes"]
    return True


def test_anime_accuracy_gates(sf):
    rs = _run_corpus(sf)
    auto = [r for r in rs if r["got"] != "review"]
    wrong = [r for r in auto if not _correct(r)]
    well = [r for r in rs if r["well_named"]]
    well_ok = [r for r in well if _correct(r)]
    precision = 1 - len(wrong) / len(auto) if auto else 1.0
    rate = len(well_ok) / len(well) if well else 1.0
    line = (f"ACCURACY anime: {len(rs)} cases, precision {precision:.2%} ({len(auto)} auto, "
            f"{len(wrong)} wrong), auto-match rate {rate:.2%}")
    print(line)
    report = os.environ.get("MEDIAMASTER_ACCURACY_REPORT")
    if report:
        with open(report, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    detail = "\n".join(f"  WRONG {r['name']} -> {r['got']} {r['got_season']}/{r['got_episodes']}"
                       f" (want {r['expect']} {r.get('season')}/{r.get('episodes')})"
                       for r in wrong[:20])
    missed = [r for r in well if not _correct(r)]
    detail += "\n" + "\n".join(f"  MISSED {r['name']} [{r['category']}]: {r.get('reason')}"
                               for r in missed[:30])
    assert len(rs) >= 200
    if os.environ.get("ANIME_DEBUG"):
        print(detail)
    assert precision >= PRECISION_GATE, line + "\n" + detail
    assert rate >= AUTO_RATE_GATE, line + "\n" + detail


# --- classification with the title index (SPEC §4.3) ----------------------------------


def test_title_index_is_an_anime_signal(sf):
    check = title_index_check(sf)
    assert check("Sousou no Frieren") and check("Attack on Titan") and not check("Breaking Bad")
    # No group tag, no CRC: absolute number (30) + title-index hit (50) = anime.
    p = parse_path("Sousou no Frieren - 05 [1080p].mkv", [])
    assert classify(p, title_index=check).category == "anime"
    # A title hit alone never flips a well-formed TV name.
    p = parse_path("Death.Note.S01E01.1080p.WEB.mkv", [])
    assert classify(p, title_index=check).category == "tv"
    p = parse_path("Breaking.Bad.S01E01.1080p.mkv", [])
    assert classify(p, title_index=check).category == "tv"


def test_sequel_walk_needs_clean_order(sf):
    # Cowboy Bebop has 26 episodes and no TV sequel: episode 27 is never guessed.
    dec = asyncio.run(AnimeResolver(sf).resolve(_group("[G] Cowboy Bebop - 27 [DVD].mkv")))
    assert dec.status == "needs_review"


def test_group_with_two_seasons_and_a_second_copy(sf):
    names = ["[A] Shingeki no Kyojin - 25 [1080p].mkv", "[A] Shingeki no Kyojin - 26 [1080p].mkv",
             "[B] Shingeki no Kyojin - 26 [720p].mkv"]
    files = [FileClaim(i, parse_path(n, [])) for i, n in enumerate(names, 1)]
    g = GroupInput("anime", "Shingeki no Kyojin", None, files)
    dec = asyncio.run(AnimeResolver(sf).resolve(g))
    assert dec.status == "matched"
    assert (dec.placements[1].season, dec.placements[1].episodes) == (1, [25])
    assert (dec.placements[2].season, dec.placements[2].episodes) == (2, [1])
    assert dec.placements[3].duplicate_of == 2


# --- dataset download / refresh (SPEC §5.5, §3.1) -------------------------------------


class _Datasets:
    """Serves the sample files; records every request."""

    def __init__(self) -> None:
        self.calls: list[httpx.Request] = []
        self.mode = "ok"

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        if self.mode == "304":
            return httpx.Response(304)
        if self.mode == "down":
            return httpx.Response(503)
        if request.url.path.endswith(".jsonl"):
            body = b"{not json" if self.mode == "corrupt" else AOD.read_bytes()
            return httpx.Response(200, content=body, headers={"etag": '"aod-1"'})
        return httpx.Response(200, content=LISTS.read_bytes(), headers={"etag": '"lists-1"'})


URLS = {"aod": "https://example.test/anime-offline-database.jsonl",
        "lists": "https://example.test/anime-list-master.xml"}


def test_dataset_refresh_conditional_cleanup_and_no_retry(tmp_path):
    srv = _Datasets()
    sched = make_scheduler(tmp_path / "db.sqlite", FakeClock(),
                           transport=httpx.MockTransport(srv.handler))
    sf2 = session_factory(tmp_path / "db.sqlite")
    cfg = tmp_path / "config"

    async def go(force: bool) -> dict:
        return await datasets.refresh(sched, sf2, cfg, URLS, force=force)

    async def scenario() -> None:
        assert await go(False) == {"aod": "loaded", "lists": "loaded"}
        assert len(srv.calls) == 2
        assert list((cfg / "datasets").iterdir()) == []  # downloaded files removed after parsing
        assert await go(False) == {"aod": "fresh", "lists": "fresh"}  # weekly: no call
        assert len(srv.calls) == 2
        srv.mode = "304"
        assert await go(True) == {"aod": "unchanged", "lists": "unchanged"}
        assert srv.calls[-2].headers["if-none-match"] == '"aod-1"'
        srv.mode = "corrupt"
        out = await go(True)
        assert out["aod"] == "failed"
        srv.mode = "down"
        out = await go(True)
        assert out == {"aod": "failed", "lists": "failed"}
        assert len(srv.calls) == 8  # one request per dataset per refresh, never a retry
        await sched.close()

    asyncio.run(scenario())
    with sf2() as db:
        st = datasets.dataset_status(db)
        assert st["ready"] and st["entries"] >= 60  # the previous copy is kept
        assert datasets.next_due(db) > 80000  # after a failure: next try in about a day
    assert list((cfg / "datasets").iterdir()) == []


def test_remove_download_refuses_other_files(tmp_path):
    cfg = tmp_path / "config"
    (cfg / "datasets").mkdir(parents=True)
    keep = cfg / "mediamaster.db"
    keep.write_text("x")
    other = cfg / "datasets" / "notes.txt"
    other.write_text("x")
    for p in (keep, other, tmp_path / "x.download"):
        with pytest.raises(ValueError):
            datasets._remove_download(p, cfg)
    assert keep.exists() and other.exists()


def test_streamed_parsers_on_the_real_sample():
    rows = list(datasets.iter_aod(AOD))
    assert any(r["title"] == "Shingeki no Kyojin" for r in rows)
    assert datasets.aod_meta(AOD)["lastUpdate"] == "2026-07-04"
    maps = {r["anidb"]: r for r in datasets.iter_lists(LISTS)}
    assert maps[14444]["tmdb_offset"] == 12 and maps[69]["tmdb_season"] == "a"
    assert datasets.index_key("Shingeki no Kyojin Season 2") == datasets.index_key(
        "Shingeki no Kyojin 2nd Season")
