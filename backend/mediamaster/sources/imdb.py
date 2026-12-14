"""Read-only IMDb title and episode data from the official non-commercial downloads."""
from __future__ import annotations

import asyncio
import gzip
import re
import sqlite3
import unicodedata
from contextlib import closing
from pathlib import Path
from tempfile import NamedTemporaryFile

from mediamaster.config import get_settings
from mediamaster.sources.base import Candidate, Details, EpisodeRef, Kind, NotFound, NotReachable
from mediamaster.sources.catalogue import SOURCES


def _normalized(title: str) -> str:
    return ' '.join(re.findall(r'[^\W_]+', unicodedata.normalize('NFKC', title).casefold()))


def _number(value: str) -> int | None:
    return int(value) if re.fullmatch(r'[0-9]{1,9}', value) else None


def _rows(path: Path, expected: tuple[str, ...]):
    # IMDb TSV uses literal tabs and \N for missing values, not CSV quoting.
    with gzip.open(path, 'rt', encoding='utf-8', newline='') as source:
        names = source.readline().rstrip('\r\n').split('\t')
        if not all(name in names for name in expected):
            raise ValueError(f'{path.name} is not the expected IMDb dataset.')
        cols = tuple(names.index(name) for name in expected)
        for line in source:
            row = line.rstrip('\r\n').split('\t')
            if len(row) == len(names):
                yield tuple(row[col] for col in cols)


def index_path() -> Path:
    from mediamaster.imdb_dataset import active_index

    return active_index()


def import_datasets(basics: Path, episodes: Path, output: Path, *,
                    progress=None, checkpoint=None) -> tuple[int, int]:
    """Stream a replacement index. Leave a working index intact on a failed import."""
    output.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=output.parent, prefix='.imdb-', suffix='.sqlite3', delete=False) as temp:
        path = Path(temp.name)
    try:
        with closing(sqlite3.connect(path)) as db:
            db.execute("PRAGMA journal_mode=OFF")
            db.execute("PRAGMA synchronous=OFF")
            db.execute("PRAGMA cache_size=-32768")
            db.executescript('''
                CREATE TABLE titles (id TEXT PRIMARY KEY, kind TEXT, title TEXT, original TEXT,
                    year INTEGER, runtime INTEGER);
                CREATE TABLE names (name TEXT, id TEXT, kind TEXT, PRIMARY KEY (kind, name, id));
                CREATE TABLE episodes (id TEXT PRIMARY KEY, parent TEXT, season INTEGER, episode INTEGER);
            ''')
            # Bound memory while amortizing Python/SQLite overhead on millions of records.
            title_rows, names, episode_rows = [], [], []

            def flush_titles():
                db.executemany('INSERT INTO titles VALUES (?, ?, ?, ?, ?, ?)', title_rows)
                db.executemany('INSERT INTO names VALUES (?, ?, ?)', names)
                title_rows.clear()
                names.clear()

            titles = total_episodes = 0
            columns = ('tconst', 'titleType', 'primaryTitle', 'originalTitle', 'isAdult', 'startYear', 'runtimeMinutes')
            for num, (ident, typ, title, original, adult, year, runtime) in enumerate(_rows(basics, columns)):
                if num % 10000 == 0:
                    if checkpoint:
                        checkpoint()
                    if progress:
                        progress('titles', num)
                kind = {'movie': 'movie', 'tvMovie': 'movie', 'tvSeries': 'series',
                        'tvMiniSeries': 'series', 'tvEpisode': 'episode'}.get(typ)
                if kind is None or adult != '0' or not title or title == r'\N':
                    continue
                original = None if original in (title, r'\N') else original
                title_rows.append((ident, kind, title, original, _number(year), _number(runtime)))
                if kind != 'episode':
                    for name in {_normalized(t) for t in (title, original) if t} - {''}:
                        names.append((name, ident, kind))
                    titles += 1
                if len(title_rows) >= 5000:
                    flush_titles()
            flush_titles()
            for num, (ident, parent, season, episode) in enumerate(_rows(episodes, ('tconst', 'parentTconst', 'seasonNumber', 'episodeNumber'))):
                if num % 10000 == 0:
                    if checkpoint:
                        checkpoint()
                    if progress:
                        progress('episodes', num)
                s, e = _number(season), _number(episode)
                if s is not None and e is not None:
                    episode_rows.append((ident, parent, s, e))
                    total_episodes += 1
                    if len(episode_rows) >= 5000:
                        db.executemany('INSERT INTO episodes VALUES (?, ?, ?, ?)', episode_rows)
                        episode_rows.clear()
            db.executemany('INSERT INTO episodes VALUES (?, ?, ?, ?)', episode_rows)
            if checkpoint:
                checkpoint()
            db.execute('CREATE INDEX episode_parent ON episodes(parent, season, episode)')
            if not titles:
                raise ValueError('No IMDb movies or shows found in title.basics.')
            db.commit()
        if checkpoint:
            checkpoint()
        path.replace(output)
        return titles, total_episodes
    finally:
        from mediamaster.duplicates.executor import discard_imdb_temp

        discard_imdb_temp(path)


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description='Index official IMDb TSV.gz datasets for personal use.')
    parser.add_argument('basics', type=Path, help='title.basics.tsv.gz')
    parser.add_argument('episodes', type=Path, help='title.episode.tsv.gz')
    args = parser.parse_args()
    from mediamaster.db import init_db

    init_db(get_settings().db_path)
    titles, episodes = import_datasets(args.basics, args.episodes, index_path())
    print(f'Indexed {titles:,} IMDb movies/shows and {episodes:,} numbered episodes.')


class ImdbProvider:
    id = 'imdb'
    categories = SOURCES[id].categories
    scheme = SOURCES[id].scheme
    requires = SOURCES[id].requires
    attribution = SOURCES[id].attribution

    def __init__(self, path: Path) -> None:
        self.path = path

    async def _query(self, sql: str, *params):
        def read():
            try:
                with closing(sqlite3.connect(self.path.resolve().as_uri() + '?mode=ro', uri=True)) as db:
                    return db.execute(sql, params).fetchall()
            except sqlite3.Error:
                raise NotReachable(self.id, 'Import the IMDb title and episode datasets first (see IMDb in Sources).') from None
        return await asyncio.to_thread(read)

    async def search(self, title: str, year: int | None, kind: Kind) -> list[Candidate]:
        name = _normalized(title)
        if not name:
            return []
        # Two ordered index seeks. A prefix like "the" must not sort every matching
        # movie to find the first page. Normalized titles use single ASCII spaces.
        rows = await self._query('''
            SELECT * FROM (
                SELECT t.id,t.title,t.original,t.year,n.name FROM names n JOIN titles t ON t.id=n.id
                WHERE n.kind=? AND n.name=? AND (? IS NULL OR t.year=? OR t.year IS NULL)
                ORDER BY t.year DESC, t.id LIMIT 40
            )
            UNION ALL
            SELECT * FROM (
                SELECT t.id,t.title,t.original,t.year,n.name FROM names n JOIN titles t ON t.id=n.id
                WHERE n.kind=? AND n.name>=? AND n.name<? AND (? IS NULL OR t.year=? OR t.year IS NULL)
                ORDER BY n.name, t.year DESC, t.id LIMIT 40
            )
            ORDER BY name, year DESC, id LIMIT 40
        ''', kind, name, year, year, kind, name + ' ', name + '!', year, year)
        candidates = {}
        for ident, primary, original, release, _ in rows:
            candidates[ident] = Candidate(self.id, ident, kind, primary, release, original)
        return list(candidates.values())[:20]

    async def details(self, ext_id: str) -> Details:
        rows = await self._query(
            "SELECT kind,title,original,year,runtime FROM titles WHERE id=? AND kind<>'episode'", ext_id)
        if not rows:
            raise NotFound(self.id, 'No matching title in the local IMDb index.')
        kind, title, original, year, runtime = rows[0]
        return Details(self.id, ext_id, Kind(kind), title, year, original, runtime_minutes=runtime,
                       external_ids={'imdb': ext_id})

    async def episodes(self, ext_id: str) -> list[EpisodeRef]:
        rows = await self._query('''
            SELECT e.season,e.episode,t.title,t.runtime FROM episodes e LEFT JOIN titles t ON t.id=e.id
            WHERE e.parent=? ORDER BY e.season,e.episode,e.id
        ''', ext_id)
        return [EpisodeRef(s, e, None, title, None, runtime) for s, e, title, runtime in rows]

    async def external_ids(self, ext_id: str) -> dict[str, str]:
        return (await self.details(ext_id)).external_ids

    async def test(self) -> None:
        if not await self._query("SELECT 1 FROM titles WHERE kind IN ('movie','series') LIMIT 1"):
            raise NotReachable(self.id, 'The local IMDb index has no movies or shows.')


if __name__ == '__main__':
    main()
