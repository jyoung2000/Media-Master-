"""Authenticated, fixed-endpoint previews of keyless TV and movie metadata.

TV uses TVmaze's shared scheduler/cache; movies read the installed IMDb index only.
Neither preview writes to a media library or downloads a per-title web page.
"""
from dataclasses import asdict
import re

from fastapi import APIRouter, HTTPException, Path, Query

from mediamaster.activity.probe import run_probe
from mediamaster.auth import AuthDep
from mediamaster.config import get_settings
from mediamaster.sources import get_scheduler
from mediamaster.sources import imdb
from mediamaster.sources.base import Kind, NotFound, NotReachable, SourceError, SourcePaused
from mediamaster.sources.scheduler import INTERACTIVE
from mediamaster.sources.tvmaze import TvmazeProvider


tv_router = APIRouter(prefix='/api/v1/tv-scraper', tags=['tv'])
movie_router = APIRouter(prefix='/api/v1/movie-scraper', tags=['movies'])


def _tv() -> TvmazeProvider:
    return TvmazeProvider(get_scheduler(), get_settings().tvmaze_base_url, INTERACTIVE)


def _movie() -> imdb.ImdbProvider:
    return imdb.ImdbProvider(imdb.index_path())


async def _perform(coro):
    try:
        return await coro
    except SourcePaused as exc:
        raise HTTPException(429, exc.message) from None
    except NotFound as exc:
        raise HTTPException(404, exc.message) from None
    except NotReachable as exc:
        raise HTTPException(503, exc.message) from None
    except SourceError as exc:
        raise HTTPException(502, exc.message) from None


@tv_router.get('/search')
async def tv_search(_: AuthDep, q: str = Query(min_length=2, max_length=160)):
    async def run():
        return {'items': [asdict(c) for c in await _tv().search(q.strip(), None, Kind.SERIES)]}
    return await _perform(run_probe('Searching TV metadata', run()))


@tv_router.post('/{show_id}')
async def tv_preview(_: AuthDep, show_id: int = Path(gt=0, le=2**31 - 1)):
    async def run():
        provider = _tv()
        body = await provider._show(str(show_id))
        if not isinstance(body, dict) or body.get('id') != show_id or not isinstance(body.get('name'), str):
            raise NotReachable('tvmaze', 'TVmaze returned an invalid TV series entry.')
        embedded = body.get('_embedded')
        rows = embedded.get('episodes') if isinstance(embedded, dict) else None
        if not isinstance(rows, list) or len(rows) > 20000 or any(not isinstance(e, dict) for e in rows):
            raise NotReachable('tvmaze', 'TVmaze returned an invalid episode list.')
        details = await provider.details(str(show_id))
        episodes = await provider.episodes(str(show_id))
        seen = set()
        valid = []
        for e in episodes:
            if e.season == 0 or e.episode is None:
                continue  # Unnumbered specials cannot be assigned a normal episode number.
            if (type(e.season) is not int or type(e.episode) is not int or
                    e.season < 1 or e.episode < 1 or (e.season, e.episode) in seen or
                    (e.title is not None and not isinstance(e.title, str)) or
                    (e.air_date is not None and not isinstance(e.air_date, str))):
                raise NotReachable('tvmaze', 'TVmaze returned ambiguous TV episode numbering.')
            seen.add((e.season, e.episode))
            valid.append(e)
        valid.sort(key=lambda e: (e.season, e.episode))
        seasons = [{'number': n, 'episodes': sum(e.season == n for e in valid)}
                   for n in sorted({e.season for e in valid})]
        return {'series': asdict(details), 'seasons': seasons,
                'episodes': [asdict(e) for e in valid], 'numbering': 'TVmaze seasons',
                'source_url': f'https://www.tvmaze.com/shows/{show_id}',
                'attribution': 'TV data from TVmaze, CC BY-SA 4.0. Not affiliated with TVmaze.',
                'note': 'Unnumbered specials are omitted, not guessed. Searches and show details are cached.'}
    return await _perform(run_probe('Previewing TV series and episodes', run()))


@movie_router.get('/search')
async def movie_search(_: AuthDep, q: str = Query(min_length=2, max_length=160)):
    async def run():
        return {'items': [asdict(c) for c in await _movie().search(q.strip(), None, Kind.MOVIE)]}
    return await _perform(run_probe('Searching the installed IMDb movie index', run()))


@movie_router.post('/{title_id}')
async def movie_preview(_: AuthDep, title_id: str = Path(pattern=r'^tt[0-9]{7,12}$')):
    async def run():
        if not re.fullmatch(r'tt[0-9]{7,12}', title_id):
            raise HTTPException(422, 'Use an IMDb movie title ID.')
        details = await _movie().details(title_id)
        if details.kind != Kind.MOVIE:
            raise NotFound('imdb', 'That IMDb ID is not a movie.')
        return {'movie': asdict(details), 'source_url': f'https://www.imdb.com/title/{title_id}/',
                'attribution': 'Movie data from the official IMDb non-commercial dataset.',
                'note': 'Read from the installed IMDb dataset without a per-title network request. '
                        'The free dataset does not contain plots, artwork, or cast.'}
    return await _perform(run_probe('Previewing a movie from the local IMDb index', run()))
