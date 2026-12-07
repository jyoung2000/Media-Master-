"""Read-only Trakt metadata using the operator's registered application Client ID."""
from __future__ import annotations

import re
from collections.abc import Callable

from mediamaster.sources.base import Candidate, Details, EpisodeRef, Kind, NoKey, NotFound, NotReachable
from mediamaster.sources.catalogue import SOURCES
from mediamaster.sources.scheduler import BACKGROUND, INTERACTIVE, TTL_AIRING, TTL_SEARCH, Scheduler


class TraktProvider:
    id = 'trakt'
    categories = SOURCES[id].categories
    scheme = SOURCES[id].scheme
    requires = SOURCES[id].requires
    attribution = SOURCES[id].attribution

    def __init__(self, scheduler: Scheduler, key: Callable[[], str | None],
                 base_url: str, lane: int = BACKGROUND) -> None:
        self.scheduler, self.key, self.base, self.lane = scheduler, key, base_url.rstrip('/'), lane

    async def _get(self, path: str, params: dict | None = None, *, test: bool = False):
        key = self.key()
        if not key:
            raise NoKey(self.id, 'Add your Trakt Client ID in Settings first.')
        return await self.scheduler.get_json(
            self.id, self.base + path, params=params,
            headers={'trakt-api-key': key, 'trakt-api-version': '2'},
            lane=INTERACTIVE if test else self.lane, ttl=TTL_SEARCH if path.startswith('/search') else TTL_AIRING,
            wait_if_paused=not test and self.lane != INTERACTIVE, use_cache=not test, store=not test,
        )

    def _path(self, ext_id: str) -> str:
        if not re.fullmatch(r'(movie|show)/[1-9][0-9]*', ext_id):
            raise NotFound(self.id, 'That Trakt ID is not valid.')
        return '/' + ext_id.replace('/', 's/', 1)

    async def search(self, title: str, year: int | None, kind: Kind) -> list[Candidate]:
        if not title.strip():
            return []
        media = 'movie' if kind == Kind.MOVIE else 'show'
        params = {'query': title, 'limit': 20}
        if year is not None:
            params['years'] = str(year)
        rows = await self._get(f'/search/{media}', params)
        if not isinstance(rows, list):
            raise NotReachable(self.id, 'Trakt returned an unexpected search response.')
        out = []
        for row in rows:
            item = row.get(media) if isinstance(row, dict) else None
            if not isinstance(item, dict) or not isinstance(item.get('title'), str):
                continue
            ids = item.get('ids')
            ident = ids.get('trakt') if isinstance(ids, dict) else None
            if type(ident) is int and ident > 0:
                out.append(Candidate(self.id, f'{media}/{ident}', kind, item['title'],
                                     _integer(item.get('year'))))
        return out

    async def details(self, ext_id: str) -> Details:
        row = await self._get(self._path(ext_id), {'extended': 'full'})
        if not isinstance(row, dict) or not isinstance(row.get('title'), str):
            raise NotReachable(self.id, 'Trakt returned unexpected title data.')
        ids = row.get('ids')
        ids = ids if isinstance(ids, dict) else {}
        kind = Kind.MOVIE if ext_id.startswith('movie/') else Kind.SERIES
        status = row.get('status')
        country = row.get('country')
        return Details(self.id, ext_id, kind, row['title'], _integer(row.get('year')),
                       status='ended' if status in ('ended', 'canceled') else
                       'airing' if status == 'returning series' else None,
                       runtime_minutes=_integer(row.get('runtime')),
                       countries=[country.upper()] if isinstance(country, str) and len(country) == 2 else [],
                       episode_count=_integer(row.get('aired_episodes')),
                       external_ids={k: str(ids[k]) for k in ('imdb', 'tmdb', 'tvdb', 'trakt') if ids.get(k)},
                       certification=row.get('certification') if isinstance(row.get('certification'), str) else None)

    async def episodes(self, ext_id: str) -> list[EpisodeRef]:
        if ext_id.startswith('movie/'):
            return []
        rows = await self._get(self._path(ext_id) + '/seasons', {'extended': 'full,episodes'})
        if not isinstance(rows, list):
            raise NotReachable(self.id, 'Trakt returned unexpected episode data.')
        out = []
        for season in rows:
            if not isinstance(season, dict) or not isinstance(season.get('episodes'), list):
                continue
            for ep in season['episodes']:
                if not isinstance(ep, dict) or (number := _integer(ep.get('number'))) is None:
                    continue
                aired = ep.get('first_aired')
                title = ep.get('title')
                out.append(EpisodeRef(_integer(season.get('number')), number, None,
                                      title if isinstance(title, str) else None,
                                      aired[:10] if isinstance(aired, str) else None,
                                      _integer(ep.get('runtime'))))
        return out

    async def external_ids(self, ext_id: str) -> dict[str, str]:
        return (await self.details(ext_id)).external_ids

    async def test(self) -> None:
        rows = await self._get('/search/movie', {'query': 'The Matrix', 'limit': 1}, test=True)
        if not isinstance(rows, list):
            raise NotReachable(self.id, 'Trakt returned an unexpected search response.')


def _integer(value) -> int | None:
    return value if type(value) is int else None
