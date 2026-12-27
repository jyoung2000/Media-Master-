"""Ask again for files that wait in Needs you only because of an automatic answer.

A group that went to Needs you was never searched again (`pipeline._all_review`): a source switched
on later, a key added later or a better matcher never reached it.

`reopen()` sends those files back to `classified`, so the next organize pass groups and identifies
them again. With `reclassify` the category is worked out again from the stored parsed name, and that
also covers matched and planned files that have not been sorted yet: a category that changes takes
the file's plan with it (anime read as TV was planned into the TV folder). Sorted files are never
touched; a user's answer (a match rule) is found again by the next pass, so nothing is asked twice.
No file on disk changes here.
"""

from __future__ import annotations

import logging
from pathlib import PurePosixPath
from collections.abc import Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from mediamaster.models import Match, MediaFile, ParsedNameRow, PlanRow, SeriesGroup, WatchRule
from mediamaster.pipeline.classify import DEFAULT_ANIME_THRESHOLD, classify
from mediamaster.settings_store import get_setting, set_setting

log = logging.getLogger(__name__)

# Raise when classification or identification improves, so files already in Needs you are asked
# again once after the update. 2 = files stay in their library, TVDB seasons when TMDB has none, next
# source when episode numbering differs. 1 = anime folder signal, same-name titles told apart by their episode
# lists, exact titles beat longer ones, whole-show numbering under Season 1.
RECHECK_VERSION = 5
VERSION_KEY = "needs_you.recheck_version"

_UNSORTED = ("classified", "matched", "planned", "needs_review")


def reopen(db: Session, *, category: str | None = None, reclassify: bool = False,
           title_index: Callable[[str], bool] | None = None,
           threshold: int = DEFAULT_ANIME_THRESHOLD) -> dict:
    """Send automatically decided Needs-you files back to be identified. Returns counts."""
    from mediamaster.activity.runner import runner
    from mediamaster.organize.pipeline import parsed_from_json
    from mediamaster.pipeline.scan import library_category

    rules = {r.id: r for r in db.scalars(select(WatchRule))}
    lib_of = {rid: library_category(db, r) for rid, r in rules.items()}
    states = _UNSORTED if reclassify else ("needs_review",)
    q = (select(MediaFile, ParsedNameRow)
         .join(ParsedNameRow, ParsedNameRow.media_file_id == MediaFile.id)
         .where(MediaFile.role == "video", MediaFile.gone_at.is_(None), MediaFile.state.in_(states)))
    if category is not None:
        q = q.where(MediaFile.category == category)
    claimed = runner.claimed_paths()  # read once, before this transaction writes (no lock inside it)
    reopened = recategorized = 0
    groups: set[int] = set()
    for m, pn in db.execute(q).all():
        changed = False
        if reclassify and m.watch_rule_id in rules:
            rule = rules[m.watch_rule_id]
            c = classify(parsed_from_json(pn.data), hint=rule.category_hint, threshold=threshold,
                         title_index=title_index, library=lib_of.get(m.watch_rule_id))
            if c.category != m.category:
                m.category, m.classify_rule, m.anime_score = c.category, c.rule, c.anime_score
                changed = True
                recategorized += 1
        if m.state != "needs_review" and not changed:
            continue  # matched or planned and still the same category: its answer stands
        if claimed and _held(m.path, claimed):
            continue  # a running job holds it (a sort in progress); the next ask reaches it
        if m.group_id is not None:
            groups.add(m.group_id)
        db.query(PlanRow).filter(PlanRow.media_file_id == m.id, PlanRow.status != "applied").delete()
        db.query(Match).filter(Match.media_file_id == m.id).delete()
        m.state, m.state_reason, m.group_id, m.duplicate_of = "classified", None, None, None
        reopened += 1
    for gid in groups:
        g = db.get(SeriesGroup, gid)
        if g is not None and g.status == "needs_review":
            g.status, g.reason = "pending", None  # searched again, not skipped as "waiting for you"
    db.commit()
    log.info("needs you: %d files asked again (%d changed category)", reopened, recategorized)
    return {"reopened": reopened, "recategorized": recategorized}


def _held(path: str, claimed: frozenset[str]) -> bool:
    """The file or one of its folders is claimed (claims are real paths; library paths are too)."""
    p = PurePosixPath(path)
    return any(str(x) in claimed for x in (p, *p.parents))


def reopen_after_update(db: Session, title_index: Callable[[str], bool] | None = None) -> dict | None:
    """Once per RECHECK_VERSION: everything in Needs you is asked again, categories included."""
    if (get_setting(db, VERSION_KEY) or 0) >= RECHECK_VERSION:
        return None
    out = reopen(db, reclassify=True, title_index=title_index)
    set_setting(db, VERSION_KEY, RECHECK_VERSION)
    db.commit()
    return out
