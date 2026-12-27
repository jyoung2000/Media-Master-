"""Share links: the public pages (their own port) and the admin API (inside mediaMaster, signed in).

Public (`MEDIAMASTER_SHARE_PORT`, default 8643; the only port a tunnel or proxy should expose):
  /s/{token}  the watch page: embedded player, movie/show info, Discord/iMessage/oEmbed tags
  /e/{token}  a bare player for embeds; /v /p video and preview; /t /c /m stills, card, poster
  /i /d       image and (when allowed) the original file; /healthz
Admin (`/api/v1/shares...`, mediaMaster's sign-in): list, create (from a media file id or a library
path), change, retry, re-match, delete, and the public address setting.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import mimetypes
import re
import secrets
import threading
import time
from email.utils import formatdate
from pathlib import Path
from urllib.parse import quote, urlsplit

from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

from mediamaster.auth import AuthDep, DbDep
from mediamaster.models import MediaFile

from . import accent, cachefs, config, db, locate, media, metadata, series, watch
from . import discord as inline

log = logging.getLogger("mediamaster.share")
BASE = Path(__file__).parent
templates = Jinja2Templates(directory=BASE / "templates")
# Browser and CDN caches outlive container updates. Keep these URLs stable
# between builds only when the corresponding player code is unchanged.
templates.env.globals["assets"] = {
    name: f"/static/{name}?v={hashlib.sha256((BASE / 'static' / name).read_bytes()).hexdigest()[:12]}"
    for name in ("share.css", "series.css", "series.js", "player.css", "player.js", "pgs.js")
}

BOT_RE = re.compile(
    r"bot|crawl|spider|facebookexternalhit|slack|whatsapp|telegram|discord|skype|preview|embed|"
    r"curl|wget|python-requests|httpx|go-http-client",
    re.I,
)
CHUNK = 512 * 1024


# ---------------------------------------------------------------- helpers

def fmt_dur(sec: float | None) -> str:
    sec = int(round(sec or 0))
    h, m, s = sec // 3600, sec % 3600 // 60, sec % 60
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def urls(s: dict) -> dict:
    b, t = config.PUBLIC_BASE_URL, s["token"]
    ext = Path(s["src_path"]).suffix.lower()
    revision = (s.get("options") or {}).get("background_version")
    return {
        "page": f"{b}/s/{t}",
        "embed": f"{b}/e/{t}",
        "video": f"{b}/v/{t}.mp4",
        "stream": f"{b}/stream/{t}.mp4",
        "inline": f"{b}/play/{t}.mp4",
        "preview": f"{b}/p/{t}.mp4",
        "thumb": f"{b}/t/{t}.jpg" + (f"?v={revision}" if revision else ""),
        "card": f"{b}/c/{t}.jpg?v={(s.get('meta') or {}).get('at', 0)}",
        "oembed": f"{b}/oembed/{t}.json",
        "image": f"{b}/i/{t}{ext}",
        "download": f"{b}/d/{t}",
    }


def describe(s: dict) -> str:
    if s["kind"] == "image":
        return f"Image · {s['width']}×{s['height']}"
    bits = [("♪ " if s["kind"] == "audio" else "▶ ") + fmt_dur(s["duration"])]
    if s["kind"] == "video" and s["height"]:
        bits.append(f"{min(s['width'], s['height'])}p")
    return " · ".join(bits)


def file_response(request: Request, path: Path, media_type: str, download_name: str | None = None) -> Response:
    """A file with HTTP Range support (seeking, and the Discord/iOS players need it)."""
    try:
        st = path.stat()
    except OSError:
        raise HTTPException(404) from None
    size = st.st_size
    headers = {
        "Accept-Ranges": "bytes",
        "Cache-Control": "no-cache, must-revalidate",
        "Content-Disposition": "inline",
        "Last-Modified": formatdate(st.st_mtime, usegmt=True),
        "ETag": f'"{int(st.st_mtime)}-{size}"',
    }
    if download_name:
        ascii_name = download_name.encode("ascii", "ignore").decode() or "download"
        headers["Content-Disposition"] = f'attachment; filename="{ascii_name}"; filename*=UTF-8\'\'{quote(download_name)}'
    start, end, code = 0, size - 1, 200
    rng = request.headers.get("range")
    if rng and size > 0:
        m = re.fullmatch(r"\s*bytes=(\d*)-(\d*)\s*(?:,.*)?", rng)
        if not m or (not m.group(1) and not m.group(2)):
            return Response(status_code=416, headers={"Content-Range": f"bytes */{size}"})
        if not m.group(1):
            start = max(0, size - int(m.group(2)))
        else:
            start = int(m.group(1))
            if m.group(2):
                end = min(int(m.group(2)), size - 1)
        if start >= size or start > end:
            return Response(status_code=416, headers={"Content-Range": f"bytes */{size}"})
        code = 206
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    length = max(0, end - start + 1)
    headers["Content-Length"] = str(length)
    if request.method == "HEAD":
        return Response(status_code=code, headers=headers, media_type=media_type)

    def body():
        with open(path, "rb") as f:
            f.seek(start)
            left = length
            while left > 0:
                chunk = f.read(min(CHUNK, left))
                if not chunk:
                    break
                left -= len(chunk)
                yield chunk

    return StreamingResponse(body(), status_code=code, headers=headers, media_type=media_type)


def message(request: Request, title: str, text: str, code: int = 404, refresh: bool = False) -> HTMLResponse:
    return templates.TemplateResponse(request, "message.html", {"site": config.SITE_NAME, "title": title,
                                                                 "text": text, "refresh": refresh},
                                      status_code=code)


def live(token: str) -> dict | None:
    """The share, brought up to date with its file (followed after a move, re-prepared after Compress)."""
    s = db.get_live(token)
    return media.refresh(s) if s else None


def ready_share(token: str, kinds: tuple[str, ...]) -> dict:
    s = db.get_live(token)
    if not s or s["status"] != "ready" or s["kind"] not in kinds:
        raise HTTPException(404)
    return s


def source_or_404(s: dict) -> Path:
    try:
        return media.source_path(s)
    except media.Gone:
        raise HTTPException(404) from None


# ---------------------------------------------------------------- public app

pub = APIRouter()


@pub.get("/", response_class=HTMLResponse)
def public_root(request: Request):
    return message(request, config.SITE_NAME, "Nothing to see here. Open a share link.")


@pub.api_route("/s/{token}", methods=["GET", "HEAD"], response_class=HTMLResponse)
def share_page(request: Request, token: str):
    s = live(token)
    if not s:
        return message(request, "Link not found", "This share has expired or was removed.")
    if s["kind"] == "series":
        if request.method == "GET" and not BOT_RE.search(request.headers.get("user-agent", "")):
            db.add_view(token)
        color = accent.color(s)
        response = templates.TemplateResponse(request, "series.html", {
            "title": s["title"], "token": token, "site": config.SITE_NAME,
            "theme": color, "ink": accent.ink(color),
            "playlist": series.public_list(s), "url": urls(s)["page"],
            "cover": s["options"].get("cover"), "base": config.PUBLIC_BASE_URL,
        })
        response.headers["Cache-Control"] = "private, no-store"
        return response
    if s["status"] == "gone":
        return message(request, "Not available right now",
                       "The file for this link is being moved or is not in the library at the moment. "
                       "The link itself still works: try again later.", 503, refresh=True)
    return render_share(request, s)


def _series(token: str) -> dict:
    s = db.get_live(token)
    if not s or s["kind"] != "series":
        raise HTTPException(404)
    return s


@pub.get("/series/{token}/items")
def playlist(token: str):
    return JSONResponse(series.public_list(_series(token)), headers={"Cache-Control": "private, no-store"})


@pub.api_route("/series/{token}/{index}.mp4", methods=["GET", "HEAD"])
def episode_file(request: Request, token: str, index: int):
    return file_response(request, series.asset(_series(token), index), "video/mp4")


def watch_share(token: str) -> dict:
    s = db.get_live(token)
    if not s:
        raise HTTPException(404)
    return s


@pub.get("/watch/{token}/{item}/options")
def watch_options(token: str, item: str):
    return JSONResponse(watch.options(watch_share(token), item), headers={"Cache-Control": "private, no-store"})


@pub.api_route("/watch/{token}/{item}/quality/{quality}", methods=["GET", "HEAD"])
def watch_video(request: Request, token: str, item: str, quality: str):
    # Extension-based edge caches can fetch an entire MP4 before returning a late byte range.
    path = watch.asset(watch_share(token), item, quality)
    response = file_response(request, path, "video/mp4")
    response.headers["Cache-Control"] = "private, no-store, no-transform"
    return response


@pub.api_route("/watch/{token}/{item}/{name}", methods=["GET", "HEAD"])
def watch_track(request: Request, token: str, item: str, name: str):
    response = file_response(request, *watch.track(watch_share(token), item, name))
    response.headers["Cache-Control"] = "private, no-store, no-transform"
    return response


@pub.api_route("/series/{token}/{index}.jpg", methods=["GET", "HEAD"])
def episode_thumb(request: Request, token: str, index: int):
    return file_response(request, series.asset(_series(token), index, thumb=True), "image/jpeg")


def _card_details(meta: dict) -> str:
    # Catalog runtime can differ from a clip or a repaired share.
    parts = [metadata.rating_text(meta), str(meta.get("year") or ""),
             ", ".join((meta.get("genres") or [])[:3])]
    return " · ".join(filter(None, parts))[:250]


def render_share(request: Request, s: dict, *, video_link: bool = False):
    token = s["token"]
    ua = request.headers.get("user-agent", "")
    ready = s["status"] == "ready"
    if ready and request.method == "GET" and not BOT_RE.search(ua):
        db.add_view(token)

    u = urls(s)
    if video_link:
        u["page"] = u["video"]
    # Preserve both published forms of the cache-busting query.
    key = "discord" if request.query_params.get("discord") else "watch"
    retry = request.query_params.get(key, "")
    if not re.fullmatch(r"[0-9]{1,16}", retry):
        retry = ""
    if retry:
        u["page"] += f"?{key}={retry}"
        # The unfurler can cache the nested video independently of the page.
        if key == "watch":
            u["inline"] += f"?watch={retry}"
    discord = bool(retry) or "discord" in ua.lower()
    color = accent.color(s)
    ctx = {
        "discord": discord,
        "site": config.SITE_NAME, "theme": color, "ink": accent.ink(color), "s": s, "u": u, "ready": ready,
        "desc": describe(s) if ready else "Processing…", "pct": int((s["progress"] or 0) * 100),
        "download": bool(s["options"].get("allow_download")),
        "og_video": None, "vw": s["width"], "vh": s["height"],
        "og_image": u["thumb"], "og_w": s["thumb_w"], "og_h": s["thumb_h"], "og_image_type": "image/jpeg",
    }
    if ready and s["kind"] in ("video", "audio"):
        short = any(b in ua.lower() for b in config.SHORT_PREVIEW_BOTS)
        if discord and s["kind"] == "video":
            # A missing rendition leaves a clickable watch card. The short
            # Apple preview must never become Discord's playback URL.
            if inline.available(s):
                ctx["og_video"] = u["inline"]
                ctx["vw"], ctx["vh"] = config.INSPECTION_SIZE if inline.use_poster_track(s) else inline.output_size(s)
        elif s["preview"] == "preview" and (short or (s["kind"] == "audio" and not discord)):
            ctx["og_video"] = u["preview"]
            if s["kind"] == "video":
                ctx["vw"], ctx["vh"] = media.fit(s["width"], s["height"], 480)
        else:
            ctx["og_video"] = u["stream"]
    elif ready and s["kind"] == "image":
        ext = Path(s["src_path"]).suffix.lower()
        if ext in config.BROWSER_IMAGE_EXT and (s["size"] or 0) <= 8 * 1024 * 1024:
            ctx.update(og_image=u["image"], og_w=s["width"], og_h=s["height"],
                       og_image_type=mimetypes.guess_type("x" + ext)[0] or "image/jpeg")
        ctx["inline_image"] = f"/i/{token}{ext}" if ext in config.BROWSER_IMAGE_EXT else f"/t/{token}.jpg"

    meta = s.get("meta") if ready else None
    if meta and meta.get("matched"):
        plot = meta.get("plot") or meta.get("show_plot")
        ctx.update(
            meta=meta, info_line=metadata.info_line(meta), link_url=metadata.link_url(meta),
            rating=metadata.rating_text(meta), runtime=metadata.fmt_runtime(meta.get("runtime")),
            ep_tag=metadata.episode_tag(meta),
        )
        if plot:
            ctx["desc"] = plot if len(plot) <= 300 else plot[:297].rsplit(" ", 1)[0] + "…"
        if discord:
            ctx["desc"] = _card_details(meta) or s["title"]
        if meta.get("card"):
            ctx.update(og_image=u["card"], og_w=meta["card_w"], og_h=meta["card_h"], og_image_type="image/jpeg")

    resp = templates.TemplateResponse(request, "share.html", ctx)
    resp.headers["Vary"] = "User-Agent"
    resp.headers["Cache-Control"] = "no-cache" if ready else "no-store"
    resp.headers["X-Robots-Tag"] = "noindex"
    return resp


@pub.api_route("/e/{token}", methods=["GET", "HEAD"], response_class=HTMLResponse)
def embed_page(request: Request, token: str):
    s = ready_share(token, ("video", "audio"))
    return templates.TemplateResponse(request, "embed.html", {"s": s, "site": config.SITE_NAME})


@pub.api_route("/v/{token}.mp4", methods=["GET", "HEAD"])
def video_file(request: Request, token: str):
    s = ready_share(token, ("video", "audio"))
    if discord_probe(request) and s["kind"] == "video" and (
        (s.get("meta") or {}).get("matched") or inline.use_poster_track(s)
    ):
        resp = render_share(request, s, video_link=True)
    else:
        resp = stream_response(request, s)
        count_start(request, resp, token)
    return vary_video(resp)


def count_start(request: Request, resp: Response, token: str) -> None:
    # Count successful initial loads, excluding seeks, HEAD, crawlers and our own watch page.
    if (request.method == "GET" and (resp.status_code == 200 or
            resp.headers.get("content-range", "").startswith("bytes 0-"))
            and not BOT_RE.search(request.headers.get("user-agent", ""))):
        db.add_view(token)


def discord_probe(request: Request) -> bool:
    return "discordbot" in request.headers.get("user-agent", "").lower() and "range" not in request.headers


def vary_video(resp: Response) -> Response:
    # Shared caches may key MP4s by URL alone. Never cache the two representations.
    resp.headers["Vary"] = "User-Agent, Range"
    resp.headers["Cache-Control"] = "private, no-store"
    return resp


@pub.api_route("/play/{token}.mp4", methods=["GET", "HEAD"])
def inline_file(request: Request, token: str):
    s = ready_share(token, ("video",))
    # Discordbot inspects video before it creates the card. The media player
    # issues its own range requests. Never share cache entries between them.
    track = media.cache_dir(token) / inline.INDEX
    try:
        path = inline.playback_path(s)
    except media.Gone:
        raise HTTPException(404) from None
    if discord_probe(request) and track.is_file() and path.is_file():
        path = track
    resp = file_response(request, path, "video/mp4")
    count_start(request, resp, token)
    return vary_video(resp)


@pub.api_route("/stream/{token}.mp4", methods=["GET", "HEAD"])
def stream_file(request: Request, token: str):
    # Existing cards and non-Discord clients keep the source-quality stream.
    return stream_response(request, ready_share(token, ("video", "audio")))


def stream_response(request: Request, s: dict):
    try:
        p = media.served_path(s)
    except media.Gone:
        raise HTTPException(404) from None
    return file_response(request, p, "video/mp4")


@pub.api_route("/p/{token}.mp4", methods=["GET", "HEAD"])
def preview_file(request: Request, token: str):
    s = ready_share(token, ("video", "audio"))
    try:
        p = media.preview_path(s) or media.served_path(s)
    except media.Gone:
        raise HTTPException(404) from None
    return file_response(request, p, "video/mp4")


@pub.api_route("/t/{token}.jpg", methods=["GET", "HEAD"])
def thumb_file(request: Request, token: str):
    s = db.get_live(token)
    if not s:
        raise HTTPException(404)
    return file_response(request, media.thumb_path(s), "image/jpeg")


@pub.api_route("/c/{token}.jpg", methods=["GET", "HEAD"])
def card_file(request: Request, token: str):
    if not db.get_live(token):
        raise HTTPException(404)
    return file_response(request, media.cache_dir(token) / "card.jpg", "image/jpeg")


@pub.api_route("/m/{token}/{name}.jpg", methods=["GET", "HEAD"])
def meta_image(request: Request, token: str, name: str):
    if name not in ("poster", "backdrop", "still") or not db.get_live(token):
        raise HTTPException(404)
    return file_response(request, media.cache_dir(token) / f"meta_{name}.jpg", "image/jpeg")


@pub.api_route("/oembed/{token}.json", methods=["GET", "HEAD"])
def oembed(token: str):
    """Optional author metadata for clients supporting oEmbed."""
    s = db.get_live(token)
    m = (s or {}).get("meta") or {}
    if not m.get("matched"):
        raise HTTPException(404)
    data = {"version": "1.0", "type": "link", "title": s["title"], "provider_name": config.SITE_NAME,
            "provider_url": config.PUBLIC_BASE_URL}
    line, url = _card_details(m), metadata.link_url(m)
    if line:
        data["author_name"] = line
    if url:
        data["author_url"] = url
    return data


@pub.api_route("/i/{token}.{ext}", methods=["GET", "HEAD"])
def image_file(request: Request, token: str, ext: str):
    s = ready_share(token, ("image",))
    p = source_or_404(s)
    return file_response(request, p, mimetypes.guess_type(p.name)[0] or "application/octet-stream")


@pub.api_route("/d/{token}", methods=["GET", "HEAD"])
def download_file(request: Request, token: str):
    s = ready_share(token, ("video", "audio", "image"))
    if not s["options"].get("allow_download"):
        raise HTTPException(404)
    p = source_or_404(s)
    return file_response(request, p, mimetypes.guess_type(p.name)[0] or "application/octet-stream", p.name)


@pub.get("/healthz")
def healthz():
    return {"ok": True}


_PUBLIC_CSP = ("default-src 'self'; img-src 'self' data: https:; media-src 'self'; style-src 'self' 'unsafe-inline'; "
               "script-src 'self' 'unsafe-inline'; frame-ancestors *; base-uri 'none'; form-action 'none'; "
               "object-src 'none'")


def make_public_app() -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.include_router(pub)
    app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")

    @app.middleware("http")
    async def headers(request: Request, call_next):
        resp = await call_next(request)
        if "discordbot" in request.headers.get("user-agent", "").lower():
            # Share tokens grant access. Log only the route pattern, never the URL.
            route = getattr(request.scope.get("route"), "path", "other")
            log.info("Discordbot %s %s %s", request.method, route, resp.status_code)
        resp.headers.setdefault("Content-Security-Policy", _PUBLIC_CSP)
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("Referrer-Policy", "no-referrer")
        return resp

    return app


# ---------------------------------------------------------------- the public listener

_server = None
_thread: threading.Thread | None = None


def start_public(port: int, host: str = "0.0.0.0") -> bool:
    """Serve the public pages on `port` in a thread of their own. When the port is taken, uvicorn
    logs it and the thread ends; mediaMaster itself keeps running (Settings shows it)."""
    global _server, _thread
    import uvicorn

    if port <= 0 or (_thread is not None and _thread.is_alive()):
        return False
    cfg = uvicorn.Config(make_public_app(), host=host, port=port, proxy_headers=True, forwarded_allow_ips="*",
                         log_level="warning", timeout_keep_alive=30)
    _server = uvicorn.Server(cfg)

    def run() -> None:
        try:
            _server.run()
        except SystemExit:
            log.warning("share links: port %s is not free; share pages are not served", port)

    _thread = threading.Thread(target=run, name="share-public", daemon=True)
    _thread.start()
    log.info("share links: public pages on :%s, public address %s", port, config.PUBLIC_BASE_URL)
    return True


def stop_public(timeout: float = 5.0) -> None:
    global _server, _thread
    if _server is not None:
        _server.should_exit = True
    if _thread is not None:
        _thread.join(timeout)
    _server, _thread = None, None


def public_running() -> bool:
    return _thread is not None and _thread.is_alive()


# ---------------------------------------------------------------- admin API

router = APIRouter(prefix="/api/v1")


def pretty_title(p: Path) -> str:
    stem = p.stem
    if " " not in stem:
        stem = re.sub(r"[._]+", " ", stem)
    return stem.strip()[:200] or p.name


def parse_ts(v: str | float | None) -> float:
    if v is None or str(v).strip() == "":
        return 0.0
    try:
        parts = [float(x) for x in str(v).strip().split(":")]
    except ValueError:
        raise HTTPException(400, f"Bad time '{v}': use seconds or h:mm:ss") from None
    total = 0.0
    for x in parts:
        total = total * 60 + x
    return max(0.0, total)


def meta_summary(m: dict | None, poster_url: str | None = None) -> dict | None:
    if not m:
        return None
    plot = m.get("plot") or m.get("show_plot") or ""
    return {
        "matched": bool(m.get("matched")), "type": m.get("type"),
        "title": metadata.display_title(m) if m.get("matched") else None,
        "line": metadata.info_line(m) if m.get("matched") else None,
        "plot": plot[:280], "sources": m.get("sources", []), "errors": m.get("errors"),
        "link": metadata.link_url(m), "card": bool(m.get("card")),
        "poster": poster_url if m.get("poster") else None,
    }


def share_json(s: dict) -> dict:
    expired = bool(s["expires_at"] and s["expires_at"] < time.time())
    m, t = s.get("meta") or {}, s["token"]
    links = urls(s)
    category = accent.category(s)
    color = accent.colors()[category]
    video = links["video"] if s["kind"] == "video" and s["status"] == "ready" and not expired else None
    discord_error = None
    if video and not inline.available(s):
        video = None
        if t in inline.failed:
            discord_error = "Could not prepare full playback for Discord. The browser link still works."
    thumb = None
    if s["options"].get("cover") is not None or (s["status"] == "ready" and s["kind"] != "series"):
        revision = m.get("at") or s["options"].get("background_version", 0)
        thumb = f"/api/v1/shares/{t}/thumb?v={revision}"
    return {
        **{k: s[k] for k in ("token", "kind", "title", "status", "progress", "error", "mode", "width", "height",
                             "duration", "size", "views", "created_at", "expires_at", "src_path", "options",
                             "file_uid")},
        "permanent": s["expires_at"] is None,
        "accent": color, "category": category, "accent_ink": accent.ink(color),
        "accent_revision": m.get("accent_revision"),
        "url": links["page"],
        "discord_url": video,
        "discord_error": discord_error,
        "discord_message": video,  # Older clients also copy only the URL.
        "thumb": thumb,
        "expired": expired,
        "meta": meta_summary(m, f"/api/v1/shares/{t}/poster") if m else None,
    }


class SeriesIn(BaseModel):
    path: str
    title: str | None = Field(None, max_length=200)
    quality: str | None = None
    expires_hours: float | None = None


class ShareIn(BaseModel):
    file_id: int | None = None
    path: str | None = None
    title: str | None = Field(None, max_length=200)
    quality: str | None = None
    expires_hours: float | None = None  # None or 0 = permanent
    start: str | None = None
    end: str | None = None
    audio_index: int | None = None
    sub_index: int | None = None
    allow_download: bool = False
    metadata: bool = True
    meta_id: str | None = None
    card: bool = True
    reuse: bool = True  # a permanent link to the same file and options is handed back, not made twice


class MetaIn(BaseModel):
    meta_id: str | None = None
    enabled: bool = True


class SharePatch(BaseModel):
    title: str | None = Field(None, max_length=200)
    expires_hours: float | None = None


class ShareSettings(BaseModel):
    base_url: str | None = Field(None, max_length=300)
    accents: dict[str, str] | None = None


def _expiry(hours: float | None) -> float | None:
    return time.time() + hours * 3600 if hours and hours > 0 else None


def _resolve(db_: DbDep, body_file_id: int | None, body_path: str | None) -> tuple[Path, str | None]:
    """The file to share, from a media file id or a path inside the libraries; and its uid."""
    from mediamaster.config import get_settings
    from mediamaster.organize import libraries

    # The library folders; before any are set up, the data folder. Never anything else.
    allowed = libraries.allowed_roots(db_) or [Path(get_settings().data_dir).resolve()]
    if body_file_id is not None:
        m = db_.get(MediaFile, body_file_id)
        if m is None or m.gone_at is not None:
            raise HTTPException(404, "File not found")
        p, uid = Path(m.path), m.uid
    elif body_path:
        p = Path(body_path)
        uid = None
    else:
        raise HTTPException(400, "Choose a file to share.")
    if not p.is_file():
        raise HTTPException(404, "The file is no longer there.")
    if not libraries.is_allowed(p, allowed):
        raise HTTPException(403, "Only files in your libraries can be shared.")
    if not config.kind_of(p):
        raise HTTPException(400, "Only videos, music and pictures can be shared.")
    return p, uid


def _require_share(token: str) -> dict:
    s = db.get(token)
    if not s:
        raise HTTPException(404, "Share not found")
    return s


@router.get("/shares")
def list_shares(_: AuthDep, db_: DbDep, file_id: int | None = None, path: str | None = None) -> dict:
    if file_id is not None:
        m = db_.get(MediaFile, file_id)
        rows = db.all_shares(m.path, m.uid) if m else []
    else:
        rows = db.all_shares(path)
    return {"shares": [share_json(s) for s in rows], **_settings_json(db_)}


@router.post("/shares/series")
def create_series(body: SeriesIn, _: AuthDep, db_: DbDep) -> dict:
    root = series.folder(db_, body.path)
    items = series.snapshot(root)
    token = secrets.token_urlsafe(12)
    opts = {"count": len(items), "ready": 0, "failed": 0,
            "quality": body.quality if body.quality in config.QUALITIES else config.DEFAULT_QUALITY}
    out = media.cache_dir(token)
    out.mkdir(parents=True)
    try:
        series.save(token, items)
        s = db.create(token, "series", str(root), (body.title or "").strip() or root.name,
                      _expiry(body.expires_hours), opts)
    except Exception:
        cachefs.discard_tree(out)
        raise
    media.enqueue(token)
    return share_json(s)


@router.get("/shares/probe")
async def probe_file(_: AuthDep, db_: DbDep, file_id: int | None = None, path: str | None = None) -> dict:
    """What the Share dialog offers for this file: its kind, size, audio and subtitle tracks."""
    p, _uid = await asyncio.to_thread(_resolve, db_, file_id, path)
    kind = config.kind_of(p)
    if kind == "image":
        return {"kind": kind, "name": p.name, "title": pretty_title(p), "size": p.stat().st_size,
                "audio": [], "subs": []}
    try:
        info = await media.probe(p)
    except media.JobError as e:
        raise HTTPException(422, str(e)) from None
    v = media.video_stream(info)
    if kind == "video" and not v:
        kind = "audio"
    w, h = media.display_dims(v) if v else (0, 0)

    def tag(s, k):
        return (s.get("tags") or {}).get(k) or (s.get("tags") or {}).get(k.upper())

    return {
        "kind": kind, "name": p.name, "title": pretty_title(p), "size": p.stat().st_size,
        "duration": media.duration(info, v), "width": w, "height": h,
        "vcodec": v.get("codec_name") if v else None,
        "hdr": bool(v and v.get("color_transfer") in media.HDR_TRC),
        "audio": [{"index": s["index"], "codec": s.get("codec_name"), "channels": s.get("channels"),
                   "lang": tag(s, "language"), "title": tag(s, "title"),
                   "default": bool(s.get("disposition", {}).get("default"))}
                  for s in media.streams(info, "audio")],
        "subs": [{"index": s["index"], "codec": s.get("codec_name"), "lang": tag(s, "language"),
                  "title": tag(s, "title"), "bitmap": s.get("codec_name") in media.BITMAP_SUBS,
                  "forced": bool(s.get("disposition", {}).get("forced"))}
                 for s in media.streams(info, "subtitle")],
    }


@router.post("/shares")
def create_share(body: ShareIn, _: AuthDep, db_: DbDep) -> dict:
    p, uid = _resolve(db_, body.file_id, body.path)
    kind = config.kind_of(p)
    start, end = parse_ts(body.start), parse_ts(body.end)
    if end and start >= end:
        raise HTTPException(400, "End time must be after start time")
    opts = {
        "quality": body.quality if body.quality in config.QUALITIES else config.DEFAULT_QUALITY,
        "start": start, "end": end, "audio_index": body.audio_index, "sub_index": body.sub_index,
        "allow_download": body.allow_download,
        "metadata": body.metadata and kind == "video", "meta_id": (body.meta_id or "").strip() or None,
        "card": body.card, "auto_title": not (body.title or "").strip(),
    }
    if kind == "video":
        opts["classified_as"] = accent.classification(db_, p)
    title = (body.title or "").strip()[:200] or pretty_title(p)
    expires_at = _expiry(body.expires_hours)
    if body.reuse and expires_at is None:
        same = ("quality", "start", "end", "audio_index", "sub_index")
        for old in db.all_shares(str(p), uid):
            if (old["expires_at"] is None and old["status"] != "error"
                    and all(old["options"].get(k) == opts[k] for k in same)):
                if body.allow_download and not old["options"].get("allow_download"):
                    db.update(old["token"], options={**old["options"], "allow_download": True})
                    old = db.get(old["token"])
                return {**share_json(old), "reused": True}
    token = secrets.token_urlsafe(8)
    s = db.create(token, kind, str(p), title, expires_at, opts, file_uid=uid)
    media.enqueue(token)
    return share_json(s)


@router.patch("/shares/{token}")
def patch_share(token: str, body: SharePatch, _: AuthDep) -> dict:
    _require_share(token)
    fields: dict = {}
    if body.title is not None and body.title.strip():
        fields["title"] = body.title.strip()[:200]
    if body.expires_hours is not None:
        fields["expires_at"] = _expiry(body.expires_hours)
    if fields:
        db.update(token, **fields)
    return share_json(db.get(token))


@router.post("/shares/{token}/retry")
def retry_share(token: str, _: AuthDep) -> dict:
    s = _require_share(token)
    if s["kind"] == "series":
        if s["status"] != "error" and (s["status"] != "ready" or not s["options"].get("failed")):
            raise HTTPException(409, "No failed episodes to retry.")
        series.retry(token)
    db.update(token, status="queued", progress=0, error=None)
    media.enqueue(token)
    return share_json(db.get(token))


@router.post("/shares/{token}/meta")
async def rematch_share(token: str, body: MetaIn, _: AuthDep) -> dict:
    s = _require_share(token)
    if s["status"] != "ready":
        raise HTTPException(409, "Wait until the link is ready.")
    if s["kind"] != "video":
        raise HTTPException(400, "Movie and show info is for videos.")
    try:
        await asyncio.to_thread(locate.current, s)
        s = await media.refresh_metadata(token, body.meta_id, body.enabled)
    except media.Gone:
        raise HTTPException(409, "The file is not in the library right now.") from None
    return share_json(s)


class RevokeLinks(BaseModel):
    tokens: list[str] = Field(min_length=1)


@router.post("/shares/revoke")
def revoke_shares(body: RevokeLinks, _: AuthDep) -> dict:
    removed = db.revoke(body.tokens)
    for token in removed:
        media.clear_cache(token)
    return {"removed": len(removed)}


@router.delete("/shares/{token}")
def delete_share(token: str, _: AuthDep) -> dict:
    _require_share(token)
    media.purge(token)
    return {"ok": True}


class BackgroundIn(BaseModel):
    seconds: float | None = Field(ge=0, allow_inf_nan=False)


def _background_share(token: str) -> dict:
    s = db.get_live(token)
    if not s:
        raise HTTPException(404, "This link is no longer available.")
    if s["kind"] != "video" or s["status"] != "ready" or not s.get("duration"):
        raise HTTPException(409, "Wait for a video share to be ready.")
    return s


@router.get("/shares/{token}/backgrounds")
def background_choices(token: str, _: AuthDep):
    from . import frames

    try:
        return JSONResponse(frames.suggest(_background_share(token)), headers={"Cache-Control": "private, no-store"})
    except (media.Gone, media.JobError, OSError) as exc:
        raise HTTPException(409, "Could not find background shots for this video.") from exc


@router.get("/shares/{token}/background")
def background_preview(token: str, seconds: float, _: AuthDep):
    from . import frames

    try:
        data = frames.preview(_background_share(token), seconds)
        return Response(data, media_type="image/jpeg", headers={"Cache-Control": "private, no-store"})
    except (media.Gone, media.JobError, OSError) as exc:
        raise HTTPException(422, "Choose a frame inside this shared video.") from exc


@router.post("/shares/{token}/background")
async def change_background(token: str, body: BackgroundIn, _: AuthDep):
    from . import frames

    try:
        await frames.apply(_background_share(token), body.seconds)
    except media.JobError as exc:
        raise HTTPException(409, str(exc)) from exc
    except (media.Gone, OSError) as exc:
        raise HTTPException(409, "The video or its artwork is not available.") from exc
    return share_json(_require_share(token))


@router.get("/shares/{token}/thumb")
def share_thumb(token: str, request: Request, _: AuthDep) -> Response:
    s = _require_share(token)
    if s["kind"] == "series":
        idx = s["options"].get("cover")
        if idx is None:
            raise HTTPException(404)
        return file_response(request, series.asset(s, idx, thumb=True), "image/jpeg")
    d = media.cache_dir(token)
    p = d / "card.jpg" if (s.get("meta") or {}).get("card") and (d / "card.jpg").is_file() else media.thumb_path(s)
    return file_response(request, p, "image/jpeg")


@router.get("/shares/{token}/poster")
def share_poster(token: str, request: Request, _: AuthDep) -> Response:
    _require_share(token)
    return file_response(request, media.cache_dir(token) / "meta_poster.jpg", "image/jpeg")


def _settings_json(db_) -> dict:
    from mediamaster.config import get_settings
    from mediamaster.settings_store import get_setting

    saved = str(get_setting(db_, "share_base_url") or "")
    return {"accents": accent.palette(db_), "default_accents": accent.DEFAULTS,
            "base_url": saved, "public_url": config.PUBLIC_BASE_URL, "port": get_settings().share_port,
            "listening": public_running(), "https": config.PUBLIC_BASE_URL.startswith("https://")}


@router.get("/shares-settings")
def get_share_settings(_: AuthDep, db_: DbDep) -> dict:
    return _settings_json(db_)


@router.put("/shares-settings")
def put_share_settings(body: ShareSettings, _: AuthDep, db_: DbDep) -> dict:
    from mediamaster.settings_store import set_setting

    v = (body.base_url or "").strip().rstrip("/")
    if v:
        try:
            url = urlsplit(v)
            valid = (url.scheme in ("http", "https") and url.hostname and url.username is None
                     and url.port != 0 and not re.search(r"[\s?#\\]", v))
        except ValueError:
            valid = False
        if not valid:
            raise HTTPException(400, "Enter an HTTP or HTTPS address without credentials, query or fragment.")
    changed = set()
    if body.accents is not None:
        colors = accent.palette(db_)
        for key, value in body.accents.items():
            if key not in accent.DEFAULTS or not accent.HEX.fullmatch(value):
                raise HTTPException(422, "Use a six-digit hex color for Movies, TV, Anime or Other.")
            if colors[key] != value.lower():
                colors[key] = value.lower()
                changed.add(key)
        if changed:
            set_setting(db_, accent.KEY, colors)
    if body.base_url is not None:
        set_setting(db_, "share_base_url", v)
    db_.commit()
    config.forget()
    if changed:
        for s in db.all_shares():
            if (s["status"] == "ready" and (not s["expires_at"] or s["expires_at"] > time.time())
                    and accent.category(s) in changed and accent.stale(s)):
                media.enqueue((s["token"], "discord"))
        from mediamaster.events import bus
        bus.publish("shares", {})
    return _settings_json(db_)
