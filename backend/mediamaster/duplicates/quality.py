"""User-requested, page-scoped quality cleanup. Never persist approvals."""
import json
import math
import re
from collections import Counter
from pathlib import Path

from sqlalchemy import select

from mediamaster import history, media
from mediamaster.db import new_session
from mediamaster.duplicates import executor
from mediamaster.duplicates.rank import _lang
from mediamaster.filemgr.locks import is_locked
from mediamaster.models import DuplicateGroup, DuplicateMember, LibraryRoot, Match, MediaFile, ParsedNameRow
from mediamaster.organize.identify import AUTO_SCORE
from mediamaster.pipeline.media_types import media_kind

_CUT = re.compile(r"\b(edition|cut|extended|unrated|uncut|theatrical|remastered|imax|criterion|alternate)\b", re.I)


class Skip(Exception):
    def __init__(self, reason, category="protected"):
        super().__init__(reason)
        self.category = category


def _comparison(db, member, roots):
    path = Path(member.path)
    st = path.stat()
    specs = json.loads(member.specs)
    home = executor._root_of(path, roots)
    if not home or home.category == "other" or any(
            r.category == "other" and path.is_relative_to(Path(r.path).resolve()) for r in roots):
        raise Skip("Outside a library or in Other")
    if (member.link_target or specs.get("linked") or st.st_nlink != 1 or path.resolve() != path):
        raise Skip("Linked or shared file")
    if is_locked(member.path, db) is not None:
        raise Skip("Locked file or folder")
    row = db.get(MediaFile, member.media_file_id)
    if (not row or row.gone_at or row.path != member.path or not st.st_ino
            or (member.dev, member.inode) != (st.st_dev, st.st_ino)):
        raise Skip("File changed since scan")
    if row.role != "video" or media_kind(path.name) != "video" or specs.get("kind") != "video":
        raise Skip("Not a primary video")
    parsed = db.get(ParsedNameRow, member.media_file_id)
    match = db.get(Match, member.media_file_id)
    if not parsed or not match or match.score < AUTO_SCORE:
        raise Skip("Missing or low-confidence match")
    data = json.loads(parsed.data)
    if (any(data.get(k) for k in ("edition", "part", "is_extra"))
            or _CUT.search(str(path.relative_to(home.path)).replace("_", " "))):
        raise Skip("Possible edition, part or extra")
    if not data.get("title"):
        from mediamaster.pipeline.parse import parse_filename

        parsed_name = parse_filename(path.name)
        data["title"] = parsed_name.title
        data["alt_title"] = data.get("alt_title") or parsed_name.alt_title
    if row.category == "movie":
        from mediamaster.organize.normalize import movie_subtitle
        data["alt_title"] = movie_subtitle(data.get("alt_title"))
    title = re.sub(r"[\W_]+", "", " ".join(data.get(k) or "" for k in ("title", "alt_title")).casefold())
    if not title:
        raise Skip("Missing title for comparison")
    identity = (match.identity_id, match.season, json.loads(match.episodes or "[]"), title)
    release = (data.get("hdr"), data.get("source"), specs.get("hdr"), specs.get("source"), specs.get("proper"))
    return identity, release, data.get("year")


def _signed(path):
    return bool(re.search(r"\b(ASL|BSL|sign[ .-]?language|signed version)\b", path.replace("_", " "), re.I))


def _lossless(f):
    codec = f["audio_codecs"][0].lower()
    return (codec in {"flac", "alac", "truehd", "mlp", "dts-hd ma"} or codec.startswith("pcm_")
            or (codec == "dts" and f.get("audio_profile") == "DTS-HD MA"))


def recommend(files):
    """A header-based preference, never authority to remove a file."""
    pool = [f for f in files if not _signed(f["path"])]
    note = " ASL/sign-language edition kept separate." if len(pool) != len(files) else ""
    if len(pool) < 2:
        return None, "No comparable standard copies." + note
    from .owner_policy import preferred
    pool, policy_note = preferred(pool)
    if not pool:
        return None, policy_note + note
    if len(pool) == 1:
        return pool[0], policy_note + note
    tests = [
        (lambda f: f["width"] * f["height"], 1.25, "more pixels"),
        (_lossless, 1, "lossless primary audio"),
        (lambda f: f["channels"], 1, "more primary audio channels"),
    ]
    if all(f.get("fps") and f.get("field_order") in (None, "unknown", "progressive") for f in pool):
        tests.append((lambda f: f["fps"], 1.4, "higher average fps (potentially smoother motion)"))
    if len({f["audio_codecs"][0] for f in pool}) == 1 and all(f.get("audio_bitrate") for f in pool):
        tests.append((lambda f: f["audio_bitrate"], 1.25, "higher primary audio bitrate"))
    same_codec = len({f["video_codec"] for f in pool}) == 1
    if all(f.get("video_bitrate") for f in pool):
        tests.append((lambda f: f["video_bitrate"], 1.25 if same_codec else 2, "higher video bitrate"))
    elif not same_codec and all(f.get("bitrate") for f in pool):
        tests.append((lambda f: f["bitrate"], 3, "much higher total bitrate (includes audio)"))
    reasons = []
    for metric, factor, reason in tests:
        top = max(map(metric, pool))
        contenders = [f for f in pool if metric(f) == top or metric(f) * factor > top]
        if len(contenders) < len(pool):
            reasons.append(reason)
            pool = contenders
            if len(pool) == 1:
                break
    if len(pool) > 1 and reasons:
        most = max(f.get("sub_count", 0) for f in pool)
        if any(f.get("sub_count", 0) < most for f in pool):
            pool = [f for f in pool if f.get("sub_count", 0) == most]
            reasons.append("more subtitle tracks among similar encodes")
    if len(pool) != 1:
        return None, "No clear quality winner." + note
    why = ", ".join(reasons).capitalize() + "." + note
    if not same_codec:
        why += " Different codecs: bitrate is only a clue."
    return pool[0], why


def _tracks(info):
    return (info["audio_codecs"], [_lang(x) for x in info.get("audio_langs", [])],
            sorted(_lang(x) for x in info.get("sub_langs", [])), info.get("audio_untagged", 0),
            info.get("audio_untagged_tracks", []), info.get("sub_untagged", 0))


def _advantage(high, low, include_same_resolution):
    if high["video_codec"] != low["video_codec"]:
        raise Skip("Different video codecs", "review")
    if _tracks(high) != _tracks(low) or high["channels"] < low["channels"]:
        raise Skip("Audio or subtitle tracks differ", "review")
    w, h = high["width"], high["height"]
    x, y = low["width"], low["height"]
    if (w, h) == (x, y):
        if high["channels"] == low["channels"]:
            raise Skip("Same quality; size or bitrate alone is not enough", "tie")
        # Size and average bitrate are one signal, not two. Require an independent,
        # unambiguous surround advantage on the same single tagged audio track.
        if (high["channels"] >= 6 and low["channels"] == 2 and len(high["audio_codecs"]) == 1
                and len(high.get("audio_langs", [])) == 1 and high["audio_langs"][0] not in (None, "", "und")
                and not high.get("audio_untagged") and not high.get("sub_untagged")
                and high["bitrate"] >= 1.5 * low["bitrate"] > 0):
            if include_same_resolution:
                return "Same dimensions, surround vs stereo and ≥50% higher average bitrate"
            raise Skip("Surround vs stereo with ≥50% more bitrate; same-resolution option is off", "review")
        raise Skip("Same resolution without a clear combined advantage", "review")
    # A scope crop can miss the old 25% height cutoff. Require a class jump,
    # substantial pixel gain and no regression on either axis.
    if (w >= 1.2 * x and h >= 1.2 * y and w * h >= 1.5625 * x * y
            and media.resolution_label(w, h) != media.resolution_label(x, y)):
        return "Higher resolution"
    raise Skip("Resolution difference is not decisive", "review")


def _candidate(db, gid, roots, job_id, include_same_resolution):
    g = db.get(DuplicateGroup, gid)
    if not g or g.status != "open" or g.keeper_by != "rank":
        raise Skip("Not open or keeper chosen manually", "manual")
    if g.kind == "exact":
        raise Skip("Exact duplicate group", "exact")
    if g.kind != "identity":
        raise Skip("Not matched by identity")
    members = list(db.scalars(select(DuplicateMember).where(DuplicateMember.group_id == gid)))
    keeper = next((m for m in members if m.media_file_id == g.keeper_id), None)
    rest = [m for m in members if m is not keeper]
    if not keeper or not rest or keeper.action != "keep" or any(m.action != "delete" for m in rest):
        raise Skip("Manual or incomplete selection", "manual")
    hashes = [m.full_hash for m in members if m.full_hash]
    if len(set(hashes)) != len(hashes):
        raise Skip("Group contains byte-identical copies", "exact")
    keys = [_comparison(db, m, roots) for m in members]
    if any(k[0] != keys[0][0] for k in keys) or len({k[2] for k in keys if k[2]}) > 1:
        raise Skip("Identity, title, year or episode mismatch")
    if len({(m.dev, m.inode) for m in members}) != len(members):
        raise Skip("Shared file identity")
    info = {m.path: media.probe_sync(m.path) for m in members}
    high = info[keeper.path]
    for m in members:
        i = info[m.path]
        if (not i or i.get("error") or not i.get("video_codec") or not i.get("audio_codecs")
                or not all(i["audio_codecs"]) or not all(i.get(k) and math.isfinite(i[k]) and i[k] > 0
                                                        for k in ("width", "height", "duration", "channels"))):
            raise Skip("Incomplete video or audio probe")
        info[m.path] = dict(i, bitrate=m.size * 8 / i["duration"])
    from . import owner_policy as rules
    hold = next((why for m in rest if (why := rules.block(high, info[m.path]))), None)
    if any(rules.has_external(m.path) for m in members):
        raise Skip("Keep versions with external subtitles")
    plan = None if hold else executor.plan_group(db, gid, info.get, job_id, quality=True)
    if plan and (plan.refused or len(plan.victims) != len(rest)):
        raise Skip(plan.refused or "Could not safely remove every copy")
    for step in plan.steps if plan else []:
        if (Path(step.src).resolve() != Path(step.src) or Path(step.src).stat().st_nlink != 1
                or (step.dst and (Path(step.dst).resolve() != Path(step.dst) or is_locked(step.dst, db) is not None))):
            raise Skip("Linked sidecar or protected destination")

    def facts(m):
        i = info[m.path]
        return {"path": m.path, "id": m.media_file_id, "audio_count": len(i["audio_codecs"]),
                "sub_count": len(i.get("sub_langs", [])) + i.get("sub_untagged", 0),
                "signed": _signed(m.path),
                **{k: i.get(k) for k in ("height", "width", "video_codec", "channels", "bitrate", "fps",
                                         "audio_codecs", "video_bitrate", "audio_bitrate", "audio_profile",
                                         "audio_primary", "transfer", "field_order", "duration", "audio_langs", "track_roles")}}

    choice = {"group_id": gid, "keeper": keeper.path, "height": high["height"],
              "kept": facts(keeper), "copies": [facts(m) for m in rest]}
    files = [choice["kept"], *choice["copies"]]
    pick, why = recommend(files)
    choice["why"] = why
    try:
        if hold:
            raise Skip(hold, "review")
        if any(f["signed"] for f in files):
            raise Skip("ASL / sign-language edition", "review")
        if any(k[1] != keys[0][1] for k in keys):
            raise Skip("Different source, HDR or release flags", "review")
        for m, copy in zip(rest, choice["copies"]):
            copy["reason"] = _advantage(info[keeper.path], info[m.path], include_same_resolution)
            other = info[m.path]
            if any(high.get(k) != other.get(k) for k in ("transfer", "track_roles", "audio_profile")):
                raise Skip("Different transfer, audio or subtitle details", "review")
            if (high.get("fps") or other.get("fps")) and (
                    not high.get("fps") or not other.get("fps") or abs(high["fps"] - other["fps"]) > 0.1):
                raise Skip("Different frame rates", "review")
            if m.size > keeper.size:
                raise Skip("Lower resolution but larger file", "review")
        if pick is not choice["kept"]:
            raise Skip("Scan ranking and fresh comparison disagree", "review")
    except Skip as exc:
        if exc.category != "review" and not (exc.category == "tie" and pick):
            raise
        reason = str(exc) if exc.category != "tie" else "Same resolution; no automatic quarantine"
        if pick:
            choice.update(keeper=pick["path"], kept=pick, height=pick["height"],
                          copies=[f for f in files if f is not pick])
            snapshot = sorted((m.media_file_id, m.path, m.size, m.inode, info[m.path]) for m in members)
            choice["pick_token"] = history.token_of([history.Step(
                "keeper", json.dumps([gid, g.keeper_id, pick["id"], snapshot], sort_keys=True), str(g.updated_at))])
            choice["include_same_resolution"] = include_same_resolution
        return None, dict(choice, reason=reason)
    return plan, choice


def _plan(db, ids, include_same_resolution, job_id=None):
    roots = list(db.scalars(select(LibraryRoot)))
    plans, choices, steps, binding = [], [], [], []
    skips, reviews = [], []
    used = set()
    for gid in ids:
        try:
            plan, choice = _candidate(db, gid, roots, job_id, include_same_resolution)
        except Skip as exc:
            skips.append({"group_id": gid, "category": exc.category, "reason": str(exc)})
            continue
        except (OSError, ValueError, TypeError, AttributeError, KeyError, OverflowError):
            skips.append({"group_id": gid, "category": "protected", "reason": "Missing file or invalid metadata"})
            continue
        if plan is None:
            reviews.append(choice)
            skips.append({"group_id": gid, "category": "review", "reason": choice["reason"]})
            continue
        paths = [choice["keeper"], *(p for s in plan.steps for p in (s.src, s.dst) if p)]
        if len(set(paths)) != len(paths) or used.intersection(paths):
            skips.append({"group_id": gid, "category": "protected", "reason": "Overlapping paths"})
            continue
        used.update(paths)
        plans.append(plan)
        choices.append(choice)
        steps.extend(plan.steps)
        # Step tokens alone do not include the kept file or the group it belongs to.
        binding.append(history.Step("quality", json.dumps(choice, sort_keys=True), str(plan.group.updated_at)))
    if len(steps) > history.PREVIEW_LIMIT:
        raise history.StaleToken("Too many changes to show in full. Narrow the list and preview again.")
    return plans, choices, steps, binding + steps, skips, reviews


def cleanup(db, ids, preview, token, include_same_resolution=False):
    if not preview and not token:
        raise history.StaleToken("Preview these copies first, then apply the changes from the dialog.")
    plans, choices, steps, bound, skips, reviews = _plan(db, ids, include_same_resolution)
    scope = history.Step("quality-scope", json.dumps(ids), str(include_same_resolution))
    bound.append(scope)
    if preview:
        count = sum(len(c["copies"]) for c in choices)
        counts = Counter(item["category"] for item in skips)
        summary = {key: counts[key] for key in ("exact", "tie", "manual", "protected", "review")}
        summary.update(checked=len(ids), eligible=len(choices), skipped=len(skips))
        title = (f"{count} video {'copy' if count == 1 else 'copies'} selected for quarantine on this page" if count else
                 "No copies qualify for automatic quarantine on this page")
        if any(not p.trash for p in plans):
            title = f"Permanently delete {count} lower-quality video copies? This cannot be undone."
        return history.preview_payload(steps, quality=choices, title=title, quality_summary=summary,
                                       quality_skips=skips, quality_review=reviews,
                                       preview_token=history.token_of(bound))
    if not steps:
        raise history.StaleToken(history.STALE)
    history.check_token(db, bound, token)
    # Recheck one group at a time after its job checkpoint, including after a long pause.
    expected = {p.group.id: history.token_of([binding, *p.steps]) for p, binding in zip(plans, bound)}

    def body(ctx):
        with new_session() as session:
            def recheck(gid):
                session.expire_all()
                current, _, _, check, _, _ = _plan(session, [gid], include_same_resolution, ctx.job_id)
                history.check_token(session, check, expected[gid])
                return current[0]

            return executor.run_plans(session, plans, dry_run=False, ctx=ctx, recheck=recheck, confirmed=True)

    title = "Permanently deleting" if any(not p.trash for p in plans) else "Quarantining"
    return executor.enqueue_removal(db, steps, f"{title} lower-quality copies", "you", body,
                                    tuple(c["keeper"] for c in choices))
