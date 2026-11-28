"""Accuracy corpus gates for movies and TV (SPEC §4.8 "Proof", §14).

Each name is parsed, classified and identified by the real Identifier with the real TMDB and
TVmaze clients on the real scheduler; only the transport is the synthetic catalogue
(tests/fakeworld.py). Fails below precision 99% or auto-match rate 90% (well-named files).
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest
import yaml

from fakeworld import load_world
from mediamaster.organize.identify import FileClaim, GroupInput, Identifier
from mediamaster.pipeline.classify import classify
from mediamaster.pipeline.parse import parse_path
from mediamaster.sources.tmdb import TmdbProvider
from mediamaster.sources.tvmaze import TvmazeProvider
from sources_util import FakeClock, make_scheduler

CORPUS = Path(__file__).resolve().parent / "corpus"
PRECISION_GATE = 0.99
AUTO_RATE_GATE = 0.90


def load_cases() -> list[dict]:
    cases = []
    for name in ("movies", "tv", "junk"):
        doc = yaml.safe_load((CORPUS / f"{name}.yaml").read_text())
        for c in doc["cases"]:
            c["set"] = name
            cases.append(c)
    return cases


async def _run(tmp_path: Path) -> list[dict]:
    world = load_world()
    sched = make_scheduler(tmp_path / "acc.db", FakeClock(), transport=world.transport())
    tmdb = TmdbProvider(sched, lambda: "test-key", "https://api.themoviedb.org/3")
    maze = TvmazeProvider(sched, "https://api.tvmaze.com")
    providers = {"movie": [tmdb], "tv": [tmdb, maze]}
    results = []
    try:
        for i, c in enumerate(load_cases()):
            p = parse_path(c["name"], c.get("folders") or [])
            cat = classify(p).category
            out = {**c, "category": cat, "got": "review", "got_season": None, "got_episodes": None}
            if cat in ("movie", "tv"):
                g = GroupInput(cat, p.title, p.year, [FileClaim(i, p)], p.country, dict(p.external_ids),
                               p.alt_title, p.part)
                dec = await Identifier(providers[cat]).resolve(g)
                if dec.status == "matched" and dec.details is not None:
                    out["got"] = f"{dec.details.source}:{dec.details.ext_id}"
                    pl = dec.placements.get(i)
                    if pl is not None and dec.details.kind == "series":
                        out["got_season"], out["got_episodes"] = pl.season, pl.episodes
                out["reason"] = dec.reason
            results.append(out)
    finally:
        await sched.close()
    return results


def _correct(r: dict) -> bool:
    if r["got"] != r["expect"]:
        return False
    if "season" in r:
        return r["got_season"] == r["season"] and r["got_episodes"] == r["episodes"]
    return True


def score(results: list[dict], sets: tuple[str, ...]) -> dict:
    rs = [r for r in results if r["set"] in sets]
    auto = [r for r in rs if r["got"] != "review"]
    wrong = [r for r in auto if not _correct(r)]
    well = [r for r in rs if r["well_named"]]
    well_auto = [r for r in well if r["got"] != "review" and _correct(r)]
    return {
        "cases": len(rs), "auto": len(auto), "wrong": wrong,
        "precision": 1 - len(wrong) / len(auto) if auto else 1.0,
        "auto_rate": len(well_auto) / len(well) if well else 1.0,
        "missed": [r for r in well if r["got"] == "review" or not _correct(r)],
    }


@pytest.fixture(scope="module")
def results(tmp_path_factory):
    return asyncio.run(_run(tmp_path_factory.mktemp("acc")))


def test_corpus_has_500_patterns():
    assert len(load_cases()) >= 500


@pytest.mark.parametrize("label,sets", [("movies", ("movies", "junk")), ("tv", ("tv", "junk"))])
def test_accuracy_gates(results, label, sets):
    s = score(results, sets)
    line = (f"ACCURACY {label}: {s['cases']} cases, precision {s['precision']:.2%} "
            f"({s['auto']} auto, {len(s['wrong'])} wrong), auto-match rate {s['auto_rate']:.2%}")
    print(line)
    report = os.environ.get("MEDIAMASTER_ACCURACY_REPORT")
    if report:
        with open(report, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    detail = "\n".join(f"  WRONG {r['name']} -> {r['got']} {r['got_season']}/{r['got_episodes']} "
                       f"(want {r['expect']})" for r in s["wrong"][:20])
    detail += "\n" + "\n".join(f"  MISSED {r['name']}: {r.get('reason')}" for r in s["missed"][:20])
    assert s["precision"] >= PRECISION_GATE, line + "\n" + detail
    assert s["auto_rate"] >= AUTO_RATE_GATE, line + "\n" + detail
