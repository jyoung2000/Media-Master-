"""Anime-only structured scraping of TVmaze's public API, not its HTML website.

Uses the existing TVmaze queue/cache so enabling this alongside TV never doubles the
request allowance. Uses source-native seasons; never labels an entry's release year as a season.
"""
from __future__ import annotations

from dataclasses import asdict

from mediamaster.sources.base import Candidate, Category, Kind, NotFound, NotReachable
from mediamaster.sources.scheduler import INTERACTIVE, TTL_AIRING, TTL_SEARCH
from mediamaster.sources.tvmaze import TvmazeProvider


def _anime(show) -> bool:
    return (isinstance(show, dict) and show.get('type') == 'Animation'
            and isinstance(show.get('genres'), list) and 'Anime' in show['genres'])


def _positive(value) -> bool:
    return type(value) is int and value > 0


class AnimeScraperProvider(TvmazeProvider):
    id = 'anime_scraper'
    categories = {Category.ANIME}

    async def _get(self, path: str, params: dict | None = None, **kw):
        return await self.s.get_json('tvmaze', self.base + path, params=params,
                                    lane=kw.pop('lane', self.lane), **kw)

    async def search(self, title: str, year: int | None, kind: Kind) -> list[Candidate]:
        if kind == Kind.MOVIE or not title.strip():
            return []
        body = await self._get('/search/shows', {'q': title}, ttl=TTL_SEARCH)
        if not isinstance(body, list):
            raise NotReachable(self.id, 'The anime source returned invalid search data.')
        out = []
        for item in body[:100]:
            show = item.get('show') if isinstance(item, dict) else None
            if not _anime(show) or not _positive(show.get('id')) or not isinstance(show.get('name'), str):
                continue
            premiered = show.get('premiered')
            release = int(premiered[:4]) if isinstance(premiered, str) and premiered[:4].isdigit() else None
            if year is not None and release not in (year, None):
                continue
            out.append(Candidate(self.id, str(show['id']), Kind.SERIES, show['name'], release))
        return out[:10]

    async def _show(self, ext_id: str) -> dict:
        if not ext_id.isascii() or not ext_id.isdigit() or not 0 < int(ext_id) <= 2**31 - 1:
            raise NotFound(self.id, 'That anime source ID is not valid.')
        body = await super()._show(ext_id)
        if not _anime(body) or body.get('id') != int(ext_id):
            raise NotFound(self.id, 'That source entry is not an anime series; no anime metadata was applied.')
        if not isinstance(body.get('name'), str) or not body['name'].strip():
            raise NotReachable(self.id, 'The anime source returned an entry without a title.')
        embedded = body.get('_embedded')
        if not isinstance(embedded, dict) or not isinstance(embedded.get('episodes'), list):
            raise NotReachable(self.id, 'The anime source omitted its episode list.')
        if len(embedded['episodes']) > 20000:
            raise NotReachable(self.id, 'The anime episode list is too large to process safely.')
        for episode in embedded['episodes']:
            if not isinstance(episode, dict):
                raise NotReachable(self.id, 'The anime source returned an invalid episode.')
            if any(episode.get(key) is not None and not isinstance(episode[key], str)
                   for key in ('name', 'airdate')):
                raise NotReachable(self.id, 'The anime source returned invalid episode titles or dates.')
        return body

    async def episodes(self, ext_id: str):
        body = await self._show(ext_id)
        rows = body['_embedded']['episodes']
        if len(rows) > 20000:
            raise NotReachable(self.id, 'The anime episode list is too large to process safely.')
        seen = set()
        by_season = {}
        for ep in rows:
            if not isinstance(ep, dict):
                raise NotReachable(self.id, 'The anime source returned an invalid episode.')
            season, number = ep.get('season'), ep.get('number')
            # Unnumbered specials cannot be safely placed or assigned an invented number.
            if season == 0 or number is None:
                continue
            if not _positive(season) or not _positive(number) or (season, number) in seen:
                raise NotReachable(self.id, 'The anime source returned ambiguous episode numbers.')
            seen.add((season, number))
            by_season.setdefault(season, set()).add(number)
        # Identifier maps absolute numbers by order. Gaps would shift every later episode.
        for numbers in by_season.values():
            if min(numbers) != 1 or max(numbers) != len(numbers):
                raise NotReachable(self.id, 'The anime source has gaps in its episode list; review the match instead of guessing.')
        if by_season and (min(by_season) != 1 or max(by_season) != len(by_season)):
            raise NotReachable(self.id, 'The anime source has missing seasons; no absolute numbers were guessed.')
        episodes = await super().episodes(ext_id)
        return sorted((e for e in episodes if _positive(e.season) and _positive(e.episode)),
                      key=lambda e: (e.season, e.episode))

    async def details(self, ext_id: str):
        details = await super().details(ext_id)
        episodes = await self.episodes(ext_id)
        details.episode_count = len(episodes)
        details.season_count = len({e.season for e in episodes})
        return details

    async def test(self) -> None:
        body = await self._get('/shows/1121', lane=INTERACTIVE, use_cache=False,
                               wait_if_paused=False, ttl=TTL_AIRING)
        if not _anime(body):
            raise NotReachable(self.id, 'The source did not return the expected anime series.')

    async def scrape(self, ext_id: str) -> dict:
        details = await self.details(ext_id)
        episodes = await self.episodes(ext_id)
        seasons = []
        for number in sorted({e.season for e in episodes}):
            selected = [e for e in episodes if e.season == number]
            dates = sorted(e.air_date for e in selected if e.air_date)
            seasons.append({'number': number, 'episodes': len(selected),
                            'first_air_date': dates[0] if dates else None,
                            'last_air_date': dates[-1] if dates else None})
        return {'series': asdict(details), 'seasons': seasons,
                'episodes': [asdict(e) for e in episodes], 'numbering': 'TVmaze seasons',
                'source_url': f'https://www.tvmaze.com/shows/{ext_id}',
                'attribution': 'Anime metadata from TVmaze, CC BY-SA 4.0. Not affiliated with TVmaze.',
                'note': 'Specials without episode numbers are not guessed. Cached on your server for later matching.'}
