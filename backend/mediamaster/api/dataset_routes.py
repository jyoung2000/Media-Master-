"""Authenticated dataset management; download URLs are fixed, never supplied by a client."""
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from mediamaster.activity.runner import JobBusy
from mediamaster.auth import AuthDep

router = APIRouter(prefix='/api/v1/datasets/imdb', tags=['datasets'])


class DatasetConfig(BaseModel):
    model_config = ConfigDict(extra='forbid')
    directory: str = Field(min_length=1, max_length=4096)
    enabled: StrictBool
    time: str = Field(pattern=r'^(?:[01][0-9]|2[0-3]):[0-5][0-9]$')
    timezone: str = Field(min_length=1, max_length=80)


@router.get('')
def status(_: AuthDep, request: Request) -> dict:
    return request.app.state.imdb_dataset.view()


@router.put('')
def configure(body: DatasetConfig, _: AuthDep, request: Request) -> dict:
    try:
        return request.app.state.imdb_dataset.save(body.model_dump())
    except JobBusy as exc:
        raise HTTPException(409, str(exc)) from None
    except (ValueError, OSError) as exc:
        raise HTTPException(422, str(exc)) from None


@router.post('/update', status_code=202)
def update(_: AuthDep, request: Request) -> dict:
    try:
        return {'job': request.app.state.imdb_dataset.update()}
    except JobBusy as exc:
        raise HTTPException(409, str(exc)) from None
    except (ValueError, OSError) as exc:
        raise HTTPException(422, str(exc)) from None
