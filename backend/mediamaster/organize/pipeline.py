"""Identify step with the database: group files, reuse decisions, persist results.

SPEC §4.4: files are grouped per series; a group is resolved once and every file in it is
placed against the cached episode list. A decided group's memo key (category, title, year)
is reused for later groups and files, so a new episode of a known show costs no call.
Remembered review answers (match_rule) are applied before any search (SPEC §4.8).
"""

from __future__ import annotations

import asyncio
import re
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import PurePosixPath

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from mediamaster import post
from mediamaster.models import (
    EpisodeRow,
    Identity,
    Match,
    MatchRule,
    MediaFile,
    ParsedNameRow,
    PlanRow,
    ReviewItem,
    SeriesGroup,
    utcnow,
)
from mediamaster.organize.identify import (
    Decision,
    FileClaim,
    GroupInput,
    Identifier,
    Placement,
    memo_key,
    place_files,
    place_movie,
)
from mediamaster.organize.normalize import key_title
from mediamaster.pipeline.parse import ParsedName
from mediamaster.sources.base import Details, EpisodeRef, Kind, SourceError

log = logging.getLogger(__name__)

_SEASON_DIR = ("season ", "specials", "series ", "s0", "s1", "s2")


@dataclass
class IdentifyStats:
    groups: int = 0
    resolved: int = 0
    matched_files: int = 0
    review_files: int = 0
    reused: int = 0
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return dict(groups=self.groups, resolved=self.resolved, matched_files=self.matched_files,
                    review_files=self.review_files, reused=self.reused)


def parsed_from_json(data: str) -> ParsedName:
    raw = json.loads(data)
    known = ParsedName.__dataclass_fields__
    return ParsedName(**{k: v for k, v in raw.items() if k in known})


def group_folder(path: str) -> str:
    """The series folder: the file's parent, or its grandparent for a season folder."""
    parent = PurePosixPath(path).parent
    name = parent.name.lower()
    if name.startswith(_SEASON_DIR) and any(ch.isdigit() for ch in name) or name == "specials":
        parent = parent.parent
    return str(parent)


def duration_minutes(m: MediaFile) -> float | None:
    if not m.media_info:
        return None
    try:
        d = json.loads(m.media_info).get("duration")
    except ValueError:
        return None
    return d / 60 if d else None


# --- grouping (sync, runs in a worker thread) -----------------------------------------


def assign_groups(db: Session, batch: int = 500) -> list[int]:
    """Attach every classified video to its series group. Returns groups needing work."""
    touched: set[int] = set()
    last = 0
    while True:
        rows = db.execute(
            select(MediaFile, ParsedNameRow)
            .join(ParsedNameRow, ParsedNameRow.media_file_id == MediaFile.id)
            .where(MediaFile.state == "classified", MediaFile.role == "video",
                   MediaFile.gone_at.is_(None), MediaFile.id > last)
            .order_by(MediaFile.id).limit(batch)
        ).all()
        if not rows:
            break
        # A lookup inside the loop also autoflushes the previous file. Read the
        # batch's mirror paths and group keys first, then flush new groups once.
        last = rows[-1][0].id
        mirrors = dict(db.execute(
            select(MediaFile.id, PlanRow.media_file_id)
            .join(PlanRow, PlanRow.dst == MediaFile.path)
            .where(MediaFile.id.in_([m.id for m, _ in rows]), PlanRow.status == "applied",
                   PlanRow.media_file_id != MediaFile.id)
        ).all())
        pending = []
        for m, pn in rows:
            mirror = mirrors.get(m.id)
            if mirror is not None:
                # The hard link, copy or symlink this app made for a sorted file: counted once.
                m.role, m.parent_id, m.state = "link", mirror, "applied"
                m.state_reason = "A link or copy of a sorted file."
                continue
            p = parsed_from_json(pn.data)
            folder = group_folder(m.path)
            # A movie subtitle distinguishes same-year installments, including in the memo.
            title = p.title
            if m.category == "movie" and title and p.alt_title:
                from .normalize import movie_subtitle
                if subtitle := movie_subtitle(p.alt_title):
                    title = f"{title} {subtitle}"
            key = f"{m.category}|{key_title(title)}|{p.year or ''}|{folder}"
            if (p.title_from_folder and not p.episodes and p.absolute_episode is None
                    and p.air_date is None and p.part is None):
                # Nothing in the name ties it to the other files in the folder (IMG_1234.mp4,
                # video.mkv): one answer must not assign unrelated files together (audit M9).
                key += f"|file{m.id}"
            pending.append((m, key, p, folder, title))
        keys = {key for _, key, _, _, _ in pending}
        cache = {g.key: g for g in db.scalars(select(SeriesGroup).where(SeriesGroup.key.in_(keys)))}
        for m, key, p, folder, title in pending:
            g = cache.get(key)
            if g is None:
                g = SeriesGroup(key=key, memo_key=memo_key(m.category, title, p.year),
                                category=m.category, title=title, year=p.year, folder=folder,
                                status="pending", candidates="[]")
                db.add(g)
                cache[key] = g
        db.flush()
        for m, key, _, _, _ in pending:
            g = cache[key]
            m.group_id = g.id
            touched.add(g.id)
        db.commit()
    return sorted(touched)


def load_group(db: Session, gid: int) -> tuple[SeriesGroup, GroupInput, list[MediaFile]]:
    g = db.get(SeriesGroup, gid)
    assert g is not None
    rows = db.execute(
        select(MediaFile, ParsedNameRow)
        .join(ParsedNameRow, ParsedNameRow.media_file_id == MediaFile.id)
        .where(MediaFile.group_id == gid, MediaFile.gone_at.is_(None),
               MediaFile.state.in_(("classified", "needs_review", "matched", "planned")))
        .order_by(MediaFile.path)
    ).all()
    claims, files = [], []
    ext: dict[str, str] = {}
    country = None
    for m, pn in rows:
        p = parsed_from_json(pn.data)
        claims.append(FileClaim(m.id, p, duration_minutes(m)))
        files.append(m)
        ext.update(p.external_ids)
        country = country or p.country
    alt = next((c.parsed.alt_title for c in claims if c.parsed.alt_title), None)
    if alt and g.category == "movie" and (g.title or "").casefold().endswith(" " + alt.casefold()):
        alt = None
    parts = {c.parsed.part for c in claims}
    part = parts.pop() if len(parts) == 1 else None
    return g, GroupInput(g.category, g.title, g.year, claims, country, ext, alt, part,
                         folder_title=_folder_title(g.folder, g.title)), files


def _folder_title(folder: str | None, title: str | None) -> str | None:
    """The show folder's own title ("/data/TV/Adventure Time" -> "Adventure Time"), when it differs."""
    from pathlib import PurePosixPath

    from mediamaster.pipeline.parse import parse_filename

    if not folder:
        return None
    name = PurePosixPath(folder).name
    if re.match(r"(?i)^(season|series|s)\s*\d+$|^specials?$", name):
        name = PurePosixPath(folder).parent.name
    t = parse_filename(name).title
    return t if t and key_title(t) != key_title(title) else None


def identity_details(db: Session, ident: Identity) -> tuple[Details, list[EpisodeRef]]:
    d = Details(ident.source, ident.ext_id, Kind(ident.kind), ident.title, ident.year,
                ident.original_title, [], runtime_minutes=ident.runtime_minutes,
                external_ids=json.loads(ident.external_ids or "{}"))
    eps = [EpisodeRef(e.season, e.episode, e.absolute, e.title, e.air_date, e.runtime_minutes)
           for e in db.scalars(select(EpisodeRow).where(EpisodeRow.identity_id == ident.id)
                               .order_by(EpisodeRow.season, EpisodeRow.episode))]
    return d, eps


def save_identity(db: Session, category: str, d: Details, eps: list[EpisodeRef]) -> Identity:
    ident = db.scalar(select(Identity).where(Identity.source == d.source, Identity.ext_id == d.ext_id))
    if ident is None:
        ident = Identity(source=d.source, ext_id=d.ext_id)
        db.add(ident)
    ident.category, ident.kind, ident.title = category, str(d.kind), d.title
    ident.original_title, ident.year = d.original_title, d.year
    ident.runtime_minutes = d.runtime_minutes
    ident.external_ids = json.dumps(d.external_ids)
    ident.certification = getattr(d, "certification", None)
    ident.collection = getattr(d, "collection", None)
    ident.updated_at = utcnow()
    db.flush()
    if d.kind == Kind.SERIES and eps:
        db.query(EpisodeRow).filter(EpisodeRow.identity_id == ident.id).delete()
        db.add_all(EpisodeRow(identity_id=ident.id, season=e.season, episode=e.episode,
                              absolute=e.absolute, title=e.title, air_date=e.air_date,
                              runtime_minutes=e.runtime_minutes) for e in eps)
        ident.episodes_loaded = True
    return ident


def open_review(db: Session, group_id: int, reason: str) -> None:
    """Matching and destination planning share one actionable review per group."""
    # Batched planning suppresses autoflush. Several episodes of a show
    # can be held together before its first review reaches the database.
    if not db.autoflush:
        for pending in db.new:
            if isinstance(pending, ReviewItem) and pending.series_group_id == group_id:
                return
    item = db.scalar(select(ReviewItem).where(ReviewItem.series_group_id == group_id))
    if item is None:
        db.add(ReviewItem(series_group_id=group_id, reason=reason, status="open"))
    else:
        item.reason, item.status, item.resolved_at = reason, "open", None


def recover_plan_reviews(db: Session) -> int:
    """Restore missing queue entries from older planners without rematching files.

    A matched file held during planning can have a resolved review from the
    previous matching step. Leave skipped groups and open decisions alone.
    """
    pending = db.execute(
        select(MediaFile.group_id, func.min(MediaFile.state_reason))
        .join(SeriesGroup, SeriesGroup.id == MediaFile.group_id)
        .join(Match, Match.media_file_id == MediaFile.id)
        .outerjoin(ReviewItem, ReviewItem.series_group_id == SeriesGroup.id)
        .where(MediaFile.state == "needs_review", MediaFile.gone_at.is_(None),
               MediaFile.state_reason.is_not(None), SeriesGroup.status == "matched",
               or_(ReviewItem.id.is_(None), ReviewItem.status == "resolved"))
        .group_by(MediaFile.group_id)
    ).all()
    for group_id, reason in pending:
        open_review(db, group_id, reason)
    return len(pending)


def _close_review(db: Session, g: SeriesGroup, status: str = "resolved") -> None:
    item = db.scalar(select(ReviewItem).where(ReviewItem.series_group_id == g.id))
    if item is not None and item.status == "open":
        item.status, item.resolved_at = status, utcnow()


def save_decision(db: Session, gid: int, dec: Decision, decided_by: str = "auto") -> tuple[int, int]:
    """Persist a decision for a group and its files. Returns (matched, review) file counts."""
    g, inp, files = load_group(db, gid)
    g.candidates = json.dumps(dec.candidates[:5])
    g.score, g.method, g.reason, g.decided_by = dec.score, dec.method, dec.reason, decided_by
    g.updated_at = utcnow()
    ident = save_identity(db, g.category, dec.details, dec.episodes) if dec.details else None
    g.identity_id = ident.id if ident else None
    matched = review = 0
    # Load existing matches once. A merge or delete query per episode also
    # flushed all the preceding edits one at a time.
    current = {}
    for i in range(0, len(files), 500):
        ids = [m.id for m in files[i:i + 500]]
        current.update({mt.media_file_id: mt for mt in db.scalars(
            select(Match).where(Match.media_file_id.in_(ids)))})
    if dec.status != "matched" or ident is None:
        g.status = "needs_review"
        open_review(db, g.id, dec.reason or "Needs a decision.")
        events = []
        for m in files:
            if m.state in ("matched", "planned"):
                continue  # already decided earlier; a new file does not undo that
            if m.state != "needs_review":
                events.append({"id": m.id, "path": m.path, "dst": None, "reason": dec.reason})
            m.state, m.state_reason = "needs_review", dec.reason
            m.updated_at = utcnow()
            if m.id in current:
                db.delete(current[m.id])
            review += 1
        db.commit()
        post.record("needs_review", events)  # SPEC §4.7 webhook
        return 0, review
    g.status = "matched"
    _close_review(db, g)
    for m in files:
        if m.state == "applied":
            continue  # sorted files stay as they are; Change match on one undoes it first
        pl = dec.placements.get(m.id) or Placement(m.id, ok=False, reason="Not placed.")
        if not pl.ok:
            m.state, m.state_reason = "needs_review", pl.reason
            if m.id in current:
                db.delete(current[m.id])
            review += 1
            continue
        mt = current.get(m.id) or Match(media_file_id=m.id)
        mt.identity_id, mt.season = ident.id, pl.season
        mt.episodes, mt.episode_title = json.dumps(pl.episodes), pl.episode_title
        mt.score, mt.method, mt.decided_by, mt.note = dec.score, dec.method, decided_by, pl.note
        db.add(mt)
        m.duplicate_of = pl.duplicate_of
        if m.state != "planned" or decided_by == "user":
            m.state, m.state_reason = "matched", None
        m.updated_at = utcnow()
        matched += 1
    if review:
        open_review(db, g.id, f"{review} file(s) of {ident.title} could not be placed.")
    db.commit()
    return matched, review


def reuse_decision(db: Session, gid: int) -> Decision | None:
    """A remembered rule or an earlier decided group with the same memo key: no calls."""
    g, inp, _files = load_group(db, gid)
    rule = db.scalar(select(MatchRule).where(MatchRule.pattern == g.memo_key)
                     .order_by(MatchRule.id.desc()))
    ident: Identity | None = None
    method = "memo"
    if rule is not None:
        if rule.action == "leave":
            return Decision("needs_review", method="rule", reason="leave")
        ident = db.get(Identity, rule.identity_id) if rule.identity_id else None
        method = "rule"
    elif g.status == "matched" and g.identity_id:
        ident = db.get(Identity, g.identity_id)
        method = g.method or "memo"
    else:
        other = db.scalar(select(SeriesGroup).where(
            SeriesGroup.memo_key == g.memo_key, SeriesGroup.id != g.id,
            SeriesGroup.status == "matched", SeriesGroup.identity_id.is_not(None)))
        if other is not None:
            ident = db.get(Identity, other.identity_id)
    if ident is None:
        return None
    details, eps = identity_details(db, ident)
    if details.kind == Kind.SERIES and not ident.episodes_loaded:
        return None
    ident_score = 100 if method == "rule" else (g.score or 100)
    placements = place_files(inp, eps) if details.kind == Kind.SERIES else place_movie(inp)
    dec = Decision("matched", details, eps, ident_score, method, placements=placements)
    failed = [p for p in placements.values() if not p.ok]
    if failed and len(failed) > 0.05 * len(placements):
        if method != "rule":
            # An earlier answer whose episode list does not hold these files: search again, so the
            # other sources are checked for how the seasons are numbered
            # instead of the remembered list sending them to Needs you.
            return None
        dec.status, dec.reason = "needs_review", failed[0].reason
    return dec


def leave_group(db: Session, gid: int, reason: str = "You chose to leave it where it is.") -> int:
    g, _inp, files = load_group(db, gid)
    g.status, g.reason = "skipped", reason
    _close_review(db, g, "skipped")
    for m in files:
        m.state, m.state_reason = "skipped", reason
    db.commit()
    return len(files)


async def identify_pending(session_factory: Callable[[], Session],
                           providers_for: Callable[[str], list], *,
                           auto_score: int = 85, auto_margin: int = 10, ctx=None) -> IdentifyStats:
    """Group classified files and resolve each group once (SPEC §4.4). `ctx` is the identify job's
    context (plan §3.8): a checkpoint between groups, run in a worker thread so the loop is not blocked."""
    stats = IdentifyStats()

    def _assign() -> list[int]:
        with session_factory() as db:
            return assign_groups(db)

    gids = await asyncio.to_thread(_assign)
    stats.groups = len(gids)
    for n, gid in enumerate(gids, start=1):
        if ctx is not None:
            await asyncio.to_thread(ctx.checkpoint)  # Pause waits here; Stop raises here
            ctx.seen(n)
        def _reuse() -> Decision | None:
            with session_factory() as db:
                return reuse_decision(db, gid)

        category0 = await asyncio.to_thread(lambda: _with(session_factory, _group_category, gid))
        if category0 == "anime":
            dec = await asyncio.to_thread(lambda: _with(session_factory, _anime_rule, gid))
            if dec is not None and dec.reason == "leave":
                await asyncio.to_thread(lambda: _with(session_factory, leave_group, gid))
                continue
            dec, decided_by = await _resolve_anime(session_factory, providers_for, gid, dec,
                                                   auto_score, auto_margin, stats)
            if dec is None:
                continue
            stats.resolved += 1
            m, r = await asyncio.to_thread(
                lambda d=dec, by=decided_by: _with(session_factory, save_decision, gid, d, by))
            stats.matched_files += m
            stats.review_files += r
            continue
        dec = await asyncio.to_thread(_reuse)
        if dec is not None and dec.method == "rule" and dec.reason == "leave":
            await asyncio.to_thread(lambda: _with(session_factory, leave_group, gid))
            continue
        decided_by = "auto"
        if dec is not None:
            stats.reused += 1
            if dec.method == "rule":
                decided_by = "user"
        else:
            def _load() -> tuple[str, GroupInput, str]:
                with session_factory() as db:
                    g, inp, _ = load_group(db, gid)
                    return g.category, inp, g.status

            category, inp, status = await asyncio.to_thread(_load)
            if not inp.files or status == "needs_review" and _all_review(session_factory, gid):
                continue
            checkers = getattr(providers_for, "checkers", None)
            ident = Identifier(providers_for(category), checkers=checkers(category) if checkers else None,
                               auto_score=auto_score, auto_margin=auto_margin)
            try:
                dec = await ident.resolve(inp)
            except SourceError as exc:
                stats.errors.append(exc.message)
                dec = Decision("needs_review", reason="No source could be asked: " + exc.message)
            stats.resolved += 1
        m, r = await asyncio.to_thread(
            lambda d=dec, by=decided_by: _with(session_factory, save_decision, gid, d, by))
        stats.matched_files += m
        stats.review_files += r
    return stats


def _group_category(db: Session, gid: int) -> str:
    g = db.get(SeriesGroup, gid)
    return g.category if g else ""


def _anime_rule(db: Session, gid: int) -> Decision | None:
    """A remembered answer for an anime group: leave it, or a chosen entry / layout."""
    g = db.get(SeriesGroup, gid)
    rule = db.scalar(select(MatchRule).where(MatchRule.pattern == g.memo_key)
                     .order_by(MatchRule.id.desc()))
    if rule is None:
        return None
    if rule.action == "leave":
        return Decision("needs_review", method="rule", reason="leave")
    ident = db.get(Identity, rule.identity_id) if rule.identity_id else None
    if ident is None:
        return None
    layout = "entries" if rule.action == "entry_folder" else None
    return Decision("matched", method="rule", reason=f"{ident.source}|{ident.ext_id}|{layout or ''}")


def anime_settings(db: Session) -> dict:
    from mediamaster.settings_store import get_setting

    return {"layout": get_setting(db, "anime_layout") or "seasons",
            "episode_titles": bool(get_setting(db, "anime_episode_titles")),
            "prefer": get_setting(db, "anime_season_source") or "tmdb"}


def anime_resolver(session_factory, providers: list, auto_score: int = 85):
    from mediamaster.anime.resolve import AnimeResolver

    with session_factory() as db:
        cfg = anime_settings(db)
    online = [p for p in providers if p.id != "local"]
    return AnimeResolver(session_factory, layout=cfg["layout"], prefer=cfg["prefer"],
                         online=online, episode_titles=cfg["episode_titles"],
                         auto_score=auto_score), any(p.id == "local" for p in providers), online


async def resolve_anime_group(session_factory, providers: list, inp: GroupInput, *,
                              forced: str | None = None, layout: str | None = None,
                              forced_source: str | None = None, auto_score: int = 85,
                              auto_margin: int = 10) -> Decision:
    """Anime: local dataset first (zero calls), then the next enabled online sources; an
    online ENTRIES answer is converted to the Series → Season layout offline."""
    resolver, use_local, online = await asyncio.to_thread(anime_resolver, session_factory,
                                                          providers, auto_score)
    if forced_source is not None and forced_source != "local":
        prov = next((p for p in online if p.id == forced_source), None)
        if prov is None:
            return Decision("needs_review", reason="That source is switched off or not available.")
        dec = await Identifier([prov]).from_details(inp, prov, forced or "", "user")
        return await resolver.from_online(inp, dec, layout=layout)
    # A user-selected primary anime scraper provides source-native seasons and titles.
    # Keep the established local-first behavior unless that source was explicitly put first.
    if providers and providers[0].id == "anime_scraper" and not forced and forced_source is None:
        primary = await Identifier([providers[0]], auto_score=auto_score, auto_margin=auto_margin).resolve(inp)
        if primary.status == "matched":
            if not resolver.episode_titles:
                for placement in primary.placements.values():
                    placement.episode_title = None
            return primary
        # A failed primary or an empty search cannot contribute a second
        # opinion. Do not spend another timeout on it after the local lookup.
        if primary.details is None:
            online = [p for p in online if p.id != "anime_scraper"]
            if not online and not use_local:
                return primary
    if use_local or forced:
        dec = await resolver.resolve(inp, forced=forced, layout=layout)
        if dec is not None:
            return dec
    if not online:
        return Decision("needs_review", reason="The local anime dataset does not know this "
                        "title, and no online anime source is switched on.")
    dec = await Identifier(online, auto_score=auto_score, auto_margin=auto_margin).resolve(inp)
    return await resolver.from_online(inp, dec, layout=layout)


async def _resolve_anime(session_factory, providers_for, gid: int, rule: Decision | None,
                         auto_score: int, auto_margin: int,
                         stats: IdentifyStats) -> tuple[Decision | None, str]:
    def _load() -> tuple[GroupInput, str]:
        with session_factory() as db:
            g, inp, _ = load_group(db, gid)
            return inp, g.status

    inp, status = await asyncio.to_thread(_load)
    if not inp.files:
        return None, "auto"
    forced = layout = source = None
    decided_by = "auto"
    if rule is not None and rule.reason:
        source, ext, layout = (rule.reason.split("|") + ["", "", ""])[:3]
        forced, layout, decided_by = ext, layout or None, "user"
        stats.reused += 1
    elif status == "needs_review" and _all_review(session_factory, gid):
        return None, "auto"
    try:
        dec = await resolve_anime_group(session_factory, providers_for("anime"), inp,
                                        forced=forced, layout=layout, forced_source=source,
                                        auto_score=auto_score, auto_margin=auto_margin)
    except SourceError as exc:
        stats.errors.append(exc.message)
        dec = Decision("needs_review", reason="No source could be asked: " + exc.message)
    if decided_by == "user" and dec.status == "matched":
        dec.method = "rule"
    return dec, decided_by


def _with(session_factory, fn, *args):
    with session_factory() as db:
        return fn(db, *args)


def _all_review(session_factory, gid: int) -> bool:
    """A group already waiting for the user is not searched again for each new file."""
    with session_factory() as db:
        states = set(db.scalars(select(MediaFile.state).where(MediaFile.group_id == gid,
                                                              MediaFile.gone_at.is_(None))))
        if "classified" in states:
            # New files join the open question.
            for m in db.scalars(select(MediaFile).where(MediaFile.group_id == gid,
                                                        MediaFile.state == "classified")):
                g = db.get(SeriesGroup, gid)
                m.state, m.state_reason = "needs_review", g.reason if g else None
            db.commit()
        return True
