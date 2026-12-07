"""User-requested anime search/scrape actions, on fixed provider endpoints only."""
from dataclasses import asdict

from fastapi import APIRouter, HTTPException, Path, Query

from mediamaster.auth import AuthDep
from mediamaster.activity.probe import run_probe
from mediamaster.config import get_settings
from mediamaster.sources import get_scheduler
from mediamaster.sources.anime_scraper import AnimeScraperProvider
from mediamaster.sources.base import Kind, NotFound, SourceError, SourcePaused
from mediamaster.sources.scheduler import INTERACTIVE

router = APIRouter(prefix='/api/v1/anime-scraper', tags=['anime'])


def provider():
    return AnimeScraperProvider(get_scheduler(), get_settings().tvmaze_base_url, INTERACTIVE)


async def perform(coro):
    try:
        return await coro
    except SourcePaused as exc:
        raise HTTPException(429, exc.message) from None
    except NotFound as exc:
        raise HTTPException(404, exc.message) from None
    except SourceError as exc:
        raise HTTPException(502, exc.message) from None


@router.get('/search')
async def search(_: AuthDep, q: str = Query(min_length=2, max_length=160)):
    async def run():
        return {'items': [asdict(c) for c in await provider().search(q.strip(), None, Kind.SERIES)]}
    return await perform(run_probe('Searching anime metadata', run()))


@router.post('/{show_id}')
async def scrape(_: AuthDep, show_id: int = Path(gt=0, le=2**31-1)):
    return await perform(run_probe('Scraping anime series and episodes', provider().scrape(str(show_id))))
