"""IMDb installation, daily scheduling, and separation from media operations."""
from datetime import UTC, datetime
from pathlib import Path

import pytest


def test_settings_are_authenticated_and_default_to_two_am(client, admin):
    from mediamaster.config import get_settings

    view = client.get('/api/v1/datasets/imdb').json()
    assert view['config']['time'] == '02:00'
    assert view['config']['enabled'] is True
    assert view['config']['directory'] == str(get_settings().config_dir / 'datasets' / 'imdb')
    assert not view['ready'] and view['files'] == []
    client.post('/api/v1/auth/logout')
    assert client.get('/api/v1/datasets/imdb').status_code == 401
    assert client.post('/api/v1/datasets/imdb/update').status_code == 401


def test_location_and_schedule_are_validated_and_persisted(client, admin, tmp_path):
    from mediamaster.config import get_settings
    directory = str(get_settings().config_dir / 'datasets' / 'custom-imdb')
    body = {'directory': directory, 'enabled': True, 'time': '03:15', 'timezone': 'America/Chicago'}
    r = client.put('/api/v1/datasets/imdb', json=body)
    assert r.status_code == 200, r.text
    assert client.get('/api/v1/datasets/imdb').json()['config'] == body
    assert (Path(directory) / '.mediamaster-dataset').is_file()
    for change in ({'time': '25:61'}, {'timezone': 'Not/AZone'}, {'directory': '/etc'},
                   {'directory': str(get_settings().config_dir)}, {'directory': 'relative'}):
        assert client.put('/api/v1/datasets/imdb', json={**body, **change}).status_code == 422
    assert client.get('/api/v1/datasets/imdb').json()['config'] == body


def test_dataset_directory_cannot_overlap_a_library_or_watch_rule(client, admin, tmp_path):
    from mediamaster.db import new_session
    from mediamaster.models import LibraryRoot
    lib = tmp_path / 'Movies'
    lib.mkdir()
    with new_session() as db:
        db.add(LibraryRoot(category='movie', path=str(lib)))
        db.commit()
    cfg = client.get('/api/v1/datasets/imdb').json()['config']
    for path in (lib, lib / 'metadata', tmp_path):
        r = client.put('/api/v1/datasets/imdb', json={**cfg, 'directory': str(path)})
        assert r.status_code == 422, r.text


def test_schedule_handles_restart_catchup_and_dst_once_per_day():
    from mediamaster.imdb_dataset import due_slot, next_run
    cfg = {'enabled': True, 'time': '02:00', 'timezone': 'America/Chicago'}
    now = datetime(2026, 12, 1, 9, tzinfo=UTC)
    assert due_slot(cfg, {}, now) == '2026-12-01'
    assert due_slot(cfg, {'schedule_day': '2026-12-01'}, now) is None
    assert next_run(cfg, {'schedule_day': '2026-12-01'}, now) == '2026-12-02T08:00:00Z'
    assert due_slot({**cfg, 'enabled': False}, {}, now) is None
    # 02:00 does not exist on spring-forward day: run at the first real time after it.
    assert due_slot(cfg, {}, datetime(2026, 3, 8, 7, 59, tzinfo=UTC)) is None
    assert due_slot(cfg, {}, datetime(2026, 3, 8, 8, tzinfo=UTC)) == '2026-03-08'
    # A repeated local hour still has a single persisted date slot.
    fall = {**cfg, 'time': '01:30'}
    assert due_slot(fall, {}, datetime(2026, 11, 1, 6, 30, tzinfo=UTC)) == '2026-11-01'
    assert due_slot(fall, {'schedule_day': '2026-11-01'}, datetime(2026, 11, 1, 7, 30, tzinfo=UTC)) is None


def test_protected_dataset_is_ignored_by_discovery_even_with_media_extensions(client, admin):
    from mediamaster.config import get_settings
    from mediamaster.pipeline.discover import RuleSpec, walk_rule
    directory = get_settings().config_dir / 'datasets' / 'imdb'
    directory.mkdir(parents=True)
    (directory / 'Fake.Movie.2020.mkv').write_bytes(b'dataset not a movie')
    assert list(walk_rule(RuleSpec(directory), now=9999999999)) == []
    assert list(walk_rule(RuleSpec(directory.parent), now=9999999999)) == []


def test_dataset_and_its_parent_cannot_be_renamed_deleted_or_used_as_media_destination(client, admin):
    from mediamaster.config import get_settings
    from mediamaster.duplicates.executor import _remove_file, RemovalRefused
    from mediamaster.organize.apply import rename_noreplace
    from mediamaster.organize.libraries import is_allowed, validate_folder, FolderError
    directory = get_settings().config_dir / 'datasets' / 'imdb'
    directory.mkdir(parents=True)
    file = directory / 'imdb.sqlite3'
    file.write_bytes(b'untouched')
    assert not is_allowed(file, [directory.parent])
    assert not is_allowed(directory.parent, [directory.parent])
    with pytest.raises(FolderError):
        validate_folder(str(directory))
    with pytest.raises((ValueError, OSError, RuntimeError)):
        rename_noreplace(directory.parent, directory.parent.with_name('renamed'))
    with pytest.raises((RemovalRefused, ValueError)):
        _remove_file(file)
    assert file.read_bytes() == b'untouched'
