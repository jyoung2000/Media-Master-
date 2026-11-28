"""ORM models. Phase 0: setting, user, session. Phase 1: watch_rule, media_file, parsed_name."""

from datetime import UTC, datetime

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow() -> datetime:
    return datetime.now(UTC)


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
    # library_root arrives in Phase 3; no foreign key until then.
    target_library_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    action_mode: Mapped[str] = mapped_column(String(10), default="hardlink", nullable=False)
    include_extensions: Mapped[str] = mapped_column(Text, nullable=False)  # JSON list
    ignore_patterns: Mapped[str] = mapped_column(Text, nullable=False)  # JSON list
    min_size_bytes: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    stability_seconds: Mapped[int] = mapped_column(Integer, default=60, nullable=False)
    rescan_minutes: Mapped[int] = mapped_column(Integer, default=60, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_scan_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class MediaFile(Base):
    __tablename__ = "media_file"
    __table_args__ = (
        Index("ix_media_file_state_role", "state", "role"),
        Index("ix_media_file_dev_inode", "dev", "inode"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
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
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    state_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    category: Mapped[str | None] = mapped_column(String(10), nullable=True)
    classify_rule: Mapped[str | None] = mapped_column(String(16), nullable=True)
    anime_score: Mapped[int | None] = mapped_column(Integer, nullable=True)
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
