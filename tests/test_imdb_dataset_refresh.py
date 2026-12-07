from datetime import UTC, datetime
import gzip
from pathlib import Path
from types import SimpleNamespace

import pytest

from mediamaster import imdb_dataset as imdb
from mediamaster.activity.runner import runner
from mediamaster.sources.scheduler import Scheduler


@pytest.fixture
def upstream(monkeypatch):
    bodies = dict(zip(imdb.FILES, map(gzip.compress, [
        b'tconst\ttitleType\tprimaryTitle\toriginalTitle\tisAdult\tstartYear\truntimeMinutes\n'
        b'tt0133093\tmovie\tThe Matrix\tThe Matrix\t0\t1999\t136\n',
        b'tconst\tparentTconst\tseasonNumber\tepisodeNumber\n'
        b'tt0000002\ttt0000001\t1\t1\n',
    ])))
    requests = []

    async def download(self, source, url, dest, *, etag, last_modified, max_bytes, on_progress):
        name = url.rsplit('/', 1)[1]
        requests.append((name, etag))
        if etag == 'fixture-v1':
            return {'status': 304, 'etag': etag, 'last_modified': None, 'bytes': 0}
        Path(dest).write_bytes(bodies[name])
        on_progress(len(bodies[name]))
        return {'status': 200, 'etag': 'fixture-v1', 'last_modified': None, 'bytes': len(bodies[name])}

    monkeypatch.setattr(Scheduler, 'download', download)
    monkeypatch.setattr(imdb.shutil, 'disk_usage', lambda _: SimpleNamespace(free=8 * 1024**3))
    return requests


def test_update_and_conditional_check_from_settings(client, admin, upstream):
    def update():
        r = client.post('/api/v1/datasets/imdb/update')
        assert r.status_code == 202, r.text
        job = runner.wait(r.json()['job']['id'], timeout=15)
        assert job['status'] == 'done', job
        return client.get('/api/v1/datasets/imdb').json()

    installed = update()
    assert installed['ready'] and installed['state']['titles'] == installed['state']['episodes'] == 1
    assert {f['name'] for f in installed['files']} == {*imdb.FILES, 'imdb.sqlite3'}
    index = imdb.active_index()
    assert index.is_file()
    checked = update()
    assert index == imdb.active_index() and checked['state']['updated_at'] == installed['state']['updated_at']
    assert upstream == [(f, etag) for etag in (None, 'fixture-v1') for f in imdb.FILES]


def test_failed_activation_keeps_previous_generation(client, admin, upstream, monkeypatch):
    service = client.app.state.imdb_dataset
    assert runner.wait(service.update()['id'], timeout=15)['status'] == 'done'
    old = imdb.active_index()
    initial = service.view()
    target = str(Path(initial['config']['directory']).with_name('new-imdb'))
    service.save({**initial['config'], 'directory': target})
    original = service._state

    def state(**changes):
        if changes.get('status') == 'ready':
            raise OSError('fixture activation failure')
        return original(**changes)

    monkeypatch.setattr(service, '_state', state)
    assert runner.wait(service.update()['id'], timeout=15)['status'] == 'failed'
    assert imdb.active_index() == old and old.is_file()
    assert service.view()['ready'] and not service.running
    assert not list(Path(target).glob('.imdb-generation-*'))


def test_queue_state_failure_does_not_leave_service_busy(client, admin, monkeypatch):
    service = client.app.state.imdb_dataset

    def failure(**changes):
        raise OSError('fixture queue failure')

    monkeypatch.setattr(service, '_state', failure)
    with pytest.raises(OSError, match='fixture queue failure'):
        service.update(now=datetime(2026, 12, 1, 12, tzinfo=UTC))
    assert not service.running
