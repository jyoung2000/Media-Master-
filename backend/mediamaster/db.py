"""SQLite engine (WAL), session factory and migration runner.

Database calls are synchronous SQLAlchemy run from FastAPI's threadpool
(plain `def` endpoints). SQLite has no real async driver; this avoids an
extra dependency (aiosqlite) while keeping the event loop free.
"""

from collections.abc import Iterator
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session, sessionmaker

_MIGRATIONS = Path(__file__).resolve().parent / "migrations"

_engine: Engine | None = None
_SessionLocal: sessionmaker[Session] | None = None


def _basename(path: str | None) -> str | None:
    # SQLite's rtrim/replace approach builds a character set per row.
    return path.rsplit("/", 1)[-1] if path else path


def _on_connect(dbapi_conn, _record) -> None:
    dbapi_conn.create_function("media_basename", 1, _basename, deterministic=True)
    cur = dbapi_conn.cursor()
    cur.execute("PRAGMA journal_mode=WAL")
    cur.execute("PRAGMA synchronous=NORMAL")
    cur.execute("PRAGMA foreign_keys=ON")
    cur.execute("PRAGMA busy_timeout=30000")
    cur.close()


def make_engine(db_path: Path) -> Engine:
    eng = create_engine(
        f"sqlite:///{db_path}",
        connect_args={"check_same_thread": False},
        # The pool must be larger than everything that can hold a connection at once: the
        # 40 threadpool tokens of sync endpoints, asyncio.to_thread workers, the cache writer
        # and scans. A sync `get_db` teardown needs a threadpool token, so with a smaller pool
        # 40 threads waiting for a connection starve the requests holding one, and everything
        # stalls for the 30 s pool timeout (found in pass 5b). SQLite connections are cheap;
        # connections above pool_size are closed when returned, so idle memory is unchanged.
        pool_size=4,
        max_overflow=96,
    )
    event.listen(eng, "connect", _on_connect)
    return eng


def init_db(db_path: Path) -> Engine:
    """Create the engine, run migrations to head, and set up the session factory."""
    global _engine, _SessionLocal
    db_path.parent.mkdir(parents=True, exist_ok=True)
    _engine = make_engine(db_path)
    run_migrations(_engine)
    _SessionLocal = sessionmaker(bind=_engine, expire_on_commit=False)
    return _engine


def run_migrations(engine: Engine) -> None:
    cfg = Config()
    cfg.set_main_option("script_location", str(_MIGRATIONS))
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "head")


def dispose_db() -> None:
    global _engine, _SessionLocal
    if _engine is not None:
        _engine.dispose()
    _engine = None
    _SessionLocal = None


def get_engine() -> Engine:
    assert _engine is not None, "database not initialised"
    return _engine


def new_session() -> Session:
    assert _SessionLocal is not None, "database not initialised"
    return _SessionLocal()


def get_db() -> Iterator[Session]:
    assert _SessionLocal is not None, "database not initialised"
    db = _SessionLocal()
    try:
        yield db
    finally:
        db.close()
