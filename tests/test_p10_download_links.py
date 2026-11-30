"""Phase 10 part 3: download and source links (plan §8.8). A file in a configured folder, generated
bytes, under tmp_path."""

from __future__ import annotations

import json

import pytest

from mediamaster.db import new_session
from mediamaster.filemgr import links as LK
from mediamaster.models import Identity, LibraryRoot, Match, MediaFile, utcnow


@pytest.fixture
def lib(client, admin, tmp_path):
    root = tmp_path / "Movies"
    root.mkdir()
    data = bytes(range(256)) * 40  # 10,240 bytes
    f = root / "Café Film (2001).mkv"
    f.write_bytes(data)
    outside = tmp_path / "outside.mkv"
    outside.write_bytes(b"x" * 10)
    now = utcnow()
    with new_session() as s:
        s.add(LibraryRoot(category="movie", path=str(root), organize_in_place=True, deletions_allowed=False))
        m = MediaFile(path=str(f), unit_path=str(f), unit_kind="file", role="video", dev=f.stat().st_dev,
                      inode=f.stat().st_ino, size=len(data), mtime=f.stat().st_mtime, state="applied",
                      first_seen_at=now, last_seen_at=now, updated_at=now)
        o = MediaFile(path=str(outside), unit_path=str(outside), unit_kind="file", role="video",
                      dev=outside.stat().st_dev, inode=outside.stat().st_ino, size=10,
                      mtime=outside.stat().st_mtime, state="applied", first_seen_at=now, last_seen_at=now,
                      updated_at=now)
        s.add_all([m, o])
        s.commit()
        ids = {"file": m.id, "outside": o.id}
    return {"data": data, "ids": ids, "file": f, "root": root}


def test_download_headers_attachment_and_filename_star(client, lib):
    r = client.get(f"/api/v1/files/{lib['ids']['file']}/download")
    assert r.status_code == 200
    cd = r.headers["content-disposition"]
    assert cd.startswith("attachment; ")
    assert 'filename="Caf? Film (2001).mkv"' in cd or 'filename="Caf_ Film (2001).mkv"' in cd or 'filename="Caf' in cd
    assert "filename*=UTF-8''Caf%C3%A9%20Film%20%282001%29.mkv" in cd
    assert r.content == lib["data"]


def test_range_gives_206(client, lib):
    r = client.get(f"/api/v1/files/{lib['ids']['file']}/download", headers={"Range": "bytes=100-199"})
    assert r.status_code == 206
    assert r.headers["content-range"] == f"bytes 100-199/{len(lib['data'])}"
    assert r.content == lib["data"][100:200]
    r = client.get(f"/api/v1/files/{lib['ids']['file']}/download", headers={"Range": "bytes=-16"})
    assert r.status_code == 206 and r.content == lib["data"][-16:]
    r = client.get(f"/api/v1/files/{lib['ids']['file']}/download", headers={"Range": "bytes=999999-"})
    assert r.status_code == 416


def test_unknown_id_404(client, lib):
    assert client.get("/api/v1/files/999999/download").status_code == 404


def test_path_outside_roots_refused(client, lib):
    r = client.get(f"/api/v1/files/{lib['ids']['outside']}/download")
    assert r.status_code == 403


def test_source_url_builders():
    assert LK.tmdb_movie(603) == "https://www.themoviedb.org/movie/603"
    assert LK.tmdb_series(1396) == "https://www.themoviedb.org/tv/1396"
    assert LK.tmdb_episode(1396, 1, 3) == "https://www.themoviedb.org/tv/1396/season/1/episode/3"
    assert LK.tvmaze_series(82) == "https://www.tvmaze.com/shows/82"
    assert LK.tvmaze_episode(1001) == "https://www.tvmaze.com/episodes/1001"
    assert LK.tvdb_series(81189) == "https://thetvdb.com/dereferrer/series/81189"
    assert LK.imdb_title("tt0133093") == "https://www.imdb.com/title/tt0133093/"
    assert LK.anilist_anime(1535) == "https://anilist.co/anime/1535"
    assert LK.anidb_anime(69) == "https://anidb.net/anime/69"
    assert LK.mal_anime(1535) == "https://myanimelist.net/anime/1535"
    assert LK.kitsu_anime(1376) == "https://kitsu.app/anime/1376"
    # a bad id gives nothing: no path, no quote, no scheme
    assert LK.tmdb_series("1/../../x") is None
    assert LK.imdb_title("https://evil.example") is None


def test_non_http_value_never_returned(client, lib, tmp_path):
    """A stored id that is a URL or script is never turned into a link."""
    with new_session() as s:
        ident = Identity(category="movie", kind="movie", source="tmdb", ext_id="1", title="T",
                         external_ids=json.dumps({"tmdb": "javascript:alert(1)", "imdb": "http://x.example/tt1",
                                                  "anilist": "1535"}), episodes_loaded=False,
                         updated_at=utcnow())
        s.add(ident)
        s.flush()
        s.add(Match(media_file_id=lib["ids"]["file"], identity_id=ident.id, season=None, episodes="[]",
                    score=90, method="test", decided_by="user"))
        s.commit()
    with new_session() as s:
        m = s.get(MediaFile, lib["ids"]["file"])
        out = LK.links_for(s, m)
    urls = [x["url"] for x in out]
    assert all(u.startswith("https://") for u in urls)
    assert not any("javascript" in u or "evil" in u or "x.example" in u for u in urls)
    assert "https://anilist.co/anime/1535" in urls
