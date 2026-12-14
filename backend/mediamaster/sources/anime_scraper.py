"""Anime-only structured scraping of TVmaze's public API, not its HTML website.

Uses the existing TVmaze queue/cache so enabling this alongside TV never doubles the
request allowance. Uses source-native seasons; never labels an entry's release year as a season.
"""
from __future__ import annotations

from dataclasses import asdict
from itertools import groupby

from mediamaster.sources.base import Category, NotFound, NotReachable
from mediamaster.sources.scheduler import INTERACTIVE, TTL_AIRING
from mediamaster.sources.tvmaze import TvmazeProvider, _year


def _anime(show) -> bool:
    return (isinstance(show, dict) and show.get('type') == 'Animation'
            and isinstance(show.get('genres'), list) and 'Anime' in show['genres'])


class AnimeScraperProvider(TvmazeProvider):
    id = 'anime_scraper'
    categories = {Category.ANIME}

    def _accept(self, show, year):
        return _anime(show) and (year is None or _year(show) in (year, None))

    async def _show(self, ext_id: str) -> dict:
        body = await super()._show(ext_id)
        if not _anime(body):
            raise NotFound(self.id, "That source entry is not an anime series.")
        return body

    def _episodes(self, body):
        episodes = super()._episodes(body)
        # Absolute numbering relies on an unbroken sequence within and across seasons.
        for expected, (season, group) in enumerate(groupby(episodes, key=lambda e: e.season), 1):
            if season != expected or any(e.episode != n for n, e in enumerate(group, 1)):
                raise NotReachable(self.id, "The anime source has gaps in its episode list. Review the match.")
        return episodes

    async def test(self) -> None:
        body = await self._get('/shows/1121', lane=INTERACTIVE, use_cache=False,
                               wait_if_paused=False, ttl=TTL_AIRING)
        if not _anime(body):
            raise NotReachable(self.id, 'The source did not return the expected anime series.')

    async def scrape(self, ext_id: str) -> dict:
        details, episodes = await self.series_metadata(ext_id)
        seasons = []
        for number, group in groupby(episodes, key=lambda e: e.season):
            selected = list(group)
            dates = sorted(e.air_date for e in selected if e.air_date)
            seasons.append({'number': number, 'episodes': len(selected),
                            'first_air_date': dates[0] if dates else None,
                            'last_air_date': dates[-1] if dates else None})
        return {'series': asdict(details), 'seasons': seasons,
                'episodes': [asdict(e) for e in episodes], 'numbering': 'TVmaze seasons',
                'source_url': f'https://www.tvmaze.com/shows/{ext_id}',
                'attribution': 'Anime metadata from TVmaze, CC BY-SA 4.0. Not affiliated with TVmaze.',
                'note': 'Specials without episode numbers are not guessed. Cached on your server for later matching.'}
