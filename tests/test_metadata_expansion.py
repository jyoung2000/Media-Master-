from pathlib import Path
from xml.etree import ElementTree

from mediamaster.sources.catalogue import SOURCES


ROOT = Path(__file__).resolve().parents[1]


def test_credential_links_and_keyless_docs():
    assert all(s.setup_url.startswith('https://') for s in SOURCES.values() if s.categories)
    assert {sid for sid in ('imdb', 'trakt', 'moviemeter') if SOURCES[sid].built} == {
        'imdb', 'trakt', 'moviemeter',
    }
    assert not SOURCES['imdb'].needs_key


def test_sources_api_includes_registration_links(client, admin):
    view = client.get('/api/v1/sources').json()
    keys = {row['id']: row['setup_url'] for row in view['keys']}
    assert keys['trakt'] == 'https://developer.trakt.tv/apps'
    assert keys['moviemeter'] == 'https://www.moviemeter.nl/site/registerclient'
    assert keys['tmdb'] == 'https://www.themoviedb.org/settings/api'
    movie = {row['id']: row for row in view['categories']['movie']}
    assert movie['imdb']['setup_url'].endswith('/non-commercial-datasets/')
    assert not movie['trakt']['enabled'] and not movie['moviemeter']['enabled']


def test_brand_assets_match_template_and_tab():
    public = ROOT / 'frontend/public'
    assert (public / 'mediamaster-icon.png').read_bytes().startswith(b'\x89PNG\r\n\x1a\n')
    assert (public / 'favicon.ico').read_bytes().startswith(b'\0\0\1\0')
    assert '/favicon.svg' in (ROOT / 'frontend/index.html').read_text(encoding='utf-8')
    assert ElementTree.parse(ROOT / 'unraid/mediamaster.xml').findtext('Icon').endswith('/frontend/public/mediamaster-icon.png')


def test_imdb_import_search_details_and_episodes(tmp_path):
    import asyncio
    import gzip

    from mediamaster.sources.base import Kind
    from mediamaster.sources.imdb import ImdbProvider, import_datasets

    basics = tmp_path / 'title.basics.tsv.gz'
    episodes = tmp_path / 'title.episode.tsv.gz'
    basics.write_bytes(gzip.compress(
        b'tconst\ttitleType\tprimaryTitle\toriginalTitle\tisAdult\tstartYear\truntimeMinutes\n'
        b'tt0000001\tmovie\tA Movie\tThe Original\t0\t2005\t90\n'
        b'tt0000002\ttvMiniSeries\tA Show\tA Show\t0\t2010\t50\n'
        b'tt0000003\ttvEpisode\tPilot\tPilot\t0\t2010\t45\n'))
    episodes.write_bytes(gzip.compress(
        b'tconst\tparentTconst\tseasonNumber\tepisodeNumber\n'
        b'tt0000003\ttt0000002\t1\t1\n'))
    index = tmp_path / 'imdb.sqlite3'
    assert import_datasets(basics, episodes, index) == (2, 1)

    async def check():
        provider = ImdbProvider(index)
        await provider.test()
        match, = await provider.search('the ORIGINAL', 2005, Kind.MOVIE)
        assert match.title == 'A Movie'
        assert (await provider.details(match.ext_id)).runtime_minutes == 90
        assert not await provider.search('a movie', 2010, Kind.MOVIE)
        episode, = await provider.episodes('tt0000002')
        assert (episode.season, episode.episode, episode.title) == (1, 1, 'Pilot')
        assert await provider.external_ids(match.ext_id) == {'imdb': 'tt0000001'}

    asyncio.run(check())


def test_new_credential_fields_are_encrypted_across_app_lifespans(config_dir):
    import sqlite3
    from contextlib import closing

    import respx
    from fastapi.testclient import TestClient

    from mediamaster.app import create_app
    from mediamaster.sources.secrets import _fernets

    values = {'trakt': 'fixture-trakt-only', 'moviemeter': 'fixture-moviemeter-only'}
    with TestClient(create_app()) as app:
        assert app.post('/api/v1/auth/login', json={'username': 'admin', 'password': 'admin'}).status_code == 204
        for sid, value in values.items():
            reply = app.put(f'/api/v1/sources/{sid}/credentials', json={'fields': {'api_key': value}})
            assert reply.status_code == 200 and value not in reply.text
    with closing(sqlite3.connect(config_dir / 'mediamaster.db')) as db:
        stored = db.execute('SELECT data FROM source_credential').fetchall()
        assert len(stored) == 2 and not any(value in str(stored) for value in values.values())
    assert (config_dir / 'secret.key').is_file()
    _fernets.pop(config_dir / 'secret.key', None)
    with TestClient(create_app()) as app, respx.mock(assert_all_mocked=True) as net:
        assert app.post('/api/v1/auth/login', json={'username': 'admin', 'password': 'admin'}).status_code == 204
        trakt = net.get('https://api.trakt.tv/search/movie').respond(200, json=[])
        movies = net.get('https://www.moviemeter.nl/api/film/5208').respond(200, json={'title': 'Test title'})
        for sid, value in values.items():
            reply = app.post(f'/api/v1/sources/{sid}/test')
            assert reply.json()['ok'] and value not in reply.text
        assert trakt.calls.last.request.headers['trakt-api-key'] == values['trakt']
        assert movies.calls.last.request.url.params['api_key'] == values['moviemeter']
