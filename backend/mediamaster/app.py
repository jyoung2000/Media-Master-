"""FastAPI application factory and process entry point."""

import asyncio
import logging
import logging.handlers
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from mediamaster import __version__, sizes
from mediamaster.api.pipeline_routes import router as pipeline_router
from mediamaster.api.dataset_routes import router as dataset_router
from mediamaster.api.anime_scraper_routes import router as anime_scraper_router
from mediamaster.api.keyless_scraper_routes import movie_router, tv_router
from mediamaster.api.routes import router
from mediamaster.api.organize_routes import router as organize_router
from mediamaster.api.duplicate_routes import router as duplicate_router
from mediamaster.api.activity_routes import router as activity_router
from mediamaster.api.arr_routes import Offers, router as arr_router
from mediamaster.api.filemgr_actions import router as filemgr_actions_router
from mediamaster.api.filemgr_routes import router as filemgr_router
from mediamaster.api.history_routes import router as history_router
from mediamaster.api.backup_routes import router as backup_router
from mediamaster.api.compress_routes import router as compress_router
from mediamaster.api.post_routes import router as post_router
from mediamaster.api.extras_routes import router as extras_router
from mediamaster.api.source_routes import mapping_router
from mediamaster.api.source_routes import router as source_router
from mediamaster.api.suspicious_routes import router as suspicious_router
from mediamaster.config import Settings, get_settings
from mediamaster.db import dispose_db, init_db, new_session
from mediamaster.events import bus
from mediamaster.organize.processor import Processor
from mediamaster.sources import set_scheduler
from mediamaster.sources.scheduler import Scheduler
from mediamaster.sources.secrets import RedactingFilter
from mediamaster.share.web import router as share_router
from mediamaster.watcher import WatchService

log = logging.getLogger("mediamaster")

_CSP = (
    "default-src 'self'; img-src 'self' data: https:; connect-src 'self'; "
    "frame-ancestors 'none'; base-uri 'self'; form-action 'self'; object-src 'none'"
)
_SECURITY_HEADERS = [
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"same-origin"),
    (b"content-security-policy", _CSP.encode()),
]


class SecurityHeaders:
    """Pure ASGI middleware (does not buffer streaming responses)."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                message.setdefault("headers", [])
                message["headers"] = list(message["headers"]) + _SECURITY_HEADERS
            await send(message)

        await self.app(scope, receive, send_with_headers)


def setup_logging(settings: Settings) -> None:
    root = logging.getLogger("mediamaster")
    if any(getattr(h, "_mediamaster", False) for h in root.handlers):
        return
    settings.log_dir.mkdir(parents=True, exist_ok=True)
    # SPEC §3.1 retention: logs 10 MB × 5 files.
    handler = logging.handlers.RotatingFileHandler(
        settings.log_dir / "mediamaster.log", maxBytes=10 * 1024 * 1024, backupCount=5
    )
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    handler.addFilter(RedactingFilter())  # SPEC §5.2: key redaction in logs
    handler._mediamaster = True  # type: ignore[attr-defined]
    root.addHandler(handler)
    root.setLevel(settings.log_level.upper())


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        settings.config_dir.mkdir(parents=True, exist_ok=True)
        setup_logging(settings)
        init_db(settings.db_path)
        # A new install signs in with admin / admin; a database that already has an account is
        # left alone, so a changed password survives a restart (accounts.py).
        from mediamaster import accounts

        with new_session() as db:
            accounts.ensure_default_account(db)
            accounts.warn_if_default(db)
        bus.bind_loop(asyncio.get_running_loop())
        from mediamaster.activity.runner import runner as _activity_runner

        _activity_runner.reopen()  # a new app takes work again (its own shutdown may have been final)

        from mediamaster.imdb_dataset import ImdbDatasetService

        imdb_dataset = await asyncio.to_thread(ImdbDatasetService)
        _app.state.imdb_dataset = imdb_dataset

        def _recover() -> None:
            # Phase 10 (plan §3.4): the start-up order, once. Steps 1 to 4 come first; nothing else
            # runs before step 4 ends.
            from mediamaster.activity import recovery
            from mediamaster.compress.service import reconcile as reconcile_compress
            from mediamaster.organize.pipeline import recover_plan_reviews

            recovery.startup()
            with new_session() as db:
                recover_plan_reviews(db)
                sizes.recount_quarantine(db)  # the quarantine figure from the journal (plan §4)
                # Existing browse-only Other roots need a scan rule after upgrade.
                # Their organize/delete switches stay off: indexing does not move files.
                from mediamaster.models import LibraryRoot
                from mediamaster.organize import libraries
                from sqlalchemy import select
                for root in db.scalars(select(LibraryRoot).where(LibraryRoot.category == "other")):
                    libraries.sync_library_rule(db, root)
                db.commit()
                reconcile_compress(db)  # Phase 9: a Restore stopped partway: its job is not done

        await asyncio.to_thread(_recover)
        watch = WatchService(
            new_session, timers=settings.watch_enabled, threshold=settings.anime_threshold
        )
        _app.state.watch_service = watch
        await watch.start(defer_initial=(settings.config_dir / ".defer-startup-scans").is_file())
        scheduler = Scheduler(new_session)
        _app.state.scheduler = scheduler
        await scheduler.preload()  # limiter state read once, off the event loop
        set_scheduler(scheduler)
        processor = Processor(new_session, lambda: _app.state.scheduler)
        processor.bind(asyncio.get_running_loop())
        _app.state.processor = processor
        from mediamaster.speech import worker as speech_worker_mod

        speech = speech_worker_mod.SpeechWorker(new_session, lambda: _app.state.scheduler,
                                                settings)
        speech.start()  # sleeps on an event; does nothing while detection is off
        speech_worker_mod.set_worker(speech)
        _app.state.speech_worker = speech

        def _scanned(_rid) -> None:
            processor.kick(_rid)
            speech.kick()

        watch.on_scanned = _scanned
        from mediamaster.compress import service as compress_service

        compress = compress_service.CompressService(new_session, settings)
        compress_service.set_service(compress)
        compress.start(probe_at_start=settings.compress_probe_at_start)  # threads sleep until work arrives
        _app.state.compress = compress
        from mediamaster import post
        from mediamaster.maintenance import MaintenanceTimer

        notifier = post.Notifier(new_session)
        await asyncio.to_thread(notifier.reload)
        notifier.bind(asyncio.get_running_loop())
        post.set_notifier(notifier)
        _app.state.notifier = notifier
        maintenance = MaintenanceTimer(new_session)
        maintenance.start()
        datasets = None
        if settings.datasets_auto:
            from mediamaster.anime.datasets import DatasetTimer
            from mediamaster.sources.config_store import get_order

            def _local_on() -> bool:
                with new_session() as db:
                    return any(sid == "local" and on for sid, on in get_order(db)["anime"])

            datasets = DatasetTimer(lambda: _app.state.scheduler, new_session, settings, _local_on)
            datasets.start()
        dup_timer = None
        if settings.watch_enabled:
            from mediamaster.duplicates.scan import ScanTimer

            dup_timer = ScanTimer(new_session, settings.duplicate_scan_hours)
            dup_timer.start()
        if settings.datasets_auto:
            imdb_dataset.start()
        from mediamaster import share as share_links

        await asyncio.to_thread(share_links.start, settings, asyncio.get_running_loop())
        log.info("mediamaster %s started; config=%s", __version__, settings.config_dir)
        yield
        await imdb_dataset.stop()
        if dup_timer is not None:
            await dup_timer.stop()
        if datasets is not None:
            await datasets.stop()
        await maintenance.stop()
        await asyncio.to_thread(compress.stop)
        compress_service.set_service(None)
        await speech.stop()
        speech_worker_mod.set_worker(None)
        await watch.stop()
        await processor.stop()
        # Phase 10: every job is stopped and its thread ended before the database goes away.
        from mediamaster.activity.runner import runner as activity_runner

        await asyncio.to_thread(activity_runner.shutdown, 20.0, True)  # final: nothing starts after this
        # Requests released by shutdown can finish while the loop and database
        # are live. Share workers also need the scheduler until stopped.
        await asyncio.to_thread(share_links.stop)
        await notifier.stop()
        post.set_notifier(None)
        await scheduler.close()
        set_scheduler(None)
        dispose_db()

    app = FastAPI(
        title="mediamaster",
        version=__version__,
        lifespan=lifespan,
        docs_url="/api/docs",
        redoc_url=None,
        openapi_url="/api/openapi.json",
    )
    app.add_middleware(SecurityHeaders)
    app.state.arr_offers = Offers()
    app.include_router(arr_router)
    app.include_router(anime_scraper_router)
    app.include_router(tv_router)
    app.include_router(movie_router)
    app.include_router(dataset_router)
    app.include_router(source_router)
    app.include_router(mapping_router)
    app.include_router(duplicate_router)
    app.include_router(history_router)
    app.include_router(backup_router)
    app.include_router(compress_router)
    app.include_router(post_router)
    app.include_router(extras_router)
    app.include_router(organize_router)
    app.include_router(activity_router)
    app.include_router(filemgr_router)
    app.include_router(filemgr_actions_router)
    app.include_router(suspicious_router)
    app.include_router(share_router)
    app.include_router(pipeline_router)  # before `router`: it ends with the /api 404 catch-all
    app.include_router(router)
    _mount_frontend(app, settings.frontend_dir)
    return app


def _mount_frontend(app: FastAPI, dist: Path) -> None:
    index = dist / "index.html"
    if (dist / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")
    root = dist.resolve()

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str) -> FileResponse:
        if path.startswith("api/") or path == "api":
            raise HTTPException(404, "Not found")
        if path:
            candidate = (dist / path).resolve()
            if candidate.is_file() and candidate.is_relative_to(root):
                return FileResponse(candidate)
        if not index.is_file():
            raise HTTPException(404, "Frontend not built")
        return FileResponse(index, headers={"Cache-Control": "no-cache"})


class _AdminServer(uvicorn.Server):
    async def shutdown(self, sockets=None) -> None:
        # Uvicorn waits for open responses before entering lifespan cleanup.
        # A dashboard's event stream would otherwise keep Docker waiting forever.
        bus.close_streams()
        await super().shutdown(sockets=sockets)


def main() -> None:
    settings = get_settings()
    config = uvicorn.Config(
        "mediamaster.app:create_app",
        factory=True,
        host=settings.host,
        port=settings.port,
        workers=1,
        proxy_headers=True,
        forwarded_allow_ips="127.0.0.1",
        log_level=settings.log_level.lower(),
    )
    _AdminServer(config).run()


if __name__ == "__main__":
    main()
