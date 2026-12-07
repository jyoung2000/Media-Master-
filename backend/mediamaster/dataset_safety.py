"""Dataset paths are app data, never media; reservations survive changing install locations."""
from pathlib import Path
import threading

from mediamaster.config import get_settings

_mu = threading.RLock()
_reserved: dict[str, tuple[Path, ...]] = {}


def reserve(paths) -> None:
    key = str(get_settings().config_dir.resolve())
    with _mu:
        _reserved[key] = tuple({Path(p).resolve() for p in paths})


def roots() -> tuple[Path, ...]:
    config = get_settings().config_dir.resolve()
    with _mu:
        return (config / 'datasets', *_reserved.get(str(config), ()))


def protected(path: str | Path, *, ancestors: bool = False) -> bool:
    p = Path(path).resolve()
    return any(p == r or p.is_relative_to(r) or (ancestors and r.is_relative_to(p)) for r in roots())


def require_media_path(path: str | Path) -> None:
    if protected(path, ancestors=True):
        raise ValueError('Dataset storage is protected app data, not a media folder.')


def require_not_imdb(path: str | Path) -> None:
    # Other dataset importers intentionally discard their own downloads through the shared
    # deleter. Only protect IMDb here; all media writes use the broader guard above.
    config = get_settings().config_dir.resolve()
    p = Path(path).resolve()
    with _mu:
        dirs = (config / 'datasets' / 'imdb', config / 'datasets' / 'imdb.sqlite3',
                *_reserved.get(str(config), ()))
    if any(p == r or p.is_relative_to(r) or r.is_relative_to(p) for r in dirs):
        raise ValueError('IMDb dataset files are protected and cannot be removed by media operations.')
