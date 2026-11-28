"""Phase 6 review fixes (orchestrator review of 3841c06). Each test failed on that commit.

1 primary audio = first audio track only · 2 cropped 4K by width · 3 refresh never drops
folders · 4 unusable addresses and per-target failures · 5 typed media-server body ·
6 routing folders inside watched folders or other rule folders.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from fake_post_server import EMBY_KEY, JF_KEY, PLEX_TOKEN, FakePostServer
from organize_util import make_client, set_folders, setup_admin


# --- 1. primary audio --------------------------------------------------------------------


def _summ(streams, w=1920, h=1080):
    from mediamaster.media import summarize

    return summarize({"format": {"duration": "1", "format_name": "matroska"},
                      "streams": [{"codec_type": "video", "width": w, "height": h}, *streams]})


def _facts_from(media, category="movie"):
    from mediamaster.organize.routing import facts_for

    db = SimpleNamespace(scalars=lambda *_a, **_k: [])
    from mediamaster.organize.language import file_languages

    m = SimpleNamespace(id=1, path="/x/Film.mkv", media_info=None)
    langs = file_languages(db, m, media)
    ident = SimpleNamespace(category=category, certification=None, collection=None)
    return facts_for(ident, SimpleNamespace(resolution=None), media, langs)


def _rule(**kw):
    return {"enabled": True, "category": "movie", "path": "/x", "anime": None, "kids": False,
            "uhd": False, "audio_in": [], "audio_not_in": [], "collection": False, **kw}


def test_untagged_first_audio_track_is_unknown_primary():
    from mediamaster.organize.routing import matches

    for first in ({"codec_type": "audio"}, {"codec_type": "audio", "tags": {"language": "und"}}):
        f = _facts_from(_summ([first, {"codec_type": "audio", "tags": {"language": "fra"}}]))
        assert f["audio"] is None
        assert not matches(_rule(audio_in=["fra"]), "movie", f)
        assert not matches(_rule(audio_not_in=["eng"]), "movie", f)
    f = _facts_from(_summ([{"codec_type": "audio", "tags": {"language": "fre"}},
                           {"codec_type": "audio", "tags": {"language": "eng"}}]))
    assert f["audio"] == "fra" and matches(_rule(audio_in=["fra"]), "movie", f)


def test_rows_probed_before_the_fix_are_not_guessed():
    # An old cached summary: audio_langs without the first-track field.
    old = {"duration": 1.0, "width": 1920, "height": 1080, "resolution": "1080p",
           "audio_langs": ["fra"], "sub_langs": [], "has_video": True}
    assert _facts_from(old)["audio"] is None


def test_old_cached_summary_is_probed_again_for_language_routing(monkeypatch, tmp_path):
    from mediamaster import media
    from mediamaster.organize import libraries, plan

    f = tmp_path / "Film.mkv"
    f.write_bytes(b"x")
    calls = []
    monkeypatch.setattr(media, "probe_sync", lambda p: calls.append(p) or _summ(
        [{"codec_type": "audio", "tags": {"language": "fra"}}]))
    monkeypatch.setattr(libraries, "allowed_roots", lambda db: [tmp_path])
    import os

    st = os.stat(f)
    m = SimpleNamespace(path=str(f), probe_key=media.probe_key(st),
                        media_info='{"audio_langs": ["fra"], "width": 1920, "height": 1080}')
    info = plan.ensure_media(None, m)
    assert calls == [str(f)] and info["audio_primary"] == "fra"
    plan.ensure_media(None, m)
    assert len(calls) == 1  # probed once, then cached


# --- 2. cropped 4K ------------------------------------------------------------------------


@pytest.mark.parametrize("w,h,label", [
    (3840, 1600, "2160p"), (3840, 1608, "2160p"), (4096, 1716, "2160p"), (3840, 2160, "2160p"),
    (1920, 800, "1080p"), (1920, 1080, "1080p"), (1440, 1080, "1080p"), (1280, 534, "720p"),
    (720, 576, "576p"), (640, 360, "480p"),
])
def test_resolution_label_uses_width_too(w, h, label):
    assert _summ([], w, h)["resolution"] == label


def test_cropped_4k_routes_as_4k_probed_or_not():
    from mediamaster.organize.routing import facts_for, matches

    ident = SimpleNamespace(category="movie", certification=None, collection=None)
    for media in ({"width": 3840, "height": 1600}, {"width": 4096, "height": 1716}):
        f = facts_for(ident, SimpleNamespace(resolution="2160p"), media, None)
        assert f["uhd"] is True and matches(_rule(uhd=True), "movie", f)
    unprobed = facts_for(ident, SimpleNamespace(resolution="2160p"), {}, None)
    assert unprobed["uhd"] is True
    f = facts_for(ident, SimpleNamespace(resolution=None), {"width": 1920, "height": 800}, None)
    assert f["uhd"] is False


# --- 3. refresh never drops folders --------------------------------------------------------


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


async def _refresh(kind, cfg, folders):
    from mediamaster import post

    async with post.client() as http:
        return await post.refresh_server(http, kind, cfg, folders)


def test_jellyfin_and_emby_get_every_folder():
    folders = [f"/lib/Show {i:03d}/Season 01" for i in range(120)]
    with FakePostServer() as srv:
        for kind, key, path in (("jellyfin", JF_KEY, "/Library/Media/Updated"),
                                ("emby", EMBY_KEY, "/emby/Library/Media/Updated")):
            msg = _run(_refresh(kind, {"url": srv.url, "token": key}, folders))
            sent = [u["Path"] for r in srv.find("POST", path) for u in r["body"]["Updates"]]
            assert sorted(sent) == sorted(folders), kind
            assert "120 folders" in msg, msg


def test_plex_collapses_many_folders_and_never_drops_one():
    folders = [f"/lib/TV/Show {i:03d}/Season 01" for i in range(120)]
    with FakePostServer(plex_sections=[("2", "/lib/TV")]) as srv:
        msg = _run(_refresh("plex", {"url": srv.url, "token": PLEX_TOKEN}, folders))
        calls = srv.find("GET", "/library/sections/2/refresh")
        paths = [c["query"].get("path") for c in calls]
        # Every changed folder is covered by some refresh (a whole-section refresh covers all).
        for f in folders:
            assert any(p is None or f == p or f.startswith(p + "/") for p in paths), f
        assert len(calls) <= 20
        assert "120 changed folders" in msg or "120 folders" in msg, msg


# --- 4. unusable addresses, failures stay per target ---------------------------------------


@pytest.fixture
def app_client(config_dir, monkeypatch):
    c, _world = make_client(monkeypatch)
    with c:
        setup_admin(c)
        yield c


def test_unusable_address_is_refused_when_saving(app_client):
    for bad in ("http://192.168.1.10:port", "http://:32400", "http://host:99999", "http://exa mple.com"):
        r = app_client.put("/api/v1/media-servers", json={"plex": {"url": bad, "token": PLEX_TOKEN}})
        assert r.status_code == 400 and "address" in r.json()["detail"], (bad, r.text)
    r = app_client.put("/api/v1/webhook", json={"url": "https://hooks.example:abc/x"})
    assert r.status_code == 400


def test_test_button_answers_in_words_for_a_web_page_that_is_not_a_server(app_client):
    with FakePostServer() as srv:
        for kind, tok in (("plex", PLEX_TOKEN), ("jellyfin", JF_KEY)):
            r = app_client.put("/api/v1/media-servers", json={kind: {"url": srv.url + "/html", "token": tok}})
            assert r.status_code == 200, r.text
            t = app_client.post(f"/api/v1/media-servers/{kind}/test")
            assert t.status_code == 200 and t.json()["ok"] is False and "address" in t.json()["message"], t.text


def test_one_failing_server_never_stops_the_others(config_dir, monkeypatch):
    from mediamaster import post

    with FakePostServer(plex_sections=[("1", "/lib")]) as srv:
        n = post.Notifier(lambda: None, debounce=0.01)
        cfgs = {
            "plex": {"enabled": True, "url": "http://127.0.0.1:port", "token": "x", "path_from": "", "path_to": ""},
            "jellyfin": {"enabled": True, "url": "http://127.0.0.1:9", "token": JF_KEY, "path_from": "", "path_to": ""},
            "emby": {"enabled": True, "url": srv.url, "token": EMBY_KEY, "path_from": "", "path_to": ""},
        }
        hook = {"enabled": True, "url": srv.url + "/hook", "events": ["applied"]}
        monkeypatch.setattr(n, "_load", lambda: (cfgs, hook))
        n.active = True
        loop = asyncio.new_event_loop()
        try:
            n.bind(loop)
            n.record("applied", [{"id": 1, "path": "/s/a", "dst": "/lib/Film (2000)/Film (2000).mkv"}])
            loop.run_until_complete(asyncio.sleep(0.05))
            loop.run_until_complete(n._task)
            assert n._task.exception() is None
        finally:
            loop.close()
        assert srv.find("POST", "/emby/Library/Media/Updated")
        assert srv.find("POST", "/hook")
        assert n.status["plex"]["ok"] is False and n.status["jellyfin"]["ok"] is False
        assert n.status["emby"]["ok"] is True and n.status["webhook"]["ok"] is True


# --- 5. typed body -------------------------------------------------------------------------


def test_media_servers_body_is_validated(app_client):
    for body in ({"plex": "yes"}, {"plex": {"url": 5}}, {"plex": {"enabled": "maybe"}}, {"kodi": {}}):
        r = app_client.put("/api/v1/media-servers", json=body)
        assert r.status_code in (400, 422), (body, r.status_code, r.text)
    r = app_client.put("/api/v1/routing-rules",
                       json={"rules": [{"name": 5, "category": "movie", "uhd": True, "path": 7}]})
    assert r.status_code == 400


# --- 6. routing folders --------------------------------------------------------------------


def test_routing_folder_inside_a_watched_folder_or_another_rule_is_refused(app_client, tmp_path):
    c = app_client
    lib, staging = tmp_path / "lib", tmp_path / "staging"
    (staging / "routed").mkdir(parents=True)
    set_folders(c, lib / "Movies", lib / "TV", lib / "Anime", staging)
    (lib / "Movies 4K" / "Kids").mkdir(parents=True)
    r = c.put("/api/v1/routing-rules", json={"rules": [
        {"name": "4K", "category": "movie", "uhd": True, "path": str(staging / "routed")}]})
    assert r.status_code == 400 and "watched" in r.json()["detail"], r.text
    r = c.put("/api/v1/routing-rules", json={"rules": [
        {"name": "4K", "category": "movie", "uhd": True, "path": str(tmp_path)}]})
    assert r.status_code == 400, r.text  # contains the watched folder (and the libraries)
    r = c.put("/api/v1/routing-rules", json={"rules": [
        {"name": "4K", "category": "movie", "uhd": True, "path": str(lib / "Movies 4K")},
        {"name": "Kids", "category": "movie", "kids": True, "path": str(lib / "Movies 4K" / "Kids")}]})
    assert r.status_code == 400 and "inside" in r.json()["detail"], r.text
    r = c.put("/api/v1/routing-rules", json={"rules": [
        {"name": "4K", "category": "movie", "uhd": True, "path": str(lib / "Movies 4K")},
        {"name": "4K French", "category": "movie", "uhd": True, "audio_in": ["fra"], "path": str(lib / "Movies 4K")}]})
    assert r.status_code == 200, r.text  # two rules may share one folder
