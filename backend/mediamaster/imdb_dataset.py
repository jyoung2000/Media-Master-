"""Managed IMDb downloads, atomic index refreshes, and a restart-safe local-time schedule."""
from __future__ import annotations

import asyncio
import logging
import os
import re
import shutil
import tempfile
import threading
import time
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from mediamaster import dataset_safety
from mediamaster.activity.runner import JobBusy, Stopped, runner
from mediamaster.config import get_settings
from mediamaster.db import new_session
from mediamaster.events import bus
from mediamaster.models import iso_utc
from mediamaster.settings_store import get_setting, set_setting

CONFIG = 'imdb.dataset.config'
STATE = 'imdb.dataset.state'
RESERVED = 'imdb.dataset.locations'
FILES = ('title.basics.tsv.gz', 'title.episode.tsv.gz')
BASE_URL = 'https://datasets.imdbws.com/'
MARKER = '.mediamaster-dataset'
MARKER_TEXT = 'mediaMaster IMDb dataset\n'
log = logging.getLogger(__name__)


def configuration(db) -> dict:
    tz = os.environ.get('TZ', 'UTC').lstrip(':')
    try:
        ZoneInfo(tz)
    except (ValueError, ZoneInfoNotFoundError):
        tz = 'UTC'
    return {'directory': str(get_settings().config_dir / 'datasets' / 'imdb'),
            'enabled': True, 'time': '02:00', 'timezone': tz, **(get_setting(db, CONFIG) or {})}


def _scheduled(day: date, config: dict) -> datetime:
    zone = ZoneInfo(config['timezone'])
    hour, minute = map(int, config['time'].split(':'))
    wall = datetime(day.year, day.month, day.day, hour, minute)
    # A missing DST wall time advances to the first real minute after it. fold=0 chooses
    # the first occurrence of a repeated hour; the persisted day slot prevents a second run.
    for _ in range(181):
        local = wall.replace(tzinfo=zone, fold=0)
        if local.astimezone(UTC).astimezone(zone).replace(tzinfo=None) == wall:
            return local.astimezone(UTC)
        wall += timedelta(minutes=1)
    raise ValueError('Could not resolve the scheduled local time.')


def due_slot(config: dict, state: dict, now: datetime) -> str | None:
    if not config['enabled']:
        return None
    day = now.astimezone(ZoneInfo(config['timezone'])).date()
    slot = str(day)
    return slot if state.get('schedule_day') != slot and now >= _scheduled(day, config) else None


def next_run(config: dict, state: dict, now: datetime | None = None) -> str | None:
    if not config['enabled']:
        return None
    now = now or datetime.now(UTC)
    if due_slot(config, state, now):
        target = now  # one catch-up after a missed run, not one download per missed day
    else:
        day = now.astimezone(ZoneInfo(config['timezone'])).date()
        target = _scheduled(day, config)
        if target <= now or state.get('schedule_day') == str(day):
            target = _scheduled(day + timedelta(days=1), config)
    return iso_utc(target).replace('.000Z', 'Z')


def active_index() -> Path:
    with new_session() as db:
        state = get_setting(db, STATE) or {}
        config = configuration(db)
    if state.get('active_generation'):
        return Path(state['active_generation']) / 'imdb.sqlite3'
    if state.get('active_directory'):
        return Path(state['active_directory']) / 'imdb.sqlite3'
    path = Path(config['directory']) / 'imdb.sqlite3'
    legacy = get_settings().config_dir / 'datasets' / 'imdb.sqlite3'
    return legacy if not path.is_file() and legacy.is_file() else path


def validate_directory(db, raw: str) -> Path:
    from mediamaster.organize.libraries import allowed_roots

    p = Path(raw)
    if not p.is_absolute() or '..' in p.parts:
        raise ValueError('Choose a full path to a dedicated dataset folder.')
    for part in (p, *p.parents):
        if part.is_symlink():
            raise ValueError('Dataset storage may not use symlinked folders.')
    p = p.resolve()
    allowed = [get_settings().config_dir.resolve() / 'datasets',
               *[r.resolve() for r in get_settings().browse_root_paths]]
    if not any(p != r and p.is_relative_to(r) for r in allowed):
        raise ValueError('Choose a dedicated subfolder of /config/datasets or a mounted browse root.')
    for root in allowed_roots(db):
        if p == root or p.is_relative_to(root) or root.is_relative_to(p):
            raise ValueError('Dataset storage must be separate from every media library and New files folder.')
    ancestor = next(a for a in (p, *p.parents) if a.exists())
    if not ancestor.is_dir() or not os.access(ancestor, os.W_OK | os.X_OK):
        raise ValueError('mediaMaster cannot write to that dataset location.')
    if p.exists():
        if not p.is_dir():
            raise ValueError('The dataset location must be a folder.')
        marker = p / MARKER
        if any(p.iterdir()) and (not marker.is_file() or marker.is_symlink() or marker.read_text() != MARKER_TEXT):
            raise ValueError('Choose an empty dedicated folder, not a folder that already holds other files.')
    return p


class ImdbDatasetService:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.running = False
        self.task = None
        self.closed = False
        self._last_progress = 0.0
        with new_session() as db:
            dataset_safety.reserve(get_setting(db, RESERVED) or [])
            st = get_setting(db, STATE) or {}
            if st.get('status') in ('downloading', 'indexing', 'queued'):
                st.update(status='interrupted', message='The app restarted. The previous index was kept; update again or wait for the schedule.')
                set_setting(db, STATE, st)
                db.commit()

    def _state(self, **updates) -> dict:
        with self.lock, new_session() as db:
            state = {**(get_setting(db, STATE) or {}), **updates}
            set_setting(db, STATE, state)
            db.commit()
        bus.publish('sources', {'dataset': 'imdb'})
        return state

    def view(self) -> dict:
        with self.lock, new_session() as db:
            config = configuration(db)
            state = get_setting(db, STATE) or {}
        path = active_index()
        files = []
        for name in (*FILES, 'imdb.sqlite3'):
            file = path.parent / name
            if file.is_file():
                files.append({'name': name, 'bytes': file.stat().st_size, 'path': str(file)})
        return {'config': config, 'ready': path.is_file(), 'running': self.running,
                'active_directory': state.get('active_directory', str(path.parent)) if path.is_file() else None,
                'next_run': next_run(config, state), 'state': state, 'files': files,
                'bytes': sum(f['bytes'] for f in files),
                'allowed_locations': [str(get_settings().config_dir / 'datasets'),
                                      *[str(p) for p in get_settings().browse_root_paths]],
                'protected': True}

    def save(self, config: dict) -> dict:
        if not re.fullmatch(r'(?:[01][0-9]|2[0-3]):[0-5][0-9]', config['time']):
            raise ValueError('Choose a daily update time in HH:MM format.')
        try:
            ZoneInfo(config['timezone'])
        except (ValueError, ZoneInfoNotFoundError):
            raise ValueError('Choose a valid IANA timezone, such as America/Chicago.') from None
        with self.lock, new_session() as db:
            if self.running:
                raise JobBusy('Wait for the IMDb update to finish before changing its location or schedule.')
            p = validate_directory(db, config['directory'])
            locations = sorted(set(get_setting(db, RESERVED) or []) | {str(p)})
            # Reserve first, before any downloads or media operations can observe the new folder.
            set_setting(db, RESERVED, locations)
            set_setting(db, CONFIG, {**config, 'directory': str(p)})
            p.mkdir(parents=True, exist_ok=True)
            marker = p / MARKER
            if not marker.exists():
                with marker.open('x', encoding='utf-8') as fh:
                    fh.write(MARKER_TEXT)
            db.commit()
            dataset_safety.reserve(locations)
        bus.publish('sources', {'dataset': 'imdb'})
        return self.view()

    def update(self, who: str = 'you', *, now: datetime | None = None) -> dict:
        with self.lock:
            if self.closed or self.running:
                raise JobBusy('An IMDb update is already running, or the app is stopping.')
            with new_session() as db:
                cfg = configuration(db)
            self.save(cfg)  # validate and reserve even the initial default directory
            self.running = True
            try:
                now = now or datetime.now(UTC)
                slot = due_slot(cfg, {}, now)
                self._state(status='queued', message='Waiting to download IMDb datasets.',
                            last_attempt=now.timestamp(), **({'schedule_day': slot} if slot else {}))
                job = runner.start('imdb_refresh', 'Updating the IMDb dataset', who,
                                   run=lambda ctx: self._refresh(cfg, ctx), reader_key='imdb', busy='refuse')
            except Exception:
                self.running = False
                raise
            return job

    def _progress(self, ctx, **updates) -> None:
        ctx.checkpoint()
        if time.monotonic() - self._last_progress >= 1:
            self._last_progress = time.monotonic()
            self._state(**updates)

    def _refresh(self, cfg: dict, ctx) -> dict:
        from mediamaster.duplicates.executor import discard_imdb_generation
        from mediamaster.sources.imdb import import_datasets
        from mediamaster.sources.scheduler import Scheduler

        target = Path(cfg['directory'])
        work = None
        committed = False
        try:
            # Keep the original index available while downloading and indexing its replacement.
            with new_session() as db:
                validate_directory(db, str(target))
                previous = get_setting(db, STATE) or {}
            prior = Path(previous.get('active_generation') or previous.get('active_directory') or target)
            if shutil.disk_usage(target).free < 4 * 1024**3:
                raise ValueError('IMDb needs at least 4 GiB of free working space for downloads and a replacement index.')
            work = Path(tempfile.mkdtemp(prefix='.imdb-generation-', dir=target))
            (work / MARKER).write_text(MARKER_TEXT)
            ctx.phase('downloading')
            self._state(status='downloading', message='Downloading the official IMDb datasets.', downloaded_bytes=0)

            async def download():
                scheduler = Scheduler(new_session)
                metadata = {}
                paths = []
                total = 0
                try:
                    await scheduler.preload()
                    for name in FILES:
                        old = (previous.get('downloads') or {}).get(name, {}) if previous.get('active_directory') == str(target) else {}
                        cached = prior / name
                        def progress(n):
                            self._progress(ctx, downloaded_bytes=total + n, current_file=name)
                        res = await scheduler.download(
                            'imdb_download', BASE_URL + name, str(work / name),
                            etag=old.get('etag') if cached.is_file() else None,
                            last_modified=old.get('last_modified') if cached.is_file() else None,
                            max_bytes=1024**3, on_progress=progress)
                        total += res['bytes']
                        metadata[name] = res
                        paths.append(cached if res['status'] == 304 else work / name)
                    return paths, metadata
                finally:
                    await scheduler.close()

            paths, metadata = asyncio.run(download())
            unchanged = all(m['status'] == 304 for m in metadata.values()) and (prior / 'imdb.sqlite3').is_file()
            active = prior if unchanged else work
            if not unchanged:
                ctx.phase('indexing')
                self._state(status='indexing', message='Building a searchable index. The previous index stays available.')
                def progress(stage, rows):
                    self._progress(ctx, indexing_stage=stage, indexing_rows=rows)
                titles, episodes = import_datasets(*paths, work / 'imdb.sqlite3', progress=progress,
                                                  checkpoint=ctx.checkpoint)
                ctx.checkpoint()
                for name in FILES:
                    dst = work / name
                    if not dst.exists():
                        try:
                            os.link(prior / name, dst)
                        except OSError:
                            shutil.copyfile(prior / name, dst)
                # Flush the new generation before committing its pointer. Readers and failed
                # installs continue using the old generation until that one DB commit succeeds.
                for name in (*FILES, 'imdb.sqlite3'):
                    with (work / name).open('rb') as fh:
                        os.fsync(fh.fileno())
                if os.name == 'posix':
                    for directory in (work, target):
                        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
                        try:
                            os.fsync(fd)
                        finally:
                            os.close(fd)
                ctx.checkpoint()
            else:
                titles, episodes = previous.get('titles', 0), previous.get('episodes', 0)
            now = time.time()
            self._state(status='ready', message='IMDb is up to date.' if unchanged else 'IMDb is installed and ready for offline lookups.',
                        active_directory=str(target), active_generation=str(active),
                        previous_generation=(previous.get('previous_generation') if unchanged else str(prior)),
                        downloads=metadata, last_checked=now,
                        last_success=now, installed_at=previous.get('installed_at') or now,
                        updated_at=previous.get('updated_at') if unchanged else now,
                        titles=titles, episodes=episodes, error=None)
            committed = not unchanged
            # Keep one previous generation for readers already using it. Remove only older
            # generation folders made by this updater, inside the currently selected root.
            keep = {active, prior}
            if unchanged and previous.get('previous_generation'):
                keep.add(Path(previous['previous_generation']))
            for folder in target.glob('.imdb-generation-*'):
                if (folder not in keep and folder != work and folder.is_dir() and not folder.is_symlink()
                        and (folder / MARKER).is_file()):
                    discard_imdb_generation(target, folder)
            return {'titles': titles, 'episodes': episodes, 'unchanged': unchanged}
        except Stopped:
            self._state(status='interrupted', message='IMDb update stopped. The previous index was kept.')
            raise
        except Exception as exc:
            self._state(status='failed', error=str(exc), message=f'IMDb update failed: {exc}. The previous index was kept.')
            raise
        finally:
            if work is not None and not committed:
                discard_imdb_generation(target, work)
            with self.lock:
                self.running = False
            bus.publish('sources', {'dataset': 'imdb'})

    def tick(self, now: datetime | None = None) -> None:
        with self.lock, new_session() as db:
            cfg = configuration(db)
            state = get_setting(db, STATE) or {}
            if self.closed or self.running or not due_slot(cfg, state, now or datetime.now(UTC)):
                return
        try:
            self.update('schedule', now=now)
        except (JobBusy, ValueError, OSError) as exc:
            # Invalid/offline locations must not trigger a retry every timer tick.
            slot = str((now or datetime.now(UTC)).astimezone(ZoneInfo(cfg['timezone'])).date())
            self._state(status='failed', message=str(exc), schedule_day=slot)

    def start(self) -> None:
        async def timer():
            while not self.closed:
                try:
                    await asyncio.to_thread(self.tick)
                except Exception:
                    log.exception("Could not check the IMDb schedule")
                await asyncio.sleep(20)
        self.task = asyncio.create_task(timer())

    async def stop(self) -> None:
        self.closed = True
        if self.task:
            self.task.cancel()
            try:
                await self.task
            except asyncio.CancelledError:
                pass
