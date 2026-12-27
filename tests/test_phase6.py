"""Phase 6 (SPEC §15): language tokens, routing rules, media-server refresh, webhook,
nightly maintenance.

The fixture run routes by language (ffprobe tag of a real one-second video) and by 4K
(2160p in the name). The media-server refresh and the webhook are asserted against a local
fake HTTP server (tests/fake_post_server.py): not live-verified.
"""

from __future__ import annotations

import importlib.util
import shutil
import time
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from fake_post_server import EMBY_KEY, JF_KEY, PLEX_TOKEN, FakePostServer
from organize_util import all_plans, make_client, run, set_folders, setup_admin, say_so

HERE = Path(__file__).resolve().parent
HAS_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def _mf():
    spec = importlib.util.spec_from_file_location("mf", HERE.parent / "tools" / "make_fixtures.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# --- language (SPEC §7) ------------------------------------------------------------------


def test_language_codes_normalize():
    from mediamaster.organize.language import normalize, normalize_list

    assert normalize("en") == "eng" and normalize("ENG") == "eng" and normalize("English") == "eng"
    assert normalize("ger") == "deu" and normalize("de") == "deu" and normalize("fre") == "fra"
    assert normalize("pt-BR") == "por"
    assert normalize("und") is None and normalize("") is None and normalize(None) is None
    assert normalize_list(["eng", "en", "jpn", "und"]) == ["eng", "jpn"]


@pytest.mark.parametrize("name,stem,lang,flags", [
    ("Movie.en.srt", "Movie", "eng", set()),
    ("Movie.eng.forced.srt", "Movie", "eng", {"forced"}),
    ("Movie.de.sdh.srt", "Movie", "deu", {"sdh"}),
    ("Movie.srt", "Movie", None, set()),
    ("English.srt", None, "eng", set()),
    ("Movie.2.en.srt", "Movie.2", "eng", set()),
    ("Show.S01E01.1080p.WEB.ass", "Show.S01E01.1080p.WEB", None, set()),
    ("Movie.nfo", "Movie", None, set()),
])
def test_external_subtitle_language(name, stem, lang, flags):
    from mediamaster.organize.language import external_sub_language

    assert external_sub_language(name, stem) == (lang, flags)


def test_untagged_tracks_are_counted_not_guessed():
    from mediamaster.media import summarize

    info = summarize({"format": {"duration": "1.0", "format_name": "matroska,webm"}, "streams": [
        {"codec_type": "video", "height": 2160, "width": 3840},
        {"codec_type": "audio", "tags": {"language": "jpn"}},
        {"codec_type": "audio", "tags": {"language": "und"}},
        {"codec_type": "audio"},
        {"codec_type": "subtitle", "tags": {"language": "eng"}},
        {"codec_type": "subtitle"},
    ]})
    assert info["audio_langs"] == ["jpn"] and info["audio_untagged"] == 2
    assert info["sub_langs"] == ["eng"] and info["sub_untagged"] == 1
    assert info["resolution"] == "2160p"


def test_language_tokens_render():
    from mediamaster.organize.naming import render_path

    parts = render_path("{title} ({year})/{title} ({year})< [{audio_langs}]>< [{sub_langs}]>.{ext}",
                        {"title": "Real Film", "year": 2021, "audio_langs": "fra",
                         "sub_langs": "eng,deu", "ext": "mp4"}, "movie")
    assert parts == ["Real Film (2021)", "Real Film (2021) [fra] [eng,deu].mp4"]
    parts = render_path("{title} ({year})/{title} ({year})< [{audio_langs}]>.{ext}",
                        {"title": "X", "year": 2000, "audio_langs": None, "ext": "mkv"}, "movie")
    assert parts == ["X (2000)", "X (2000).mkv"]


# --- routing predicates (SPEC §6.3) ------------------------------------------------------


def _facts(**kw):
    from mediamaster.organize.routing import facts_for

    ident = SimpleNamespace(category=kw.get("category", "movie"),
                            certification=kw.get("cert"), collection=kw.get("collection"))
    parsed = SimpleNamespace(resolution=kw.get("res"))
    media = {"height": kw["height"]} if "height" in kw else {}
    audio = kw.get("audio", [])
    return facts_for(ident, parsed, media, {"audio": audio, "primary": audio[0] if audio else None})


def _rule(**kw):
    return {"enabled": True, "category": "movie", "path": "/x", "anime": None, "kids": False,
            "uhd": False, "audio_in": [], "audio_not_in": [], "collection": False, **kw}


def test_routing_predicates():
    from mediamaster.organize.routing import matches

    assert matches(_rule(uhd=True), "movie", _facts(res="2160p"))
    assert matches(_rule(uhd=True), "movie", _facts(height=2160))
    assert matches(_rule(uhd=True), "movie", _facts(res="4K"))
    assert not matches(_rule(uhd=True), "movie", _facts(res="1080p"))
    assert not matches(_rule(uhd=True), "movie", _facts())  # unknown never matches
    assert not matches(_rule(uhd=True), "tv", _facts(res="2160p"))  # category
    assert matches(_rule(kids=True), "movie", _facts(cert="PG"))
    assert matches(_rule(kids=True), "movie", _facts(cert="TV-Y7"))
    assert not matches(_rule(kids=True), "movie", _facts(cert="PG-13"))
    assert not matches(_rule(kids=True), "movie", _facts())
    assert matches(_rule(audio_in=["fra"]), "movie", _facts(audio=["fra", "eng"]))
    assert not matches(_rule(audio_in=["fra"]), "movie", _facts(audio=["eng", "fra"]))  # primary only
    assert not matches(_rule(audio_in=["fra"]), "movie", _facts())
    assert matches(_rule(audio_not_in=["eng"]), "movie", _facts(audio=["jpn"]))
    assert not matches(_rule(audio_not_in=["eng"]), "movie", _facts(audio=["eng"]))
    assert not matches(_rule(audio_not_in=["eng"]), "movie", _facts())  # untagged: not guessed
    assert matches(_rule(collection=True), "movie", _facts(collection="Dune Collection"))
    assert not matches(_rule(collection=True), "movie", _facts())
    assert matches(_rule(category="anime", anime=True), "anime", _facts(category="anime"))
    assert not matches(_rule(anime=False, uhd=True), "movie", _facts(category="anime", res="2160p"))
    assert not matches(_rule(uhd=True, enabled=False), "movie", _facts(res="2160p"))
    # All conditions must hold.
    assert not matches(_rule(uhd=True, audio_in=["fra"]), "movie", _facts(res="2160p", audio=["eng"]))


def test_tmdb_details_carry_rating_and_collection():
    from mediamaster.sources.tmdb import _us_movie_rating, _us_tv_rating

    assert _us_movie_rating({"release_dates": {"results": [
        {"iso_3166_1": "DE", "release_dates": [{"certification": "12"}]},
        {"iso_3166_1": "US", "release_dates": [{"certification": ""}, {"certification": "PG"}]}]}}) == "PG"
    assert _us_tv_rating({"content_ratings": {"results": [{"iso_3166_1": "US", "rating": "TV-Y7"}]}}) == "TV-Y7"
    assert _us_movie_rating({}) is None and _us_tv_rating({}) is None


@pytest.fixture
def app_client(config_dir, monkeypatch):
    c, _world = make_client(monkeypatch)
    with c:
        setup_admin(c)
        yield c


def test_routing_rules_api_validates(app_client, tmp_path):
    c = app_client
    lib = tmp_path / "lib"
    r = c.put("/api/v1/routing-rules", json={"rules": [
        {"name": "4K", "category": "movie", "uhd": True, "path": str(lib / "Movies 4K")}]})
    assert r.status_code == 400 and "Folders card" in r.json()["detail"]
    (tmp_path / "staging").mkdir()
    set_folders(c, lib / "Movies", lib / "TV", lib / "Anime", tmp_path / "staging")
    (lib / "Movies 4K").mkdir()
    (lib / "Movies" / "4K").mkdir()
    bad = [
        ({"name": "x", "category": "movie", "path": str(lib / "Movies 4K")}, "at least one condition"),
        ({"name": "x", "category": "movie", "uhd": True, "path": str(lib / "Movies" / "4K")}, "inside"),
        ({"name": "x", "category": "movie", "uhd": True, "path": str(lib / "Movies")}, "already"),
        ({"name": "x", "category": "music", "uhd": True, "path": str(lib / "Movies 4K")}, "Movies, TV"),
        ({"name": "x", "category": "movie", "audio_in": "klingonish", "path": str(lib / "Movies 4K")},
         "language code"),
    ]
    for rule, words in bad:
        r = c.put("/api/v1/routing-rules", json={"rules": [rule]})
        assert r.status_code == 400 and words in r.json()["detail"], (rule, r.text)
    (lib / "TV German").mkdir()
    r = c.put("/api/v1/routing-rules", json={"rules": [
        {"name": "4K", "category": "movie", "uhd": True, "path": str(lib / "Movies 4K")},
        {"name": "German", "category": "tv", "audio_in": "de, ger", "path": str(lib / "TV German")}]})
    assert r.status_code == 200, r.text
    rules = r.json()["rules"]
    assert [x["name"] for x in rules] == ["4K", "German"] and rules[1]["audio_in"] == ["deu"]
    libs = c.get("/api/v1/libraries").json()
    # Routing folders become library roots without tidy-in-place; the main folders stay first.
    assert libs["folders"]["movie"] == str(lib / "Movies")
    extra = {x["path"]: x for x in libs["libraries"]}[str(lib / "Movies 4K")]
    assert extra["category"] == "movie" and extra["organize_in_place"] is False


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg / ffprobe not installed")
def test_fixture_run_routes_by_language_and_4k(app_client, tmp_path):
    """SPEC §15 Phase 6 check: the fixture tree routes French audio and 2160p to their own
    folders; everything else (and every file whose audio is unknown) to the main folder."""
    c = app_client
    mf = _mf()
    manifest = mf.build(tmp_path / "tree", video=True)
    assert manifest["video_status"] == "made"
    staging, lib = tmp_path / "tree" / "staging", tmp_path / "lib"
    set_folders(c, lib / "Movies", lib / "TV", lib / "Anime", staging)
    for d in ("Movies French", "Movies 4K", "TV Japanese"):
        (lib / d).mkdir()
    r = c.put("/api/v1/routing-rules", json={"rules": [
        {"name": "French films", "category": "movie", "audio_in": ["fr"], "path": str(lib / "Movies French")},
        {"name": "4K films", "category": "movie", "uhd": True, "path": str(lib / "Movies 4K")},
        {"name": "Japanese TV", "category": "tv", "audio_in": ["jpn"], "path": str(lib / "TV Japanese")},
    ]})
    assert r.status_code == 200, r.text
    r = c.put("/api/v1/templates", json={
        "preset": "plain", "movie": "{title}< ({year})>/{title}< ({year})>< [{audio_langs}]>< [{sub_langs}]>.{ext}"})
    assert r.status_code == 200, r.text
    r = c.post(f"/api/v1/watch-rules/{c.get('/api/v1/libraries').json()['new_rule_id']}/scan?wait=true")
    assert r.status_code == 202, r.text
    run(c)
    plans = {str(Path(p["src"]).relative_to(staging)): str(Path(p["dst"]).relative_to(lib))
             for p in all_plans(c) if p["src"].startswith(str(staging))}
    assert plans["videos/Real.Film.2021.FRENCH.720p.mp4"] == "Movies French/Real Film (2021)/Real Film (2021) [fra].mp4"
    assert plans["videos/Real.Movie.2020.1080p.WEB.x264-FIX.mkv"] == "Movies/Real Movie (2020)/Real Movie (2020) [eng].mkv"
    assert plans["videos/Real.Show.S01E01.720p.WEB.x264-FIX.mkv"].startswith("TV Japanese/Real Show (2020)/Season 01/")
    dune = "movies/Dune Part Two (2024) {tmdb-693134} [Bluray-2160p][DV HDR10]-GRP.mkv"
    assert plans[dune] == "Movies 4K/Dune - Part Two (2024)/Dune - Part Two (2024).mkv"
    # "FRENCH" in a name whose file cannot be read: the audio is unknown, so no guess.
    assert plans["movies/Amelie.2001.FRENCH.1080p.BluRay.mkv"].startswith("Movies/")
    # External subtitles: Inception (2010).en.srt → {sub_langs}.
    assert plans["movies/Inception (2010) {imdb-tt1375666}/Inception (2010).mkv"] == \
        "Movies/Inception (2010)/Inception (2010) [eng].mkv"
    # The preview pane shows the languages (and counts untagged tracks).
    fid = next(p["file_id"] for p in all_plans(c) if p["src"].endswith("Real.Film.2021.FRENCH.720p.mp4"))
    facts = c.get(f"/api/v1/files/{fid}").json()["facts"]
    assert facts["audio"] == ["fra"] and facts["audio_untagged"] == 0
    # Apply one file and check it lands in the routed folder.
    r = say_so(c, "/api/v1/plans/apply", json={"file_ids": [fid]})
    assert r.status_code == 200 and r.json()["applied"] == 1, r.text
    assert (lib / "Movies French" / "Real Film (2021)" / "Real Film (2021) [fra].mp4").exists()
    # Folder counts list the routing folder too.
    summary = c.get("/api/v1/summary").json()
    labels = {f["path"]: f for f in summary["folders"]}
    assert labels[str(lib / "Movies French")]["sorted"] == 1


# --- media-server refresh and webhook (SPEC §4.7), against a local fake server -------------


def _apply_one_movie(c, tmp_path) -> tuple[Path, int]:
    staging, lib = tmp_path / "staging", tmp_path / "lib"
    (staging / "Godzilla.1954.1080p").mkdir(parents=True)
    (staging / "Godzilla.1954.1080p" / "Godzilla.1954.1080p.mkv").write_bytes(b"x" * 1024)
    set_folders(c, lib / "Movies", lib / "TV", lib / "Anime", staging)
    rid = c.get("/api/v1/libraries").json()["new_rule_id"]
    assert c.post(f"/api/v1/watch-rules/{rid}/scan?wait=true").status_code == 202
    run(c)
    fid = all_plans(c)[0]["file_id"]
    return lib, fid


def _wait(pred, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.02)
    return False


def test_media_server_refresh_and_webhook_are_called(config_dir, monkeypatch, tmp_path):
    import mediamaster.post as post

    monkeypatch.setattr(post, "DEBOUNCE", 0.05)
    c, _world = make_client(monkeypatch)
    lib = tmp_path / "lib"
    with c, FakePostServer(plex_sections=[("1", "/mnt/user/lib/Movies"), ("2", "/mnt/user/lib/TV")]) as srv:
        setup_admin(c)
        r = c.put("/api/v1/media-servers", json={"plex": {"enabled": True, "url": srv.url}})
        assert r.status_code == 400 and "token" in r.json()["detail"]
        r = c.put("/api/v1/media-servers", json={
            "plex": {"enabled": True, "url": srv.url + "/", "token": PLEX_TOKEN,
                     "path_from": str(tmp_path), "path_to": "/mnt/user"},
            "jellyfin": {"enabled": True, "url": srv.url, "token": JF_KEY},
            "emby": {"enabled": True, "url": srv.url, "token": EMBY_KEY}})
        assert r.status_code == 200, r.text
        body = r.json()
        assert all(s["token"] == "entered" for s in body["servers"])
        assert PLEX_TOKEN not in r.text and JF_KEY not in r.text  # never echoed
        for kind in ("plex", "jellyfin", "emby"):
            t = c.post(f"/api/v1/media-servers/{kind}/test").json()
            assert t["ok"], (kind, t)
        r = c.put("/api/v1/webhook", json={"enabled": True, "url": srv.url + "/hook",
                                            "events": ["applied", "needs_review", "failed"]})
        assert r.status_code == 200 and r.json()["url"] == "entered" and "/hook" not in r.text
        assert c.post("/api/v1/webhook/test").json()["ok"]
        srv.requests.clear()

        lib, fid = _apply_one_movie(c, tmp_path)
        r = say_so(c, "/api/v1/plans/apply", json={"file_ids": [fid]})
        assert r.status_code == 200 and r.json()["applied"] == 1, r.text
        dst_dir = lib / "Movies" / "Godzilla (1954)"
        assert _wait(lambda: srv.find("GET", "/library/sections/1/refresh")
                     and srv.find("POST", "/Library/Media/Updated")
                     and srv.find("POST", "/emby/Library/Media/Updated")
                     and any(h["body"]["event"] == "applied" for h in srv.find("POST", "/hook")))
        plex = srv.find("GET", "/library/sections/1/refresh")
        assert len(plex) == 1 and plex[0]["query"]["path"] == "/mnt/user/lib/Movies/Godzilla (1954)"
        assert plex[0]["headers"]["x-plex-token"] == PLEX_TOKEN
        jf = srv.find("POST", "/Library/Media/Updated")[0]
        assert jf["body"] == {"Updates": [{"Path": str(dst_dir), "UpdateType": "Created"}]}
        assert f'Token="{JF_KEY}"' in jf["headers"]["authorization"]
        emby = srv.find("POST", "/emby/Library/Media/Updated")[0]
        assert emby["headers"]["x-emby-token"] == EMBY_KEY
        hook = next(h for h in srv.find("POST", "/hook") if h["body"]["event"] == "applied")
        assert hook["body"]["count"] == 1 and hook["body"]["files"][0]["dst"].endswith("Godzilla (1954).mkv")
        # The card shows the last result per server.
        servers = {s["kind"]: s for s in c.get("/api/v1/media-servers").json()["servers"]}
        assert servers["plex"]["last"]["ok"] and "1 folder" in servers["plex"]["last"]["message"]
        # A needs-you file fires the needs_review webhook once.
        srv.requests.clear()
        staging = tmp_path / "staging"
        (staging / "zzqx.unknown.title.2031.mkv").write_bytes(b"y" * 1024)
        rid = c.get("/api/v1/libraries").json()["new_rule_id"]
        c.post(f"/api/v1/watch-rules/{rid}/scan?wait=true")
        run(c)
        assert _wait(lambda: any(h["body"]["event"] == "needs_review" for h in srv.find("POST", "/hook")))
        # No refresh for a needs-you file.
        assert not srv.find("GET", "/library/sections/1/refresh")


def test_refresh_batches_and_bad_token(config_dir, monkeypatch, tmp_path):
    """Many sorted files in one batch: one call per server per folder set, not one per file;
    a refused token is reported in plain words."""
    import asyncio

    import mediamaster.post as post
    from mediamaster.db import new_session

    with FakePostServer(plex_sections=[("1", "/lib")]) as srv:
        c, _world = make_client(monkeypatch)
        with c:
            setup_admin(c)
            c.put("/api/v1/media-servers", json={
                "plex": {"enabled": True, "url": srv.url, "token": "wrong"},
                "jellyfin": {"enabled": True, "url": srv.url, "token": JF_KEY}})
            n = post.Notifier(new_session, debounce=0.01)
            n.reload()
            loop = asyncio.new_event_loop()
            try:
                n.bind(loop)
                n.record("applied", [{"id": i, "path": f"/s/{i}", "dst": f"/lib/Show/Season 01/e{i}.mkv"}
                                     for i in range(300)])
                n.record("applied", [{"id": 999, "path": "/s/x", "dst": "/lib/Film (2000)/Film (2000).mkv"}])
                loop.run_until_complete(asyncio.sleep(0.05))
                loop.run_until_complete(n._task)
            finally:
                loop.close()
        jf = srv.find("POST", "/Library/Media/Updated")
        assert len(jf) == 1
        assert [u["Path"] for u in jf[0]["body"]["Updates"]] == ["/lib/Film (2000)", "/lib/Show/Season 01"]
        assert not n.status["plex"]["ok"] and "refused the token" in n.status["plex"]["message"]
        assert len(srv.find("GET", "/library/sections")) == 1  # no refresh after a refusal


def test_nothing_is_sent_when_nothing_is_set_up(config_dir, monkeypatch, tmp_path):
    import mediamaster.post as post

    monkeypatch.setattr(post, "DEBOUNCE", 0.01)
    c, _world = make_client(monkeypatch)
    with c:
        setup_admin(c)
        n = post.get_notifier()
        assert n is not None and n.active is False
        n.record("applied", [{"id": 1, "path": "/a", "dst": "/b/c.mkv"}])
        assert not any(n._pending.values())


def test_server_path_mapping():
    from mediamaster.post import server_path

    cfg = {"path_from": "/data", "path_to": "/mnt/user/data"}
    assert server_path("/data/Movies/X (2000)", cfg) == "/mnt/user/data/Movies/X (2000)"
    assert server_path("/database/Y", cfg) == "/database/Y"
    assert server_path("/data", cfg) == "/mnt/user/data"
    assert server_path("/data/Movies", {"path_from": "/", "path_to": "/srv"}) == "/srv/data/Movies"
    assert server_path("/data/Movies", {}) == "/data/Movies"


# --- nightly maintenance (SPEC §3.1 retention) ---------------------------------------------


def test_maintenance_prunes_old_rows(app_client):
    from datetime import datetime

    from mediamaster.db import new_session
    from mediamaster.maintenance import prune, seconds_until_next
    from mediamaster.models import DeletionAudit, Job, JournalOp, utcnow

    now = utcnow()
    with new_session() as db:
        old, new = now - timedelta(days=181), now - timedelta(days=10)
        for at, batch in ((old, "old"), (new, "new")):  # Phase 8: whole changes only
            db.add(JournalOp(batch=batch, op="move", src="/a", dst="/b", status="done", created_at=at))
            db.add(DeletionAudit(at=at, path="/x", size=1, hash="h", keeper_path="/k", mode="deleted"))
        db.add(Job(kind="scan", status="done", created_at=now - timedelta(days=15)))
        db.add(Job(kind="scan", status="done", created_at=now - timedelta(days=2)))
        db.commit()
        out = prune(db, now)
        assert out["journal"] == out["audit"] == 0 and out["jobs"] == 1
        assert db.query(JournalOp).count() == db.query(DeletionAudit).count() == 2
    t = datetime(2026, 1, 1, 1, 0)
    assert seconds_until_next(t, 0) == 2.5 * 3600
    assert seconds_until_next(t.replace(hour=4), 0) == 23.5 * 3600
    assert seconds_until_next(t, t.timestamp() - 3600) == 26.5 * 3600  # ran an hour ago


def test_settings_cards_endpoints_need_login(config_dir):
    from fastapi.testclient import TestClient

    from mediamaster.app import create_app

    with TestClient(create_app()) as c:
        for path in ("/api/v1/routing-rules", "/api/v1/media-servers", "/api/v1/webhook"):
            assert c.get(path).status_code == 401, path
