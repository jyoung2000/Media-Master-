"""Synthetic API fixtures exercise anime filtering and the real naming pipeline."""
import asyncio

import pytest
import respx

from mediamaster.sources.base import Kind, NotFound, NotReachable
from sources_util import BASES, make_scheduler


def show(ident=1121, anime=True):
    return {'id': ident, 'name': 'Cowboy Bebop', 'type': 'Animation' if anime else 'Scripted',
            'genres': ['Anime', 'Science-Fiction'] if anime else ['Science-Fiction'],
            'premiered': '1998-10-24', 'status': 'Ended', 'runtime': 24,
            'externals': {'thetvdb': 76885, 'imdb': 'tt0213338'},
            '_embedded': {'episodes': [
                {'season': 1, 'number': 1, 'name': 'Asteroid Blues', 'airdate': '1998-10-24', 'runtime': 24},
                {'season': 1, 'number': 2, 'name': 'Stray Dog Strut', 'airdate': '1998-10-31', 'runtime': 24},
            ]}}


def provider(tmp_path):
    from mediamaster.sources.anime_scraper import AnimeScraperProvider
    scheduler = make_scheduler(tmp_path / 'anime.db')
    return scheduler, AnimeScraperProvider(scheduler, BASES['tvmaze'])


def test_filters_live_action_and_uses_shared_cache(tmp_path):
    sched, p = provider(tmp_path)
    with respx.mock(assert_all_mocked=True) as net:
        route = net.get(BASES['tvmaze'] + '/search/shows').respond(200, json=[
            {'show': show(39892, False), 'score': 1}, {'show': show(), 'score': 1}])
        async def go():
            one = await p.search('Cowboy Bebop', 1998, Kind.SERIES)
            two = await p.search('Cowboy Bebop', 1998, Kind.SERIES)
            return one, two
        a, b = asyncio.run(go())
        assert [(c.source, c.ext_id) for c in a] == [('anime_scraper', '1121')]
        assert a == b and route.call_count == 1
        assert asyncio.run(p.search('Movie', None, Kind.MOVIE)) == []


def test_native_seasons_titles_and_cross_ids(tmp_path):
    _, p = provider(tmp_path)
    with respx.mock(assert_all_mocked=True) as net:
        route = net.get(BASES['tvmaze'] + '/shows/1121').respond(200, json=show())
        async def go():
            return await p.details('1121'), await p.episodes('1121')
        detail, episodes = asyncio.run(go())
        assert detail.source == 'anime_scraper' and detail.season_count == 1
        assert detail.external_ids == {'tvmaze': '1121', 'tvdb': '76885', 'imdb': 'tt0213338'}
        assert [(e.season, e.episode, e.title) for e in episodes] == [
            (1, 1, 'Asteroid Blues'), (1, 2, 'Stray Dog Strut')]
        assert route.call_count == 1


def test_refuses_live_action_details_and_missing_episode_numbers(tmp_path):
    _, p = provider(tmp_path)
    with respx.mock(assert_all_mocked=True) as net:
        route = net.get(BASES['tvmaze'] + '/shows/1121').respond(200, json=show(anime=False))
        with pytest.raises(NotFound):
            asyncio.run(p.details('1121'))


def test_refuses_incomplete_episode_numbering(tmp_path):
    _, p = provider(tmp_path)
    body = show()
    body['_embedded']['episodes'][1]['number'] = 4
    with respx.mock(assert_all_mocked=True) as net:
        net.get(BASES['tvmaze'] + '/shows/1121').respond(200, json=body)
        with pytest.raises(NotReachable):
            asyncio.run(p.episodes('1121'))


def test_scraper_primary_drives_anime_matching_and_title_placement(tmp_path):
    from mediamaster.organize.pipeline import resolve_anime_group
    from mediamaster.organize.identify import FileClaim, GroupInput
    from mediamaster.pipeline.parse import parse_path
    from mediamaster.sources.local import LocalAnimeProvider
    from mediamaster.db import new_session, init_db, dispose_db
    from mediamaster.settings_store import set_setting

    init_db(tmp_path / 'pipeline.db')
    with new_session() as db:
        set_setting(db, 'anime_episode_titles', True)
        db.commit()
    _, p = provider(tmp_path)
    group = GroupInput('anime', 'Cowboy Bebop', 1998, [FileClaim(1, parse_path('[Group] Cowboy Bebop - 01.mkv', []))])
    with respx.mock(assert_all_mocked=True) as net:
        net.get(BASES['tvmaze'] + '/search/shows').respond(200, json=[{'show': show(), 'score': 1}])
        net.get(BASES['tvmaze'] + '/shows/1121').respond(200, json=show())
        result = asyncio.run(resolve_anime_group(new_session, [p, LocalAnimeProvider(new_session)], group))
        assert result.status == 'matched', result.reason
        assert result.details.source == 'anime_scraper'
        assert (result.placements[1].season, result.placements[1].episodes, result.placements[1].episode_title) == (1, [1], 'Asteroid Blues')
    dispose_db()


def test_preview_routes_are_authenticated_and_return_source_numbering(client, admin):
    with respx.mock(assert_all_mocked=True) as net:
        net.get(BASES['tvmaze'] + '/search/shows').respond(200, json=[{'show': show(), 'score': 1}])
        route = net.get(BASES['tvmaze'] + '/shows/1121').respond(200, json=show())
        result = client.get('/api/v1/anime-scraper/search?q=Cowboy%20Bebop')
        assert result.status_code == 200 and result.json()['items'][0]['ext_id'] == '1121'
        result = client.post('/api/v1/anime-scraper/1121')
        assert result.status_code == 200, result.text
        assert result.json()['numbering'] == 'TVmaze seasons'
        assert result.json()['seasons'] == [{'number': 1, 'episodes': 2,
                                           'first_air_date': '1998-10-24', 'last_air_date': '1998-10-31'}]
        assert route.call_count == 1
        assert client.post('/api/v1/anime-scraper/1121').status_code == 200
        assert route.call_count == 1
    client.post('/api/v1/auth/logout')
    assert client.get('/api/v1/anime-scraper/search?q=anime').status_code == 401
    assert client.post('/api/v1/anime-scraper/1121').status_code == 401


def test_scraped_metadata_is_persisted_for_naming(client, admin):
    from mediamaster.db import new_session
    from mediamaster.organize.pipeline import save_identity, identity_details

    _, p = provider_for_client()
    with respx.mock(assert_all_mocked=True) as net:
        net.get(BASES['tvmaze'] + '/shows/1121').respond(200, json=show())
        async def get():
            return await p.details('1121'), await p.episodes('1121')
        details, episodes = asyncio.run(get())
    with new_session() as db:
        identity = save_identity(db, 'anime', details, episodes)
        db.commit()
        saved, eps = identity_details(db, identity)
        assert saved.title == 'Cowboy Bebop' and eps[0].title == 'Asteroid Blues'


def provider_for_client():
    from mediamaster.sources.anime_scraper import AnimeScraperProvider
    from mediamaster.sources.scheduler import Scheduler
    from mediamaster.db import new_session
    from sources_util import FakeClock
    sched = Scheduler(new_session, clock=FakeClock())
    return sched, AnimeScraperProvider(sched, BASES['tvmaze'])

