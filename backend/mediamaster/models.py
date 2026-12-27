"""ORM models. Phase 0: setting, user, session. Phase 1: watch_rule, media_file, parsed_name."""

import uuid
from datetime import UTC, datetime

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow() -> datetime:
    return datetime.now(UTC)


def iso_utc(d: datetime | None) -> str | None:
    """Every timestamp the API sends: UTC with a `Z` (milliseconds, the form every browser's
    Date parses). SQLite hands DateTime columns back without a zone; they are UTC (`utcnow`).
    A naive time sent as it was is read by a browser as local time (second review, B1)."""
    if d is None:
        return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=UTC)
    return d.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class Base(DeclarativeBase):
    pass


class Setting(Base):
    __tablename__ = "setting"

    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[str] = mapped_column(Text, nullable=False)  # JSON-encoded
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class User(Base):
    __tablename__ = "user"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class UserSession(Base):
    __tablename__ = "session"

    # sha256 of the cookie token; the raw token is never stored.
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


# --- Phase 1: watch rules, discovered files, parsed names (SPEC §4.1 – §4.3, §9) ---



class WatchRule(Base):
    __tablename__ = "watch_rule"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    path: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    category_hint: Mapped[str] = mapped_column(String(10), default="auto", nullable=False)
    recursive: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    # No foreign key (added before library_root existed); checked in the API.
    target_library_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Set on the internal rule that scans a library root for tidy in place (Phase 3).
    library_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    action_mode: Mapped[str] = mapped_column(String(10), default="hardlink", nullable=False)
    include_extensions: Mapped[str] = mapped_column(Text, nullable=False)  # JSON list
    ignore_patterns: Mapped[str] = mapped_column(Text, nullable=False)  # JSON list
    min_size_bytes: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    stability_seconds: Mapped[int] = mapped_column(Integer, default=60, nullable=False)
    rescan_minutes: Mapped[int] = mapped_column(Integer, default=60, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_scan_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # fix pass F (0015): when the last completed scan started; set with last_scan_at, never by a failed scan
    last_scan_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


def new_uid() -> str:
    """A file's identity (Phase 10 part 3, plan §5.1): 32 hex characters, random."""
    return uuid.uuid4().hex


class MediaFile(Base):
    __tablename__ = "media_file"
    __table_args__ = (
        Index("ix_media_file_state_role", "state", "role"),
        Index("ix_media_file_dev_inode", "dev", "inode"),
        Index("ix_media_file_parent_id", "parent_id"),
        Index("ix_media_file_size", "size"),  # fix pass F (0015): same-content candidates by size
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # Phase 10 part 3 (0013): the file's identity; a sidecar's parent_uid is its video's uid.
    uid: Mapped[str] = mapped_column(String(32), unique=True, default=new_uid, nullable=False)
    parent_uid: Mapped[str | None] = mapped_column(String(32), index=True, nullable=True)
    watch_rule_id: Mapped[int | None] = mapped_column(
        ForeignKey("watch_rule.id", ondelete="SET NULL"), index=True, nullable=True
    )
    path: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    # Release unit (SPEC §4.1): the folder holding one release, or the video's path.
    unit_path: Mapped[str] = mapped_column(Text, index=True, nullable=False)
    unit_kind: Mapped[str] = mapped_column(String(10), nullable=False)  # file|folder|disc|leftover
    role: Mapped[str] = mapped_column(String(10), nullable=False)  # video|sidecar|extra|other|disc
    parent_id: Mapped[int | None] = mapped_column(
        ForeignKey("media_file.id", ondelete="SET NULL"), nullable=True
    )
    dev: Mapped[int] = mapped_column(Integer, nullable=False)
    inode: Mapped[int] = mapped_column(Integer, nullable=False)
    size: Mapped[int] = mapped_column(Integer, nullable=False)
    mtime: Mapped[float] = mapped_column(Float, nullable=False)
    fingerprint: Mapped[str | None] = mapped_column(String(64), nullable=True)
    full_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    fingerprint_key: Mapped[str | None] = mapped_column(String(80), nullable=True)  # dev:ino:size:mtime
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    state_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    category: Mapped[str | None] = mapped_column(String(10), nullable=True)
    classify_rule: Mapped[str | None] = mapped_column(String(16), nullable=True)
    anime_score: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Phase 3
    group_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)
    media_info: Mapped[str | None] = mapped_column(Text, nullable=True)  # ffprobe summary JSON
    probe_key: Mapped[str | None] = mapped_column(String(80), nullable=True)
    duplicate_of: Mapped[int | None] = mapped_column(Integer, nullable=True)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    gone_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ParsedNameRow(Base):
    __tablename__ = "parsed_name"

    media_file_id: Mapped[int] = mapped_column(
        ForeignKey("media_file.id", ondelete="CASCADE"), primary_key=True
    )
    parser_version: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str | None] = mapped_column(Text, nullable=True, index=True)
    year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    season: Mapped[int | None] = mapped_column(Integer, nullable=True)
    data: Mapped[str] = mapped_column(Text, nullable=False)  # ParsedName as JSON


# --- Phase 2: source scheduler state, response cache, credentials (SPEC §5.2, §5.6, §5.7) ---


class ProviderCache(Base):
    __tablename__ = "provider_cache"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)  # sha256 of method+url+params
    source_id: Mapped[str] = mapped_column(String(16), index=True, nullable=False)
    url: Mapped[str] = mapped_column(Text, nullable=False)  # redacted
    status: Mapped[int] = mapped_column(Integer, nullable=False)  # 200 or 404
    body: Mapped[str | None] = mapped_column(Text, nullable=True)
    etag: Mapped[str | None] = mapped_column(String(200), nullable=True)
    last_modified: Mapped[str | None] = mapped_column(String(64), nullable=True)
    fetched_at: Mapped[float] = mapped_column(Float, nullable=False, index=True)
    expires_at: Mapped[float] = mapped_column(Float, nullable=False)
    size: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class SourceState(Base):
    """Limiter state per source, persisted so a restart cannot burst (§5.7 rule 5)."""

    __tablename__ = "source_state"

    source_id: Mapped[str] = mapped_column(String(16), primary_key=True)
    rate_factor: Mapped[float] = mapped_column(Float, nullable=False, default=1.0)
    paused_until: Mapped[float | None] = mapped_column(Float, nullable=True)
    pause_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_429_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    last_raise_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    consecutive_failures: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    circuit_open_until: Mapped[float | None] = mapped_column(Float, nullable=True)
    cap_day: Mapped[str | None] = mapped_column(String(10), nullable=True)  # UTC date
    cap_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    titles_dump_at: Mapped[float | None] = mapped_column(Float, nullable=True)  # AniDB, rule 6
    last_request_at: Mapped[float | None] = mapped_column(Float, nullable=True)


class SourceCredential(Base):
    __tablename__ = "source_credential"

    source_id: Mapped[str] = mapped_column(String(16), primary_key=True)
    data: Mapped[str] = mapped_column(Text, nullable=False)  # Fernet token of a JSON object
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


# --- Phase 3: libraries, identity, review, plans, journal (SPEC §4.4 – §4.9, §6, §9) ---


class LibraryRoot(Base):
    """A folder the user picked: Movies, TV or Anime (SPEC §4.9)."""

    __tablename__ = "library_root"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    category: Mapped[str] = mapped_column(String(10), index=True, nullable=False)
    path: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    organize_in_place: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    deletions_allowed: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # Phase 10 part 3 (0013): `folders` (a folder the user chose) or `routing` (a destination the
    # routing rules created); new_titles marks the folder that new titles of its category go to.
    origin: Mapped[str] = mapped_column(String(10), default="folders", nullable=False)
    new_titles: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)


class Lock(Base):
    """A lock on a file or a folder (Phase 10 part 3, plan §8.1). `path` is unique; a folder lock
    covers everything below it. A file lock keeps its uid and moves with the file."""

    __tablename__ = "lock"
    __table_args__ = (Index("ix_lock_dev_inode", "dev", "inode"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    path: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    kind: Mapped[str] = mapped_column(String(6), nullable=False)  # file | folder
    dev: Mapped[int | None] = mapped_column(Integer, nullable=True)
    inode: Mapped[int | None] = mapped_column(Integer, nullable=True)
    uid: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # fix pass F (0015): shown by the UI when the lock was placed because the file may be one of several copies
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    # fix pass G (0015): the uid of the locked row this lock says it may be a copy of (rule L2); None otherwise
    may_be_of: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class LockDismissed(Base):
    """fix pass G (0015, rule L2): a "may be the locked file" lock that the user removed. The pair is never locked
    again by a scan: (the locked row's uid, the copy's uid)."""

    __tablename__ = "lock_dismissed"
    __table_args__ = (UniqueConstraint("locked_uid", "copy_uid", name="ux_lock_dismissed_pair"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    locked_uid: Mapped[str] = mapped_column(String(32), nullable=False)
    copy_uid: Mapped[str] = mapped_column(String(32), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Identity(Base):
    __tablename__ = "identity"
    __table_args__ = (Index("ux_identity_source_ext", "source", "ext_id", unique=True),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    category: Mapped[str] = mapped_column(String(10), nullable=False)
    kind: Mapped[str] = mapped_column(String(10), nullable=False)  # movie | series
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    ext_id: Mapped[str] = mapped_column(String(64), nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    original_title: Mapped[str | None] = mapped_column(Text, nullable=True)
    year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    runtime_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    external_ids: Mapped[str] = mapped_column(Text, default="{}", nullable=False)  # JSON
    # Phase 6 routing (SPEC §6.3): US certification and the movie's collection, when known.
    certification: Mapped[str | None] = mapped_column(String(16), nullable=True)
    collection: Mapped[str | None] = mapped_column(Text, nullable=True)
    episodes_loaded: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class EpisodeRow(Base):
    __tablename__ = "episode_ref"
    __table_args__ = (Index("ix_episode_ref_identity", "identity_id", "season", "episode"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    identity_id: Mapped[int] = mapped_column(ForeignKey("identity.id", ondelete="CASCADE"), nullable=False)
    season: Mapped[int | None] = mapped_column(Integer, nullable=True)
    episode: Mapped[int | None] = mapped_column(Integer, nullable=True)
    absolute: Mapped[int | None] = mapped_column(Integer, nullable=True)
    title: Mapped[str | None] = mapped_column(Text, nullable=True)
    air_date: Mapped[str | None] = mapped_column(String(10), nullable=True)
    runtime_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)


class SeriesGroup(Base):
    """Files judged together (SPEC §4.4): one decision per group, memoized."""

    __tablename__ = "series_group"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    key: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    memo_key: Mapped[str] = mapped_column(Text, index=True, nullable=False)  # category|title|year
    category: Mapped[str] = mapped_column(String(10), nullable=False)
    title: Mapped[str | None] = mapped_column(Text, nullable=True)
    year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    folder: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="pending", nullable=False)
    identity_id: Mapped[int | None] = mapped_column(ForeignKey("identity.id", ondelete="SET NULL"), nullable=True)
    score: Mapped[int | None] = mapped_column(Integer, nullable=True)
    method: Mapped[str | None] = mapped_column(String(16), nullable=True)
    decided_by: Mapped[str | None] = mapped_column(String(8), nullable=True)  # auto | user
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    candidates: Mapped[str] = mapped_column(Text, default="[]", nullable=False)  # JSON, top 5
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Match(Base):
    __tablename__ = "match"

    media_file_id: Mapped[int] = mapped_column(ForeignKey("media_file.id", ondelete="CASCADE"), primary_key=True)
    identity_id: Mapped[int] = mapped_column(ForeignKey("identity.id", ondelete="CASCADE"), index=True)
    season: Mapped[int | None] = mapped_column(Integer, nullable=True)
    episodes: Mapped[str] = mapped_column(Text, default="[]", nullable=False)  # JSON list
    episode_title: Mapped[str | None] = mapped_column(Text, nullable=True)
    score: Mapped[int] = mapped_column(Integer, nullable=False)
    method: Mapped[str] = mapped_column(String(16), nullable=False)
    decided_by: Mapped[str] = mapped_column(String(8), nullable=False)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)


class ReviewItem(Base):
    __tablename__ = "review_item"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    series_group_id: Mapped[int] = mapped_column(ForeignKey("series_group.id", ondelete="CASCADE"), unique=True)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(10), default="open", nullable=False)  # open|resolved|skipped
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class MatchRule(Base):
    """A remembered review answer (SPEC §4.8 "Learning from corrections")."""

    __tablename__ = "match_rule"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    pattern: Mapped[str] = mapped_column(Text, nullable=False)  # memo key: category|title|year
    category: Mapped[str] = mapped_column(String(10), nullable=False)
    identity_id: Mapped[int | None] = mapped_column(ForeignKey("identity.id", ondelete="CASCADE"), nullable=True)
    action: Mapped[str] = mapped_column(String(10), default="match", nullable=False)  # match | leave
    pinned: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PlanRow(Base):
    __tablename__ = "plan"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    media_file_id: Mapped[int] = mapped_column(ForeignKey("media_file.id", ondelete="CASCADE"), unique=True)
    action: Mapped[str] = mapped_column(String(10), nullable=False)  # none|move|copy|hardlink|symlink
    src: Mapped[str] = mapped_column(Text, nullable=False)
    dst: Mapped[str] = mapped_column(Text, index=True, nullable=False)
    sidecars: Mapped[str] = mapped_column(Text, default="[]", nullable=False)  # JSON [[src, dst], ...]
    status: Mapped[str] = mapped_column(String(10), default="planned", nullable=False)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class JournalOp(Base):
    __tablename__ = "journal_op"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    batch: Mapped[str] = mapped_column(String(32), index=True, nullable=False)
    media_file_id: Mapped[int | None] = mapped_column(ForeignKey("media_file.id", ondelete="SET NULL"), index=True)
    # move|copy|hardlink|symlink|mkdir|rmdir|nfo; Phase 8 adds quarantine|delete|restore and,
    # in undo / revert batches, uncopy|unhardlink|unsymlink|unnfo (the app removed its own copy).
    op: Mapped[str] = mapped_column(String(10), nullable=False)
    src: Mapped[str] = mapped_column(Text, nullable=False)
    dst: Mapped[str] = mapped_column(Text, nullable=False)
    size: Mapped[int | None] = mapped_column(Integer, nullable=True)
    mtime: Mapped[float | None] = mapped_column(Float, nullable=True)
    status: Mapped[str] = mapped_column(String(10), default="pending", nullable=False)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    undone_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Phase 8: the file's fingerprint (quarantine / delete / restore), checked before a restore.
    hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Phase 8: in an undo / revert batch, the journal row this row reverses.
    undoes: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    # Phase 9: the compress job a row belongs to (groups one file's rows for History).
    unit: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    # Phase 10 part 3 (0013): the file's identity at journal time (plan §5.2). `uid` is 40 long
    # because `orig-` plus 32 hex is 37 characters; a `movedir` row carries `dir:<dev>-<inode>`.
    uid: Mapped[str | None] = mapped_column(String(40), nullable=True)
    dev: Mapped[int | None] = mapped_column(Integer, nullable=True)
    inode: Mapped[int | None] = mapped_column(Integer, nullable=True)
    fingerprint: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Phase 10 part 4 (0014): the batch of the restore that superseded this row (plan §5.5).
    superseded_by: Mapped[str | None] = mapped_column(String(32), nullable=True)
    __table_args__ = (Index("ix_journal_op_uid_id", "uid", "id"), Index("ix_journal_op_op_id", "op", "id"))


class ChangeSet(Base):
    """One row per batch the app runs (Phase 8, History). Created before the batch's first
    journal row, finished after its last."""

    __tablename__ = "change_set"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    batch: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    # sort | sort_auto | duplicates | undo | revert | restore | cleanup
    kind: Mapped[str] = mapped_column(String(12), nullable=False)
    trigger: Mapped[str] = mapped_column(String(12), nullable=False)  # user | watcher | maintenance
    title: Mapped[str] = mapped_column(Text, nullable=False)
    counts: Mapped[str] = mapped_column(Text, default="{}", nullable=False)  # JSON
    status: Mapped[str] = mapped_column(String(10), default="running", nullable=False)  # done|partial|failed
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    reverted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reverted_by: Mapped[int | None] = mapped_column(ForeignKey("change_set.id", ondelete="SET NULL"),
                                                    nullable=True)
    backfilled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)


class Job(Base):
    """One unit of work in the activity model (Phase 10, plan §3.1). Whoever started it."""

    __tablename__ = "job"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(24), nullable=False)
    status: Mapped[str] = mapped_column(String(12), default="queued", nullable=False)
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    title: Mapped[str | None] = mapped_column(Text, nullable=True)
    who: Mapped[str | None] = mapped_column(String(12), nullable=True)
    phase: Mapped[str | None] = mapped_column(String(24), nullable=True)
    params: Mapped[str | None] = mapped_column(Text, nullable=True)
    result: Mapped[str | None] = mapped_column(Text, nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    current_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    total_items: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    done_items: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    total_bytes: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    done_bytes: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    pos_bytes: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    total_known: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    seen_items: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    rate_bps: Mapped[float | None] = mapped_column(Float, nullable=True)
    eta_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    change_batch: Mapped[str | None] = mapped_column(String(32), nullable=True)
    queue_pos: Mapped[int | None] = mapped_column(Integer, nullable=True)
    can_pause: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    can_stop: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    seq: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class JobItem(Base):
    """One unit of a plan a job runs (plan §3.1)."""

    __tablename__ = "job_item"
    __table_args__ = (UniqueConstraint("job_id", "seq", name="uq_job_item_seq"),
                      Index("ix_job_item_job_state", "job_id", "state"))

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("job.id", ondelete="CASCADE"), nullable=False)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    media_file_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    path: Mapped[str] = mapped_column(Text, nullable=False)
    size: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    state: Mapped[str] = mapped_column(String(12), default="pending", nullable=False)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    outcome: Mapped[str | None] = mapped_column(String(24), nullable=True)
    step_token: Mapped[str | None] = mapped_column(String(64), nullable=True)
    bytes_done: Mapped[int] = mapped_column(Integer, default=0, nullable=False)


class SizeTotal(Base):
    """Running totals of the folders, libraries, quarantine and everything (plan §4). Written
    only by mediamaster/sizes.py."""

    __tablename__ = "size_total"

    scope: Mapped[str] = mapped_column(String(12), primary_key=True)
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    files: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    bytes: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    other_files: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    other_bytes: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


# --- Phase 5: duplicates (SPEC §8) ------------------------------------------------------


class DuplicateGroup(Base):
    """Files that are the same movie / episode or the same bytes (SPEC §8.1).

    status: open → approved → executed, or dismissed (kept as an exception), or stale."""

    __tablename__ = "duplicate_group"
    __table_args__ = (Index("ix_duplicate_group_status", "status", "reclaimable"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    key: Mapped[str] = mapped_column(Text, index=True, nullable=False)
    kind: Mapped[str] = mapped_column(String(10), nullable=False)  # exact | identity
    category: Mapped[str | None] = mapped_column(String(10), nullable=True)
    label: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(10), default="open", nullable=False)
    keeper_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # media_file.id
    keeper_by: Mapped[str] = mapped_column(String(8), default="rank", nullable=False)  # rank | user
    reclaimable: Mapped[int] = mapped_column(Integer, default=0, nullable=False)  # bytes
    resolution_differs: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    executed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class DuplicateMember(Base):
    """One file of a group with the values the scan recorded (checked again by §8.5)."""

    __tablename__ = "duplicate_member"
    __table_args__ = (Index("ux_duplicate_member", "group_id", "media_file_id", unique=True),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    group_id: Mapped[int] = mapped_column(ForeignKey("duplicate_group.id", ondelete="CASCADE"),
                                          index=True, nullable=False)
    media_file_id: Mapped[int] = mapped_column(Integer, index=True, nullable=False)
    path: Mapped[str] = mapped_column(Text, nullable=False)
    size: Mapped[int] = mapped_column(Integer, nullable=False)
    mtime: Mapped[float] = mapped_column(Float, nullable=False)
    dev: Mapped[int] = mapped_column(Integer, nullable=False)
    inode: Mapped[int] = mapped_column(Integer, nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    full_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    link_target: Mapped[str | None] = mapped_column(Text, nullable=True)  # set for a symlink
    rank: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    specs: Mapped[str] = mapped_column(Text, default="{}", nullable=False)  # JSON
    reasons: Mapped[str] = mapped_column(Text, default="[]", nullable=False)  # JSON
    action: Mapped[str] = mapped_column(String(10), default="delete", nullable=False)  # keep | delete
    result: Mapped[str | None] = mapped_column(String(16), nullable=True)


class DuplicateException(Base):
    """A dismissed group, kept so the same set of files is never offered again (§8.4)."""

    __tablename__ = "duplicate_exception"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    key: Mapped[str] = mapped_column(Text, index=True, nullable=False)
    signature: Mapped[str] = mapped_column(String(64), nullable=False)  # sha256 of member paths
    label: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class DeletionAudit(Base):
    __tablename__ = "deletion_audit"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    path: Mapped[str] = mapped_column(Text, nullable=False)
    size: Mapped[int] = mapped_column(Integer, nullable=False)
    hash: Mapped[str] = mapped_column(String(64), nullable=False)
    group_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)
    keeper_path: Mapped[str] = mapped_column(Text, nullable=False)
    mode: Mapped[str] = mapped_column(String(10), nullable=False)  # deleted | trashed
    kind: Mapped[str] = mapped_column(String(10), default="video", nullable=False)  # video | sidecar | link
    freed: Mapped[int] = mapped_column(Integer, default=0, nullable=False)  # bytes actually freed


# --- Phase 7: spoken-language detection (SPEC §7) ----------------------------------------


class SpeechDetection(Base):
    """A language heard in one untagged audio track. Stored beside the real tags, never in
    place of them; the media file is never modified. Keyed on the file's probe key, so a
    changed file is detected again."""

    __tablename__ = "speech_detection"
    __table_args__ = (Index("ux_speech_detection", "media_file_id", "track", unique=True),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    media_file_id: Mapped[int] = mapped_column(ForeignKey("media_file.id", ondelete="CASCADE"),
                                               nullable=False)
    track: Mapped[int] = mapped_column(Integer, nullable=False)  # audio track, 0-based
    probe_key: Mapped[str] = mapped_column(String(80), nullable=False)
    status: Mapped[str] = mapped_column(String(10), nullable=False)  # detected|unsure|failed
    language: Mapped[str | None] = mapped_column(String(8), nullable=True)  # ISO 639-3
    confidence: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    detail: Mapped[str] = mapped_column(Text, default="{}", nullable=False)  # JSON
    engine: Mapped[str] = mapped_column(String(32), nullable=False)
    detected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


# --- Phase 9: Compress (plan docs/plans/phase9-plan.md §4) ----------------------------------


class CompressJob(Base):
    """One file's compress (video) or optimize (image) job. `id` is also `journal_op.unit`.

    status: queued | running | verifying | swapping | done | failed | skipped | not_worth_it |
    cancelled | restored. `part_path` is committed before the .part file is created (journal
    before write) and cleared once it is gone."""

    __tablename__ = "compress_jobs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(8), nullable=False)  # video | image
    candidate_id: Mapped[int] = mapped_column(Integer, index=True, nullable=False)
    path: Mapped[str] = mapped_column(Text, index=True, nullable=False)
    out_path: Mapped[str] = mapped_column(Text, nullable=False)
    part_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(14), index=True, nullable=False, default="queued")
    encoder: Mapped[str | None] = mapped_column(String(16), nullable=True)
    preset: Mapped[str | None] = mapped_column(String(12), nullable=True)
    codec: Mapped[str | None] = mapped_column(String(8), nullable=True)  # hevc | av1 (asked for)
    src_codec: Mapped[str | None] = mapped_column(String(16), nullable=True)
    src_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    out_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    src_mtime: Mapped[float | None] = mapped_column(Float, nullable=True)
    fps: Mapped[float | None] = mapped_column(Float, nullable=True)
    progress: Mapped[float | None] = mapped_column(Float, nullable=True)
    eta_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    purged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    batch: Mapped[str | None] = mapped_column(String(32), index=True, nullable=True)
    change_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    op_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # the quarantine row
    # The measured picture check (compress.quality): JSON {ssim, ssim_min, psnr, psnr_min,
    # vmaf, vmaf_min, frames, passed, needed}; null until the comparison ran (migration 0011).
    quality: Mapped[str | None] = mapped_column(Text, nullable=True)


class CompressCandidate(Base):
    """One file the Compress scan saw, with its facts and verdict (plan §4.1, §6.5).

    verdict: ready | skipped | unsupported | done. `state` is what the API shows (ready,
    queued, running, done, skipped, unsupported, not_worth_it, failed, restored), kept in the
    row so the list can be filtered, sorted and paginated in SQL."""

    __tablename__ = "compress_candidates"
    __table_args__ = (Index("ix_compress_candidates_kind_state", "kind", "state", "gone"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(8), index=True, nullable=False)
    path: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    root_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    size: Mapped[int] = mapped_column(Integer, nullable=False)
    mtime: Mapped[float] = mapped_column(Float, nullable=False)
    container: Mapped[str | None] = mapped_column(String(32), nullable=True)
    codec: Mapped[str | None] = mapped_column(String(32), nullable=True)
    pix_fmt: Mapped[str | None] = mapped_column(String(32), nullable=True)
    width: Mapped[int | None] = mapped_column(Integer, nullable=True)
    height: Mapped[int | None] = mapped_column(Integer, nullable=True)
    duration: Mapped[float | None] = mapped_column(Float, nullable=True)
    bitrate: Mapped[int | None] = mapped_column(Integer, nullable=True)
    video_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    facts: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON: what the verdict used
    verdict: Mapped[str] = mapped_column(String(12), index=True, nullable=False)
    state: Mapped[str] = mapped_column(String(14), nullable=False)
    reason_code: Mapped[str | None] = mapped_column(String(20), nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    out_ext: Mapped[str | None] = mapped_column(String(8), nullable=True)
    last_status: Mapped[str | None] = mapped_column(String(14), nullable=True)
    last_size: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_mtime: Mapped[float | None] = mapped_column(Float, nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    test: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON (plan §5.4)
    scanned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    gone: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)


class Share(Base):
    """A share link (jShare built in). The link points at the file's identity (`file_uid`, the
    media_file uid), never at a path, so it keeps working after the file is compressed (the swap
    keeps the uid), sorted, moved or renamed by mediaMaster. `src_path` is only the last place
    the file was seen; `src_size` / `src_mtime` are the file as it was prepared, so a link whose
    file changed (compressed) is prepared again. `expires_at` None = permanent."""

    __tablename__ = "share"
    __table_args__ = (Index("ix_share_file_uid", "file_uid"),)

    token: Mapped[str] = mapped_column(String(24), primary_key=True)
    file_uid: Mapped[str | None] = mapped_column(String(32), nullable=True)
    fingerprint: Mapped[str | None] = mapped_column(String(64), nullable=True)
    kind: Mapped[str] = mapped_column(String(8), nullable=False)  # video | audio | image
    src_path: Mapped[str] = mapped_column(Text, nullable=False)
    src_size: Mapped[int | None] = mapped_column(Integer, nullable=True)
    src_mtime: Mapped[float | None] = mapped_column(Float, nullable=True)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[float] = mapped_column(Float, nullable=False)
    expires_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    status: Mapped[str] = mapped_column(String(12), nullable=False)  # queued | processing | ready | error | gone
    progress: Mapped[float] = mapped_column(Float, default=0, nullable=False)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    mode: Mapped[str | None] = mapped_column(String(12), nullable=True)  # direct | remux | transcode | audio | image
    width: Mapped[int | None] = mapped_column(Integer, nullable=True)
    height: Mapped[int | None] = mapped_column(Integer, nullable=True)
    duration: Mapped[float | None] = mapped_column(Float, nullable=True)
    size: Mapped[int | None] = mapped_column(Integer, nullable=True)
    thumb_w: Mapped[int | None] = mapped_column(Integer, nullable=True)
    thumb_h: Mapped[int | None] = mapped_column(Integer, nullable=True)
    preview: Mapped[str | None] = mapped_column(String(8), nullable=True)
    options: Mapped[str] = mapped_column(Text, default="{}", nullable=False)  # JSON
    meta: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON
    views: Mapped[int] = mapped_column(Integer, default=0, nullable=False)


class SuspiciousFile(Base):
    """One file the security scan flagged (SPEC §8.1 neighbour: programs and disguises in a media
    library). Heuristics only, no signature database: the row holds the rule that matched, the
    plain words for it, and the dates the UI shows (when mediaMaster first saw the file, and the
    file's own dates). `status` is open until the user removes the file.
    """

    __tablename__ = "suspicious_files"
    __table_args__ = (Index("ix_suspicious_files_status_severity", "status", "severity"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    path: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    size: Mapped[int] = mapped_column(Integer, nullable=False)
    mtime: Mapped[float] = mapped_column(Float, nullable=False)
    ctime: Mapped[float] = mapped_column(Float, nullable=False)
    rule: Mapped[str] = mapped_column(String(24), nullable=False)
    severity: Mapped[str] = mapped_column(String(8), nullable=False)  # high | medium | low
    why: Mapped[str] = mapped_column(Text, nullable=False)
    first_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    found_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    status: Mapped[str] = mapped_column(String(12), default="open", nullable=False)
