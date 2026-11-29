"""Phase 7 review fixes (independent review of 24431d4). Each test failed on that commit.

1 NFO files stay well-formed XML whatever the metadata holds · 2 the internal `speechmodel`
source is unknown to the sources endpoints · 3 OMDb's HTTP 401 answers (request limit, bad
key), from memory, not live-verified; the fixtures are synthetic.
"""

from __future__ import annotations

import asyncio
import json
import os
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace

import pytest
import respx

from organize_util import all_plans, make_client, run, set_folders, setup_admin, say_so

# Characters XML 1.0 does not allow (C0 controls except tab / LF / CR, U+FFFE, U+FFFF) and
# a lone surrogate (cannot be written as UTF-8 at all).
NASTY = "Tom\x01Jerry\x0b\x1f￾￿\ud800 & <b> ]]> \"q\" 東京\tTab\r\nLine"


def _parse(text: str) -> ET.Element:
    return ET.fromstring(text.encode("utf-8"))


def _ident(**kw):
    base = dict(title=NASTY, original_title="Orig\x02inal", year=2000, runtime_minutes=90,
                certification="PG\x0c-13", collection="Set\x07 Name", source="tmdb",
                ext_id="movie/1", external_ids=json.dumps({"imdb": "tt\x010000001"}))
    return SimpleNamespace(**{**base, **kw})


def test_nfo_builders_drop_characters_xml_forbids():
    from mediamaster.organize.nfo import episode_xml, movie_xml, tvshow_xml

    ep = SimpleNamespace(title="Pilot\x00\x08", air_date="2020-01-01\x1b", runtime_minutes=30)
    for text in (movie_xml(_ident()), tvshow_xml(_ident()),
                 episode_xml(_ident(), 1, 1, ep, None), episode_xml(_ident(), 1, 2, None, NASTY)):
        text.encode("utf-8")  # no lone surrogate left
        root = _parse(text)
        for el in root.iter():
            for v in [el.text or "", *el.attrib.values()]:
                assert not any(ord(ch) < 0x20 and ch not in "\t\n\r" for ch in v), (el.tag, v)
                assert "￾" not in v and "￿" not in v
    m = _parse(movie_xml(_ident()))
    assert m.findtext("title") == "TomJerry & <b> ]]> \"q\" 東京 Tab Line"
    assert m.findtext("originaltitle") == "Original" and m.findtext("mpaa") == "PG-13"
    assert m.find("set").findtext("name") == "Set Name"
    assert [u.text for u in m.findall("uniqueid")] == ["1", "tt0000001"]
    e = _parse(episode_xml(_ident(), 1, 1, ep, None))
    assert e.findtext("title") == "Pilot" and e.findtext("aired") == "2020-01-01"


@pytest.fixture
def world(config_dir, monkeypatch):
    c, _w = make_client(monkeypatch)
    with c:
        setup_admin(c)
        yield c


def test_nfo_files_written_by_the_app_parse_as_xml(world, tmp_path):
    from mediamaster.db import new_session
    from mediamaster.models import EpisodeRow, Identity

    c = world
    staging, lib = tmp_path / "staging", tmp_path / "lib"
    names = ["Godzilla.1954.1080p.mkv", "Real.Show.S01E01.720p.WEB.x264-FIX.mkv"]
    for n in names:
        (staging / n).parent.mkdir(parents=True, exist_ok=True)
        (staging / n).write_bytes(os.urandom(2048))
    set_folders(c, lib / "Movies", lib / "TV", lib / "Anime", staging)
    rid = c.get("/api/v1/libraries").json()["new_rule_id"]
    assert c.post(f"/api/v1/watch-rules/{rid}/scan?wait=true").status_code == 202
    run(c)
    plans = {Path(p["src"]).name: p for p in all_plans(c)}
    stored = NASTY.replace("\ud800", "")  # SQLite cannot store a lone surrogate
    with new_session() as db:  # metadata as a source might send it
        for ident in db.query(Identity).all():
            ident.title = stored
            ident.original_title = "Orig\x02inal"
            ident.certification = "R\x0b"
        for ep in db.query(EpisodeRow).all():
            ep.title = "Pilot\x01\x1f"
        db.commit()
    c.patch("/api/v1/settings", json={"nfo_write": True, "dry_run": False})
    r = say_so(c, "/api/v1/plans/apply", json={"file_ids": [p["file_id"] for p in plans.values()]})
    assert r.status_code == 200, r.text
    assert r.json()["nfo_written"] == 3, r.json()
    nfos = sorted(lib.rglob("*.nfo"))
    assert len(nfos) == 3
    for p in nfos:
        raw = p.read_bytes()
        raw.decode("utf-8")  # valid UTF-8
        root = ET.fromstring(raw)  # well-formed, declaration included
        assert root.tag in ("movie", "episodedetails", "tvshow")
        assert "\x01" not in (root.findtext("title") or "")


# --- 2. the internal speechmodel source ---------------------------------------------------


def test_speechmodel_is_unknown_to_the_sources_endpoints(client, admin):
    c = client
    listed = {r["id"] for rows in c.get("/api/v1/sources").json()["categories"].values()
              for r in rows}
    assert "speechmodel" not in listed
    for sid in ("speechmodel", "nosuchsource"):
        t = c.post(f"/api/v1/sources/{sid}/test")
        assert (t.status_code, t.json()) == (404, {"detail": "Unknown source"}), (sid, t.text)
        k = c.put(f"/api/v1/sources/{sid}/credentials", json={"fields": {"api_key": "x"}})
        assert (k.status_code, k.json()) == (404, {"detail": "Unknown source"}), (sid, k.text)
    # the order endpoints: neither can be put into any category's list, on or off
    for cat in ("movie", "tv", "anime"):
        rows = [{"id": r["id"], "enabled": r["enabled"]}
                for r in c.get("/api/v1/sources").json()["categories"][cat]]
        answers = []
        for sid in ("speechmodel", "nosuchsource"):
            r = c.put(f"/api/v1/sources/{cat}", json={"sources": rows + [{"id": sid, "enabled": True}]})
            answers.append((r.status_code, r.json()))
        assert answers[0] == answers[1] and answers[0][0] == 422, answers
    assert c.put("/api/v1/sources/speechmodel", json={"sources": []}).status_code == 404
    listed = {r["id"] for rows in c.get("/api/v1/sources").json()["categories"].values()
              for r in rows}
    assert "speechmodel" not in listed


# --- 3. OMDb answers with HTTP 401 (from memory, not live-verified; synthetic fixtures) ----


def _omdb(tmp_path):
    from mediamaster.sources.omdb import OmdbProvider
    from sources_util import BASES, FakeClock, make_scheduler

    BASES.setdefault("omdb", "https://www.omdbapi.com")
    s = make_scheduler(tmp_path / "db.sqlite", FakeClock())
    return s, OmdbProvider(s, lambda: "omdbtestkey-5e6f7a8b", BASES["omdb"] + "/")


def test_omdb_limit_reached_as_401_is_the_daily_cap_not_a_bad_key(tmp_path):
    from mediamaster.sources.base import BadKey, DailyCapReached, Kind
    from sources_util import replay

    s, p = _omdb(tmp_path)

    async def go():
        with pytest.raises(DailyCapReached) as e:
            await p.details("imdb/tt1285016")
        assert not isinstance(e.value, BadKey)
        for call in (p.search("Inception", None, Kind.MOVIE), p.details("imdb/tt1285016"), p.test()):
            with pytest.raises(DailyCapReached):  # stopped before the network
                await call
        budget = {b["id"]: b for b in await s.budget()}["omdb"]
        await s.close()
        return e.value, budget

    with respx.mock(assert_all_mocked=True) as m:
        route = replay(m, "omdb", "limit_reached_401")
        err, budget = asyncio.run(go())
        assert route.call_count == 1  # asked once, never again today
    assert "daily request limit" in err.message and "did not accept" not in err.message
    assert budget["daily_used"] >= budget["daily_cap"] == 500


def test_omdb_invalid_key_as_401_is_a_refused_key(tmp_path):
    from mediamaster.sources.base import BadKey
    from sources_util import replay

    s, p = _omdb(tmp_path)
    with respx.mock(assert_all_mocked=True) as m:
        route = replay(m, "omdb", "invalid_key_401")
        with pytest.raises(BadKey) as e:
            asyncio.run(p.details("imdb/tt1285016"))
        with pytest.raises(BadKey):
            asyncio.run(p.test())
        assert route.call_count == 2  # not cached, not stopped for the day
    assert e.value.message == "OMDb did not accept the key."


def test_omdb_401_fixtures_are_marked_synthetic():
    from sources_util import load

    for name in ("limit_reached_401", "invalid_key_401"):
        env = load("omdb", name)
        assert env["status"] == 401 and env["_provenance"].startswith("synthetic, not live-verified")
