"""Keyless TVmaze and local IMDb metadata preview contract tests."""
import asyncio
import gzip

import httpx
import pytest
import respx

from mediamaster.sources.base import Kind, SourcePaused
from mediamaster.sources.catalogue import SOURCES
from mediamaster.sources.imdb import import_datasets
from sources_util import BASES, FakeClock, make_scheduler


def tv_show():
    return {'id': 169, 'name': 'Breaking Bad', 'premiered': '2008-01-20',
            'status': 'Ended', 'runtime': 47, 'externals': {'imdb': 'tt0903747'},
            '_embedded': {'episodes': [
                {'season': 1, 'number': 1, 'name': 'Pilot', 'airdate': '2008-01-20', 'runtime': 58},
                {'season': 1, 'number': 2, 'name': "Cat's in the Bag...", 'airdate': '2008-01-27', 'runtime': 48},
                {'season': 0, 'number': None, 'name': 'Special', 'airdate': None, 'runtime': 10},
            ]}}


def install_movie(tmp_path):
    basics = tmp_path / 'title.basics.tsv.gz'
    episodes = tmp_path / 'title.episode.tsv.gz'
    basics.write_bytes(gzip.compress(
        b'tconst\ttitleType\tprimaryTitle\toriginalTitle\tisAdult\tstartYear\truntimeMinutes\n'
        b'tt0111161\tmovie\tThe Shawshank Redemption\tThe Shawshank Redemption\t0\t1994\t142\n'
        b'tt0903747\ttvSeries\tBreaking Bad\tBreaking Bad\t0\t2008\t47\n'))
    episodes.write_bytes(gzip.compress(b'tconst\tparentTconst\tseasonNumber\tepisodeNumber\n'))
    index = tmp_path / 'imdb.sqlite3'
    import_datasets(basics, episodes, index)
    return index


def test_tv_and_movie_preview_routes_require_login(client):
    for url in ('/api/v1/tv-scraper/search?q=Breaking%20Bad',
                '/api/v1/movie-scraper/search?q=Shawshank'):
        assert client.get(url).status_code == 401
    assert client.post('/api/v1/tv-scraper/169').status_code == 401
    assert client.post('/api/v1/movie-scraper/tt0111161').status_code == 401


def test_tv_search_and_preview_reuse_one_embedded_show_request_and_cache(client, admin):
    with respx.mock(assert_all_mocked=True) as net:
        search = net.get(BASES['tvmaze'] + '/search/shows').respond(200, json=[
            {'score': 1, 'show': {'id': 169, 'name': 'Breaking Bad', 'premiered': '2008-01-20'}}])
        show = net.get(BASES['tvmaze'] + '/shows/169').respond(200, json=tv_show())
        found = client.get('/api/v1/tv-scraper/search?q=Breaking%20Bad')
        assert found.status_code == 200, found.text
        assert found.json()['items'][0]['ext_id'] == '169'
        first = client.post('/api/v1/tv-scraper/169')
        assert first.status_code == 200, first.text
        data = first.json()
        assert data['series']['title'] == 'Breaking Bad'
        assert data['seasons'][0]['number'] == 1
        assert [(e['season'], e['episode'], e['title']) for e in data['episodes']] == [
            (1, 1, 'Pilot'), (1, 2, "Cat's in the Bag...")]
        assert data['source_url'].endswith('/shows/169')
        assert client.post('/api/v1/tv-scraper/169').status_code == 200
        assert show.call_count == 1 and search.call_count == 1


def test_tv_rejects_bad_ids_and_upstream_429(client, admin):
    assert client.post('/api/v1/tv-scraper/-1').status_code == 422
    with respx.mock(assert_all_mocked=True) as net:
        net.get(BASES['tvmaze'] + '/search/shows').respond(429, headers={'Retry-After': '60'})
        assert client.get('/api/v1/tv-scraper/search?q=RateLimitExample').status_code == 429


def test_movie_uses_read_only_local_index_and_rejects_tv_ids(client, admin, tmp_path, monkeypatch):
    from mediamaster.sources import imdb
    index = install_movie(tmp_path)
    monkeypatch.setattr(imdb, 'index_path', lambda: index)
    before = index.read_bytes()
    found = client.get('/api/v1/movie-scraper/search?q=The%20Shawshank%20Redemption')
    assert found.status_code == 200, found.text
    assert found.json()['items'][0]['ext_id'] == 'tt0111161'
    preview = client.post('/api/v1/movie-scraper/tt0111161')
    assert preview.status_code == 200, preview.text
    assert preview.json()['movie']['title'] == 'The Shawshank Redemption'
    assert preview.json()['movie']['runtime_minutes'] == 142
    assert preview.json()['source_url'] == 'https://www.imdb.com/title/tt0111161/'
    assert client.post('/api/v1/movie-scraper/tt0903747').status_code == 404
    assert client.post('/api/v1/movie-scraper/169').status_code == 422
    assert before == index.read_bytes()


def test_tv_and_anime_share_nonburst_scheduler(tmp_path):
    from mediamaster.sources.anime_scraper import AnimeScraperProvider
    from mediamaster.sources.tvmaze import TvmazeProvider
    clock = FakeClock()
    starts = []
    active = 0
    maximum = 0
    async def respond(request):
        nonlocal active, maximum
        starts.append(clock.now())
        active += 1
        maximum = max(maximum, active)
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        active -= 1
        return httpx.Response(200, json=[])
    scheduler = make_scheduler(tmp_path / 'limiter.db', clock=clock,
                               transport=httpx.MockTransport(respond))
    tv = TvmazeProvider(scheduler, BASES['tvmaze'])
    anime = AnimeScraperProvider(scheduler, BASES['tvmaze'])
    async def run():
        await asyncio.gather(*(p.search(f'Title {i}', None, Kind.SERIES)
                               for i, p in enumerate([tv, anime] * 6)))
        await scheduler.close()
    asyncio.run(run())
    assert maximum == 1
    assert len(starts) == 12
    assert all(b - a >= 2.0 for a, b in zip(starts, starts[1:]))
    assert SOURCES['tvmaze'].concurrency == 1
    assert SOURCES['tvmaze'].spacing >= 2.0


def test_existing_matching_pipeline_uses_keyless_tv_and_movie(tmp_path):
    from mediamaster.organize.identify import FileClaim, GroupInput, Identifier
    from mediamaster.pipeline.parse import parse_path
    from mediamaster.sources.imdb import ImdbProvider
    from mediamaster.sources.tvmaze import TvmazeProvider

    index = install_movie(tmp_path)
    scheduler = make_scheduler(tmp_path / 'tv.db')
    with respx.mock(assert_all_mocked=True) as net:
        net.get(BASES['tvmaze'] + '/search/shows').respond(200, json=[
            {'score': 1, 'show': {'id': 169, 'name': 'Breaking Bad', 'premiered': '2008-01-20'}}])
        net.get(BASES['tvmaze'] + '/shows/169').respond(200, json=tv_show())

        async def match():
            series_path = parse_path('Breaking Bad S01E01.mkv', [])
            film_path = parse_path('The Shawshank Redemption (1994).mkv', [])
            tv = await Identifier([TvmazeProvider(scheduler, BASES['tvmaze'])]).resolve(
                GroupInput('tv', series_path.title, series_path.year, [FileClaim(1, series_path)]))
            movie = await Identifier([ImdbProvider(index)]).resolve(
                GroupInput('movie', film_path.title, film_path.year, [FileClaim(2, film_path)]))
            return tv, movie

        tv, movie = asyncio.run(match())
    assert tv.status == 'matched', tv.reason
    assert tv.details.source == 'tvmaze'
    assert (tv.placements[1].season, tv.placements[1].episodes, tv.placements[1].episode_title) == (1, [1], 'Pilot')
    assert movie.status == 'matched', movie.reason
    assert movie.details.source == 'imdb' and movie.details.title == 'The Shawshank Redemption'
