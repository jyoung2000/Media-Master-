"""Plan: identity → destination from the template → collision check (SPEC §4.5, §4.9).

Tidy in place uses the same planner: a file inside a library root with Organize in place
is both source and destination; a file already at its destination is Sorted with no op.
"""

from __future__ import annotations

import json
import os
from collections import defaultdict
from pathlib import Path, PurePosixPath

from sqlalchemy import select
from sqlalchemy.orm import Session

from mediamaster.config import get_settings
from mediamaster.filemgr.locks import LockSnapshot
from mediamaster.models import (
    Identity,
    Match,
    MediaFile,
    ParsedNameRow,
    PlanRow,
    WatchRule,
    utcnow,
)
from mediamaster.organize import libraries, routing
from mediamaster.organize.language import file_languages
from mediamaster.organize.naming import (
    ANIME_ENTRIES,
    ANIME_SEASONS,
    DEFAULT_PRESET,
    PRESETS,
    TemplateError,
    render_path,
)
from mediamaster.organize.pipeline import open_review, parsed_from_json
from mediamaster.settings_store import get_setting

SECOND_COPY = "Second copy of {what}; both are kept for duplicate review."
WRONG_KIND = ("{title} is {what}, but this file is in your {label} folder. mediaMaster keeps files in "
              "their own library, so it waits here; choose the right match or move it yourself.")
NO_ROOT = "Choose a {label} folder in Settings so mediaMaster knows where this goes."


def naming_config(db: Session) -> dict:
    cfg = get_setting(db, "naming") or {}
    preset = PRESETS.get(cfg.get("preset") or DEFAULT_PRESET, PRESETS[DEFAULT_PRESET])
    layout = get_setting(db, "anime_layout") or "seasons"
    return {
        "movie": cfg.get("movie") or preset.movie,
        "tv": cfg.get("tv") or preset.tv,
        # SPEC §6.2 anime presets: Series → Season by default, one folder per entry if chosen.
        "anime": cfg.get("anime") or (ANIME_ENTRIES if layout == "entries" else ANIME_SEASONS),
        "anime_layout": layout,
        "colon": cfg.get("colon", " - "),
        "routing": routing.load(db),
    }


_PROBE_TOKENS = ("{audio_langs", "{sub_langs", "{audio_channels")


def _needs_probe(cfg: dict, parsed) -> bool:
    """Probe at plan time only when a template token or a routing rule needs the tracks
    (SPEC §3.1: a file is probed once, keyed on its stat; most plans need no probe)."""
    rules = cfg.get("routing") or []
    if routing.needs_audio(rules):
        return True
    if routing.needs_resolution(rules) and not getattr(parsed, "resolution", None):
        return True
    return any(t in cfg.get(k) or "" for k in ("movie", "tv", "anime") for t in _PROBE_TOKENS)


def ensure_media(db: Session, m: MediaFile) -> dict:
    """The file's ffprobe summary, probing once per (device, inode, size, mtime)."""
    from mediamaster import media as media_mod

    try:
        st = os.stat(m.path)
    except OSError:
        return json.loads(m.media_info) if m.media_info else {}
    key = media_mod.probe_key(st)
    if m.media_info and m.probe_key == key:
        cached = json.loads(m.media_info)
        # Summaries cached before the Phase 6 review fix lack the first-track language:
        # probe once more instead of guessing from later tracks.
        if "audio_primary" in cached or "error" in cached:
            return cached
    if not libraries.is_allowed(Path(m.path), libraries.allowed_roots(db)):
        return json.loads(m.media_info) if m.media_info else {}
    info = media_mod.probe_sync(m.path)
    if "ffprobe is not installed" not in str(info.get("error")):
        m.media_info, m.probe_key = json.dumps(info), key
    return info


def effective_part(title: str, part: int | None) -> int | None:
    """No "pt2" for a title that itself ends in "Part 2" / "Part II" (The Godfather Part II)."""
    from mediamaster.organize.normalize import normalize_title

    if part is not None and normalize_title(title).endswith(f"part {part}"):
        return None
    return part


def token_values(ident: Identity, match: Match | None, parsed, media: dict, ext: str) -> dict:
    ids = json.loads(ident.external_ids or "{}")
    id_source, id_value = None, None
    if ident.source == "local" and not ident.ext_id.startswith(("tmdb/", "tvdb/")):
        # An anime entry (one folder per entry): its own ID, AniDB first.
        site, _, value = ident.ext_id.partition("/")
        if site != "entry":
            id_source, id_value = site, value
    for src in ("tmdb", "tvdb", "imdb"):
        if id_value is None and ids.get(src):
            id_source, id_value = src, ids[src]
            break
    if id_value is None and ident.source in ("tmdb", "tvdb"):
        id_source, id_value = ident.source, ident.ext_id.rpartition("/")[2]
    eps = json.loads(match.episodes) if match else []
    langs = media.get("audio_langs") or []
    subs = media.get("sub_langs") or []
    return dict(
        title=_without_year(ident.title, ident.year),
        original_title=_without_year(ident.original_title or ident.title, ident.year), year=ident.year,
        id=id_value, id_source=id_source,
        season=match.season if match else None,
        episode=eps if len(eps) > 1 else (eps[0] if eps else None),
        absolute=getattr(parsed, "absolute_episode", None),
        episode_title=match.episode_title if match else None,
        resolution=getattr(parsed, "resolution", None) or media.get("resolution"),
        source=getattr(parsed, "source", None), video_codec=getattr(parsed, "video_codec", None),
        audio_codec=getattr(parsed, "audio_codec", None), audio_channels=media.get("channels"),
        hdr=getattr(parsed, "hdr", None), edition=getattr(parsed, "edition", None),
        release_group=getattr(parsed, "release_group", None),
        audio_langs=",".join(langs) or None, sub_langs=",".join(subs) or None,
        part=effective_part(ident.title, getattr(parsed, "part", None)), ext=ext,
    )


def _without_year(title: str, year: int | None) -> str:
    """"Hunter x Hunter (2011)" with year 2011 → "Hunter x Hunter": the templates add the year
    themselves, so a title that already ends in it would show it twice (audit M2)."""
    if year and title.endswith(f" ({year})"):
        return title[: -len(f" ({year})")].rstrip() or title
    return title


def what_label(match: Match | None, ident: Identity) -> str:
    if match and match.season is not None:
        eps = json.loads(match.episodes)
        if eps:
            return f"season {match.season} episode {eps[0]}"
    return ident.title


def sidecar_targets(video: MediaFile, dst: Path, paths: list[str]) -> list[list[str]]:
    """Subtitles, .nfo and artwork follow the video; language / forced / sdh suffixes are
    kept (SPEC §4.7). Extras and other files stay where they are."""
    out = []
    stem = PurePosixPath(video.path).stem
    dst_stem = dst.name[: -len(dst.suffix)] if dst.suffix else dst.name
    for path in paths:
        name = PurePosixPath(path).name
        if name.startswith(stem) and len(name) > len(stem) and name[len(stem)] in ".-":
            suffix = name[len(stem):]
        else:
            suffix = "." + name  # e.g. Subs/English.srt → <stem>.English.srt
        out.append([path, str(dst.parent / (dst_stem + suffix))])
    return out


class Target:
    __slots__ = ("match", "ident", "dst", "action", "error", "error_state", "parsed")

    def __init__(self) -> None:
        self.match = self.ident = self.dst = self.parsed = None
        self.action = "move"
        self.error: str | None = None
        self.error_state = "matched"


class _PlanInputs:
    """One batch of whole identities. Reuse the same sidecars for language and naming."""

    def __init__(self, db: Session, identity_ids: list[int], files: list[MediaFile]):
        self.roots = libraries.roots(db)
        self.locks = LockSnapshot(db)
        self.sidecars: dict[int, list[str]] = defaultdict(list)
        self.plans: dict[int, PlanRow] = {}
        self.near: dict[tuple[int, str], str] = {}
        for i in range(0, len(files), 500):
            ids = [m.id for m in files[i:i + 500]]
            for parent, path in db.execute(
                select(MediaFile.parent_id, MediaFile.path)
                .where(MediaFile.parent_id.in_(ids), MediaFile.role == "sidecar", MediaFile.gone_at.is_(None))
                .order_by(MediaFile.id)
            ):
                self.sidecars[parent].append(path)
            self.plans.update({p.media_file_id: p for p in db.scalars(
                select(PlanRow).where(PlanRow.media_file_id.in_(ids)))})
        for iid, path in db.execute(
            select(Match.identity_id, MediaFile.path).join(MediaFile, Match.media_file_id == MediaFile.id)
            .where(Match.identity_id.in_(identity_ids), MediaFile.state == "applied", MediaFile.gone_at.is_(None))
            .order_by(MediaFile.id)
        ):
            for root in self.roots:
                if (iid, root.category) not in self.near and Path(path).is_relative_to(root.path):
                    self.near[iid, root.category] = path


def rename_targets(db: Session, ids: list[int]):
    """Compute scraper-backed filenames in selection order with bounded metadata queries."""
    cfg = naming_config(db)
    for start in range(0, len(ids), 500):
        chunk = ids[start:start + 500]
        rows = db.execute(
            select(MediaFile, Match, Identity, ParsedNameRow, WatchRule)
            .outerjoin(Match, Match.media_file_id == MediaFile.id)
            .outerjoin(Identity, Identity.id == Match.identity_id)
            .outerjoin(ParsedNameRow, ParsedNameRow.media_file_id == MediaFile.id)
            .outerjoin(WatchRule, WatchRule.id == MediaFile.watch_rule_id)
            .where(MediaFile.id.in_(chunk))
        ).all()
        indexed = {m.id: (m, mt, pn) for m, mt, _, pn, _ in rows}
        batch = _PlanInputs(db, list({mt.identity_id for _, mt, _ in indexed.values() if mt}),
                            [m for m, _, _ in indexed.values()])
        for mid in chunk:
            if mid not in indexed:
                continue
            m, mt, pn = indexed[mid]
            if batch.locks.check(m.path):
                target = Target()
                target.error = "Locked: unlock it first."
            elif mt is None:
                target = Target()
                target.error = "Not matched."
            else:
                target = compute_target(db, m, cfg, batch=batch, parsed_row=pn)
            yield m, target, batch.locks


def compute_target(db: Session, m: MediaFile, cfg: dict, *, batch: _PlanInputs | None = None,
                   parsed_row: ParsedNameRow | None = None) -> Target:
    t = Target()
    t.match = mt = db.get(Match, m.id)
    if mt is None:
        t.error, t.error_state = "Not matched.", "needs_review"
        return t
    t.ident = ident = db.get(Identity, mt.identity_id)
    pn = parsed_row if batch is not None else db.get(ParsedNameRow, m.id)
    t.parsed = parsed = parsed_from_json(pn.data) if pn else None
    media = (ensure_media(db, m) if _needs_probe(cfg, parsed)
             else json.loads(m.media_info) if m.media_info else {})
    langs = file_languages(db, m, media, sidecars=batch.sidecars[m.id] if batch else None)
    if langs["audio"] or langs["subs"]:
        media = {**media, "audio_langs": langs["audio"], "sub_langs": langs["subs"]}
    rule = db.get(WatchRule, m.watch_rule_id) if m.watch_rule_id else None
    category = ident.category if ident.category in ("movie", "tv", "anime") else m.category
    available = batch.roots if batch else libraries.roots(db)
    source = libraries._home(available, m.path)
    if (source is not None and source.category in ("tv", "movie", "anime")
            and get_settings().preserve_libraries):
        if source.category != "anime" and (source.category == "movie") != (ident.kind == "movie"):
            t.error, t.error_state = WRONG_KIND.format(
                label=libraries.LABELS[source.category],
                what="a movie" if ident.kind == "movie" else "a series", title=ident.title), "needs_review"
            return t
        category = source.category
    home = source if source is not None and source.category == "other" else None
    if home and (not home.organize_in_place or category not in ("movie", "tv", "anime")):
        t.error, t.error_state = "Other needs an enabled source and a confirmed category.", "needs_review"
        return t
    root = None
    if home is None and rule is not None and rule.target_library_id is not None:
        root = libraries.root_for(db, category, target_id=rule.target_library_id, available=available)
        if root is not None and root.id != rule.target_library_id:
            root = None  # the watch rule's own target wins; otherwise routing decides
    if root is None and cfg.get("routing"):
        root, _r = routing.pick_root(db, cfg["routing"], category,
                                     routing.facts_for(ident, parsed, media, langs))
    if home and root is not None and root.category != category:
        root = None
    if root is None:
        # A title that already has a folder in one of the category's folders goes there (plan §7, P3-I7):
        # the folder of its applied file, looked up by identity, so that a series is not split.
        if batch is not None:
            near = batch.near.get((ident.id, category))
        else:
            paths = db.scalars(select(MediaFile.path).join(Match, Match.media_file_id == MediaFile.id).where(
                Match.identity_id == ident.id, MediaFile.id != m.id, MediaFile.state == "applied",
                MediaFile.gone_at.is_(None)).order_by(MediaFile.id))
            near = next((p for p in paths if any(r.category == category and Path(p).is_relative_to(r.path)
                                                for r in available)), None)
        root = libraries.root_for(db, category, near=near, available=available)
    if root is None:
        t.error = NO_ROOT.format(label=libraries.LABELS[category])
        return t
    ext = PurePosixPath(m.path).suffix.lstrip(".").lower()
    template, shape = cfg.get(category, cfg["tv"]), category
    if category == "anime":
        if ident.kind == "movie":
            template, shape = cfg["movie"], "movie"  # anime films: Title (Year)/Title (Year)
        elif ident.source == "local" and not ident.ext_id.startswith(("tmdb/", "tvdb/")):
            shape = "anime_entries"  # one folder per entry (SPEC §5.4)
            if template == ANIME_SEASONS:
                template = ANIME_ENTRIES  # "keep it as its own series folder" (§4.9)
        else:
            shape = "tv"
            if template == ANIME_ENTRIES:
                template = ANIME_SEASONS  # a series identity always nests seasons (§4.9)
    try:
        parts = render_path(template, token_values(ident, mt, parsed, media, ext),
                            shape, cfg["colon"])
    except TemplateError as exc:
        t.error, t.error_state = f"The naming template does not work: {exc}", "failed"
        return t
    t.dst = Path(root.path, *parts)
    in_place = rule is not None and rule.library_id is not None
    t.action = "move" if home or in_place else (rule.action_mode if rule else "move")
    return t


def item_key(t: Target) -> tuple:
    if t.match is not None and t.match.season is not None:
        return ("ep", t.match.season, tuple(json.loads(t.match.episodes)))
    p = t.parsed
    part = effective_part(t.ident.title, getattr(p, "part", None)) if t.ident else None
    return ("movie", part, (getattr(p, "edition", None) or "").lower())


LOCKED_PLAN = "Locked: unlock it first."


def plan_file(db: Session, m: MediaFile, t: Target, dup_of: int | None,
              claimed: dict[str, int], batch: _PlanInputs) -> PlanRow | None:
    plan = batch.plans.get(m.id)
    if t.error:
        m.state, m.state_reason = t.error_state, t.error
        if t.error_state == "needs_review" and m.group_id is not None:
            open_review(db, m.group_id, t.error)
        if plan is not None and plan.status != "applied":
            db.delete(plan)
        return None
    if plan is None:
        plan = PlanRow(media_file_id=m.id, action="none", status="planned", src=m.path,
                       dst=str(t.dst), sidecars="[]", created_at=utcnow())
        db.add(plan)
    held = plan.status == "held"
    dst = t.dst
    plan.src, plan.dst, plan.reason = m.path, str(dst), None
    plan.sidecars = json.dumps(sidecar_targets(m, dst, batch.sidecars[m.id]) if str(dst) != m.path else [])
    key = str(dst).casefold()
    m.updated_at = utcnow()
    if str(dst) != m.path and (batch.locks.check(m.path) or batch.locks.check(str(dst))):
        # A locked file is not planned to move (P3-I8): it waits as held, and the apply refuses it too.
        plan.action, plan.status, plan.reason = t.action, "held", LOCKED_PLAN
        m.state, m.state_reason = "planned", LOCKED_PLAN
        return plan
    if dup_of is None and str(dst) == m.path:
        plan.action, plan.status = "none", "applied"
        claimed[key] = m.id
        m.state, m.state_reason, m.duplicate_of = "applied", None, None
        return plan
    holder = claimed.get(key)
    if dup_of is None and holder is not None and holder != m.id:
        dup_of = holder
    if dup_of is None and os.path.lexists(dst) and not _same(dst, m):
        dup_of = _row_at(db, str(dst)) or -1
    if dup_of is not None:
        plan.action, plan.status = "none", "duplicate"
        plan.reason = SECOND_COPY.format(what=what_label(t.match, t.ident))
        m.duplicate_of = dup_of if dup_of > 0 else None
        m.state, m.state_reason = "skipped", plan.reason
        return plan
    claimed[key] = m.id
    plan.action = t.action
    plan.status = "held" if held else "planned"
    m.state, m.state_reason, m.duplicate_of = "planned", None, None
    return plan


def _same(dst: Path, m: MediaFile) -> bool:
    try:
        st = os.stat(dst)
    except OSError:
        return False
    return st.st_dev == m.dev and st.st_ino == m.inode


def _row_at(db: Session, path: str) -> int | None:
    return db.scalar(select(MediaFile.id).where(MediaFile.path == path))


_OPEN = ("matched", "planned")


def plan_pending(db: Session) -> int:
    """Plan every matched (or re-plan every planned) file, one identity at a time.

    Of several files on one movie or episode, the copy already at its destination is
    kept (else the first by path); the others are second copies for duplicate review.
    """
    cfg = naming_config(db)
    claimed = {dst.casefold(): mid for dst, mid in db.execute(
        select(PlanRow.dst, PlanRow.media_file_id).where(PlanRow.status == "applied"))}
    base = (select(MediaFile, Match, Identity, ParsedNameRow, WatchRule)
            .join(Match, Match.media_file_id == MediaFile.id)
            .join(Identity, Identity.id == Match.identity_id)
            .outerjoin(ParsedNameRow, ParsedNameRow.media_file_id == MediaFile.id)
            .outerjoin(WatchRule, WatchRule.id == MediaFile.watch_rule_id)
            .where(MediaFile.state.in_(_OPEN), MediaFile.role == "video", MediaFile.gone_at.is_(None)))
    ident_ids = list(db.scalars(base.with_only_columns(Match.identity_id).distinct().order_by(Match.identity_id)))
    n = 0
    for i in range(0, len(ident_ids), 50):
        ids = ident_ids[i:i + 50]
        # Keep rows referenced through target calculation: db.get can reuse the
        # joined Match, Identity and WatchRule from the session's identity map.
        rows = db.execute(base.where(Match.identity_id.in_(ids)).order_by(Match.identity_id, MediaFile.path)).all()
        batch = _PlanInputs(db, ids, [row[0] for row in rows])
        rows = [row for row in rows if not (
            (source := libraries._home(batch.roots, row[0].path)) is not None
            and source.category == "other" and not source.organize_in_place)]
        by_identity = defaultdict(list)
        targets = {}
        # A template may need ffprobe. Do not hold SQLite's write lock while
        # waiting for it or when checking destinations on disk.
        with db.no_autoflush:
            for m, mt, _, pn, _ in rows:
                by_identity[mt.identity_id].append(m)
                targets[m.id] = compute_target(db, m, cfg, batch=batch, parsed_row=pn)
            for files in by_identity.values():
                _plan_identity(db, files, targets, claimed, batch)
        n += len(rows)
        db.commit()
    return n


def _plan_identity(db: Session, files: list[MediaFile], targets: dict[int, Target],
                   claimed: dict[str, int], batch: _PlanInputs) -> None:
    def in_place(m: MediaFile) -> bool:
        return targets[m.id].dst is not None and str(targets[m.id].dst) == m.path

    buckets: dict[tuple, list[MediaFile]] = {}
    for m in files:
        if not targets[m.id].error:
            buckets.setdefault(item_key(targets[m.id]), []).append(m)
    dup: dict[int, int] = {}
    for ms in buckets.values():
        ms.sort(key=lambda m: (not in_place(m), m.path))
        for other in ms[1:]:
            dup[other.id] = ms[0].id
    for m in sorted(files, key=lambda m: (not in_place(m), m.path)):
        plan_file(db, m, targets[m.id], dup.get(m.id), claimed, batch)
