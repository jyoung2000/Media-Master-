"""HTTP API, version 1."""

import threading
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Request, Response, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import delete, func, select, text

from mediamaster import __version__, accounts
from mediamaster.auth import (
    AuthDep,
    DbDep,
    StreamAuthDep,
    clear_cookie,
    create_session,
    login_throttle,
    rotate_api_key,
)
from mediamaster.config import get_settings
from mediamaster.events import bus
from mediamaster.models import User, UserSession
from mediamaster.security import hash_password, verify_password
from mediamaster.settings_store import get_setting

router = APIRouter(prefix="/api/v1")

_setup_lock = threading.Lock()

Username = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64, pattern=r"^\S+$")
]


class Credentials(BaseModel):
    username: Username
    password: str = Field(min_length=1, max_length=256)


class SetupRequest(BaseModel):
    username: Username
    password: str = Field(min_length=8, max_length=256)


class AccountPatch(BaseModel):
    """Changing the sign-in in Settings: the current password, plus whatever is being changed."""

    current_password: str = Field(min_length=1, max_length=256)
    username: Username | None = None
    new_password: Annotated[str, Field(min_length=8, max_length=256)] | None = None


class SetupResponse(BaseModel):
    username: str
    api_key: str


class Me(BaseModel):
    username: str
    via: str


HHMM = r"^([01][0-9]|2[0-3]):[0-5][0-9]$"


class CompressWindow(BaseModel):
    always: bool = True
    start: str = Field(default="01:00", pattern=HHMM)
    end: str = Field(default="06:00", pattern=HHMM)


class PublicSettings(BaseModel):
    # Read-only library policies. Clients must distinguish intentional skips
    # and review holds from failed operations or an automatic transfer.
    existing_library_routing: Literal["by_match", "preserve"] = "preserve"
    intentional_skip_status: Literal["problem", "left_alone"] = "left_alone"
    external_subtitles: Literal["transfer", "review"] = "review"
    bulk_confirm: bool
    dry_run: bool
    hardlink_fallback: str = "fail"
    anime_layout: str = "seasons"
    anime_episode_titles: bool = True
    anime_season_source: str = "tmdb"
    duplicate_trash: bool = True
    duplicate_permanent: bool = False
    quarantine_enabled: bool = True
    duplicate_trash_days: int = 7
    duplicate_scan_staging: bool = False
    duplicate_editions: bool = False
    nfo_write: bool = True
    history_keep: int = 10
    compress_codec: str = "hevc"
    compress_preset: str = "transparent"
    compress_min_saving: int = 10
    compress_window: CompressWindow = CompressWindow()
    compress_verify_hashes: bool = True
    compress_keep_originals_days: int = 7
    compress_images: bool = True
    compress_image_min_saving: int = 3


class SettingsPatch(BaseModel):
    bulk_confirm: bool | None = None
    dry_run: bool | None = None
    hardlink_fallback: Literal["copy", "fail"] | None = None
    anime_layout: Literal["seasons", "entries"] | None = None
    anime_episode_titles: bool | None = None
    anime_season_source: Literal["tmdb", "tvdb"] | None = None
    duplicate_trash: bool | None = None
    duplicate_permanent: bool | None = Field(default=None, strict=True)
    quarantine_enabled: bool | None = Field(default=None, strict=True)
    duplicate_trash_days: int | None = Field(default=None, ge=1, le=365)
    duplicate_scan_staging: bool | None = None
    duplicate_editions: bool | None = None
    nfo_write: bool | None = None
    history_keep: int | None = Field(default=None, ge=1, le=50)
    # Phase 9: Compress
    compress_codec: Literal["hevc", "av1"] | None = None
    compress_preset: Literal["transparent", "balanced", "smaller"] | None = None
    compress_min_saving: int | None = Field(default=None, ge=1, le=90)
    compress_window: CompressWindow | None = None
    compress_verify_hashes: bool | None = None
    compress_keep_originals_days: int | None = Field(default=None, ge=-1, le=365)
    compress_images: bool | None = None
    compress_image_min_saving: int | None = Field(default=None, ge=1, le=90)


SETTING_FIELDS = ("bulk_confirm", "dry_run", "hardlink_fallback", "anime_layout", "anime_episode_titles",
                  "anime_season_source", "quarantine_enabled", "duplicate_trash", "duplicate_permanent", "duplicate_trash_days",
                  "duplicate_scan_staging", "duplicate_editions", "nfo_write",
                  "history_keep", "compress_codec", "compress_preset", "compress_min_saving",
                  "compress_window", "compress_verify_hashes", "compress_keep_originals_days",
                  "compress_images", "compress_image_min_saving")


def _public(db) -> PublicSettings:
    vals = {f: get_setting(db, f) for f in SETTING_FIELDS}
    vals["dry_run"] = bool(vals["dry_run"])
    config = get_settings()
    vals["existing_library_routing"] = "preserve" if config.preserve_libraries else "by_match"
    vals["external_subtitles"] = "review" if config.review_external_subtitles else "transfer"
    return PublicSettings(**vals)


class Summary(BaseModel):
    total: int
    locked: int = 0
    compress: int = 0
    pictures: int = 0
    sorted: int
    waiting: int
    ready: int
    needs_you: int
    problems: int
    skipped: int
    duplicates: int = 0
    suspicious: int = 0
    left: int = 0
    folders: list[dict] = []


def _user_count(db) -> int:
    return db.scalar(select(func.count()).select_from(User)) or 0


@router.get("/health")
def health(db: DbDep) -> dict:
    db.execute(text("SELECT 1"))
    return {"status": "ok", "version": __version__}


@router.get("/setup")
def setup_status(db: DbDep) -> dict:
    """A new install already has the default admin / admin account, so nothing needs setting up;
    `default_credentials` says that sign-in has not been changed yet."""
    return {"needs_setup": _user_count(db) == 0,
            "default_credentials": accounts.using_default(db)}


@router.post("/setup", status_code=status.HTTP_201_CREATED)
def setup(body: SetupRequest, response: Response, db: DbDep) -> SetupResponse:
    """First-run only: take over the default admin / admin account and make a new API key.

    Allowed only while the sign-in is still the default, so the wizard can never take an account
    over once its owner has chosen a username and password.
    """
    with _setup_lock:
        if _user_count(db) > 0 and not accounts.using_default(db):
            raise HTTPException(status.HTTP_409_CONFLICT, "Setup is already complete")
        user = accounts.the_account(db)
        if user is None:
            user = User(username=body.username, password_hash=hash_password(body.password))
            db.add(user)
            db.flush()
        else:
            user.username = body.username
            user.password_hash = hash_password(body.password)
        accounts.mark_changed(db)
        # Whoever was signed in with the default sign-in is signed out.
        db.execute(delete(UserSession).where(UserSession.user_id == user.id))
        api_key = rotate_api_key(db)  # commits
    create_session(db, user, response)
    return SetupResponse(username=user.username, api_key=api_key)


@router.post("/auth/login", status_code=status.HTTP_204_NO_CONTENT)
def login(body: Credentials, request: Request, response: Response, db: DbDep) -> None:
    client = request.client.host if request.client else "unknown"
    wait = login_throttle.retry_after(client)
    if wait:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "Too many failed sign-ins. Try again later.",
            headers={"Retry-After": str(wait)},
        )
    user = db.scalars(select(User).where(User.username == body.username)).first()
    if not verify_password(user.password_hash if user else None, body.password):
        login_throttle.fail(client)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Wrong username or password")
    login_throttle.reset(client)
    create_session(db, user, response)


@router.post("/auth/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(principal: AuthDep, response: Response, db: DbDep) -> None:
    if principal.token_hash:
        session = db.get(UserSession, principal.token_hash)
        if session is not None:
            db.delete(session)
            db.commit()
    clear_cookie(response)


@router.get("/auth/me")
def me(principal: AuthDep) -> Me:
    return Me(username=principal.username, via=principal.via)


@router.post("/auth/api-key")
def new_api_key(_: AuthDep, db: DbDep) -> dict:
    """Replace the API key. The old key stops working at once."""
    return {"api_key": rotate_api_key(db)}


@router.patch("/auth/account")
def change_account(body: AccountPatch, principal: AuthDep, request: Request, db: DbDep) -> dict:
    """Change the username, the password, or both (Settings > Sign-in).

    The current password is always needed, so a borrowed session cannot lock its owner out, and
    wrong guesses are throttled like a sign-in. The other devices are signed out; the device that
    made the change stays signed in.
    """
    client = request.client.host if request.client else "unknown"
    wait = login_throttle.retry_after(client)
    if wait:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "Too many wrong passwords. Try again later.",
            headers={"Retry-After": str(wait)},
        )
    user = db.get(User, principal.user_id)
    if not verify_password(user.password_hash if user else None, body.current_password):
        login_throttle.fail(client)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "That is not your current password")
    login_throttle.reset(client)
    if body.username is None and body.new_password is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST,
                            "Type a new username or a new password.")
    if body.username is not None:
        user.username = body.username
    if body.new_password is not None:
        user.password_hash = hash_password(body.new_password)
    accounts.mark_changed(db)
    db.execute(
        delete(UserSession).where(
            UserSession.user_id == user.id,
            UserSession.token_hash != (principal.token_hash or ""),
        )
    )
    db.commit()
    return {"username": user.username, "default_credentials": False}


@router.get("/settings")
def read_settings(_: AuthDep, db: DbDep) -> PublicSettings:
    return _public(db)


@router.patch("/settings")
def update_settings(body: SettingsPatch, _: AuthDep, db: DbDep) -> PublicSettings:
    if body.compress_codec == "av1":
        from mediamaster.compress import probe

        if not probe.capabilities(db)["av1"]["available"]:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "AV1 is not available with this ffmpeg")
    from mediamaster.history import save_settings

    preview_was = bool(get_setting(db, "dry_run"))
    changes = {}
    for field in SETTING_FIELDS:
        if field in ("duplicate_trash", "duplicate_permanent"):
            continue  # Older clients must never be able to opt out via a stale setting.
        value = getattr(body, field)
        if value is not None:
            changes[field] = value.model_dump() if isinstance(value, BaseModel) else value
    save_settings(db, changes)
    if body.dry_run is True and not preview_was:  # Phase 9: earlier say-sos for the queue end
        from mediamaster.compress.service import get_service

        try:
            get_service().preview_switched_on()
        except RuntimeError:  # the compress service is not running (some tests)
            pass
    result = _public(db)
    bus.publish("settings", result.model_dump())
    return result


@router.get("/summary")
def summary(_: AuthDep, db: DbDep) -> Summary:
    from mediamaster.organize.views import summary_counts

    return Summary(**summary_counts(db))


@router.get("/events")
async def events(_: StreamAuthDep) -> StreamingResponse:
    return StreamingResponse(
        bus.stream(get_settings().sse_heartbeat_seconds),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.api_route("/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
def api_not_found(path: str) -> None:
    raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found")
