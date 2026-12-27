"""Phase 9 and History: one change per run, compress changes take no revert-window position,
restorable until the originals are purged, overlap both ways, quarantine retention for
compress originals, Purge now, and Phase 8 behavior unchanged."""

from __future__ import annotations

import os
import uuid
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import select

import compress_util as cu
from compress_util import say_so, sha


@pytest.fixture
def lib(client, admin, tmp_path):
    return cu.library(client, tmp_path)


def _sort(src: Path, dst: Path) -> int:
    """A sort change recorded the way Phase 8 records one: journal first, then the move."""
    from mediamaster.db import new_session
    from mediamaster.history import Change

    with new_session() as db:
        ch = Change(db, uuid.uuid4().hex, "sort")
        dst.parent.mkdir(parents=True, exist_ok=True)
        st = src.stat()
        j = ch.journal(None, "move", str(src), str(dst), st.st_size, st.st_mtime)
        os.rename(src, dst)
        j.status = "done"
        db.commit()
        return ch.finish().id


def _images(lib, n: int, size: int = 48) -> list[Path]:
    return [cu.png_with_text(lib["movie"] / f"I{i}" / "poster.png", size=size, seed=i) for i in range(n)]


def _optimize(client, paths: list[Path]) -> list[dict]:
    cu.scan(client, "image")
    by_path = {i["path"]: i["id"] for i in cu.candidates(client, "image")}
    r = cu.compress(client, [by_path[str(p)] for p in paths], kind="image")
    assert r.status_code == 200, r.text
    return r.json()["jobs"]


def test_one_change_per_run_and_a_new_one_after_a_pause(client, lib, compress_media):
    srcs = [compress_media.copy("mkv2", lib["movie"] / f"M{i}", f"Movie {i}.mkv") for i in range(3)]
    imgs = _images(lib, 2)
    cu.preview_off(client)
    cu.scan(client)
    ids = [cu.cand(client, p.name)["id"] for p in srcs]
    jobs = cu.compress(client, ids).json()["jobs"]
    assert [j["status"] for j in jobs] == ["done"] * 3
    hist = client.get("/api/v1/history?kind=compress").json()["items"]
    assert len(hist) == 1 and hist[0]["counts"]["compressed"] == 3
    assert hist[0]["title"].startswith("Compressed 3 videos, saved ")
    assert hist[0]["status"] == "done"
    # A run that a pause interrupts ends; the run after the resume is a second change (the
    # image queue here: the same run logic, without another encode).
    by_path = {i["path"]: i["id"] for i in cu.candidates(client, "image")}
    client.post("/api/v1/compress/pause", json={"kind": "image"})
    r = client.post("/api/v1/compress/jobs", json={"kind": "image", "candidate_ids": [by_path[str(p)] for p in imgs]})
    jids = r.json()["job_ids"]
    assert [cu.job(client, j)["status"] for j in jids] == ["queued", "queued"]
    assert len(client.get("/api/v1/history?kind=compress").json()["items"]) == 1
    client.post("/api/v1/compress/resume", json={"kind": "image"})
    cu.wait_for(lambda: all(cu.job(client, j)["status"] == "done" for j in jids), 60)
    hist = cu.wait_for(lambda: (lambda h: h if len(h) == 2 and h[0]["status"] == "done" else None)(
        client.get("/api/v1/history?kind=compress").json()["items"]), 20)
    assert hist[0]["title"].startswith("Optimized 2 images, saved ") and hist[0]["counts"]["compressed"] == 2


def test_compress_runs_never_push_a_sort_out_of_the_window(client, lib):
    cu.preview_off(client)
    assert client.patch("/api/v1/settings", json={"history_keep": 2}).status_code == 200
    (lib["movie"] / "incoming").mkdir()
    loose = lib["movie"] / "incoming" / "Film.mkv"
    loose.write_bytes(b"film" * 100)
    sort_id = _sort(loose, lib["movie"] / "Film (2001)" / "Film (2001).mkv")
    imgs = _images(lib, 12, size=32)
    cu.scan(client, "image")
    by_path = {i["path"]: i["id"] for i in cu.candidates(client, "image")}
    for p in imgs:  # 12 separate runs
        r = cu.compress(client, [by_path[str(p)]], kind="image")
        assert r.json()["jobs"][0]["status"] == "done", r.text
    comp = client.get("/api/v1/history?kind=compress&limit=50").json()["items"]
    assert len(comp) == 12 and all(c["revertible"] for c in comp)
    rev = {c["id"] for c in client.get("/api/v1/history?revertible=true&limit=50").json()["items"]}
    assert sort_id in rev and {c["id"] for c in comp} <= rev
    r = say_so(client, f"/api/v1/history/{sort_id}/revert")
    assert r.status_code == 200, r.text
    assert loose.exists()


def test_compression_protected_before_deadline_and_audited_after_purge(client, lib):
    cu.preview_off(client)
    jobs = _optimize(client, _images(lib, 2))
    cid = jobs[0]["change_id"]
    early = client.post("/api/v1/compress/purge", json={"job_ids": [jobs[0]["id"]]})
    assert early.json()["deleted"] == 0 and _qpath(jobs[0]).exists()
    assert client.get(f"/api/v1/history/{cid}").json()["revertible"]
    for job in jobs:
        _age_quarantine(job["id"], 8)
    r = client.post("/api/v1/compress/purge", json={"job_ids": [jobs[0]["id"]]})
    assert r.status_code == 200 and r.json()["deleted"] == 1, r.text
    assert not client.get(f"/api/v1/history/{cid}").json()["revertible"]  # past seven days
    r = client.post("/api/v1/compress/purge", json={})
    assert r.status_code == 200 and r.json()["deleted"] == 1
    ch = client.get(f"/api/v1/history/{cid}").json()
    gone = "The originals were cleared from quarantine, so this can't be restored"
    assert ch["revertible"] is False and ch["why_not"] == gone
    r = client.post(f"/api/v1/history/{cid}/revert")
    assert r.status_code == 409 and r.json()["detail"] == gone
    assert {j["original"] for j in client.get("/api/v1/compress/jobs").json()["items"]} == {"purged"}


def test_expired_compression_kept_for_manual_recovery(client, lib):
    cu.preview_off(client)
    client.patch("/api/v1/settings", json={"compress_keep_originals_days": -1})
    src = _images(lib, 1)[0]
    digest = sha(src)
    job = _optimize(client, [src])[0]
    _age_quarantine(job["id"], 10)
    assert client.post(f"/api/v1/history/{job['change_id']}/revert").status_code == 409
    body = {"op_ids": [job["op_id"]]}
    assert client.post("/api/v1/quarantine/restore", json=body).status_code == 409
    response = client.post("/api/v1/quarantine/restore", json={**body, "restore_original": True})
    assert response.status_code == 200 and response.json()["restored"] == 1, response.text
    assert sha(src) == digest


def test_overlap_sort_then_compress(client, lib, compress_media):
    src = compress_media.copy("mkv2", lib["movie"] / "incoming", "Film.mkv")
    digest = sha(src)
    sorted_to = lib["movie"] / "Film (2001)" / "Film (2001).mkv"
    sort_id = _sort(src, sorted_to)
    cu.preview_off(client)
    cu.scan(client)
    j = cu.compress(client, [cu.cand(client, sorted_to.name)["id"]]).json()["jobs"][0]
    assert j["status"] == "done", j
    title = client.get(f"/api/v1/history/{j['change_id']}").json()["title"]
    # Phase 10 part 4 (plan §5.5): no overlap refusal. The sort's file is now the compressed one,
    # so the sort's revert refuses that file with its own words; the compress change goes first.
    r = client.post(f"/api/v1/history/{sort_id}/revert")
    assert r.status_code == 409 and "blocked_by" not in r.json()
    assert sorted_to.exists()
    r = say_so(client, f"/api/v1/history/{j['change_id']}/revert")
    assert r.status_code == 200, r.text
    r = say_so(client, f"/api/v1/history/{sort_id}/revert")
    assert r.status_code == 200 and r.json()["status"] == "done", r.text
    assert src.exists() and sha(src) == digest and not sorted_to.exists()
    assert cu.job(client, j["id"])["status"] == "restored"


def test_compress_change_is_blocked_by_a_newer_sort_of_the_new_file(client, lib):
    cu.preview_off(client)
    src = _images(lib, 1)[0]
    j = _optimize(client, [src])[0]
    elsewhere = lib["movie"] / "Elsewhere" / src.name
    _sort(src, elsewhere)
    # Phase 10 part 4 (plan §5.5, §5.6): the sort moved the compressed file; Restore original finds
    # it by its uid, sets it aside and puts the original back where it was. No overlap refusal.
    r = client.post(f"/api/v1/history/ops/{j['op_id']}/revert")
    assert r.status_code == 200, r.text
    assert src.exists() and not elsewhere.exists()


def _age_quarantine(job_id: int, days: float) -> None:
    from mediamaster.db import new_session
    from mediamaster.models import ChangeSet, JournalOp, utcnow

    with new_session() as db:
        q = db.scalar(select(JournalOp).where(JournalOp.unit == job_id, JournalOp.op == "quarantine"))
        q.created_at = utcnow() - timedelta(days=days)
        change = db.scalar(select(ChangeSet).where(ChangeSet.batch == q.batch))
        change.created_at = change.finished_at = q.created_at
        db.commit()


def _nightly(now=None) -> dict:
    from mediamaster.db import new_session
    from mediamaster.maintenance import nightly

    with new_session() as db:
        return nightly(db, now=now)


def _qpath(job: dict) -> Path:
    return Path(cu.journal(id=job["op_id"])[0].dst)


def test_retention_keep_7_nightly(client, lib):
    cu.preview_off(client)
    jobs = _optimize(client, _images(lib, 2))
    _age_quarantine(jobs[0]["id"], 8)
    _age_quarantine(jobs[1]["id"], 6)
    assert _nightly()["compress"]["deleted"] == 0  # the batch finished six days ago
    _age_quarantine(jobs[0]["id"], 8)
    out = _nightly()
    assert out["compress"]["deleted"] == 1
    assert not _qpath(jobs[0]).exists() and _qpath(jobs[1]).exists()
    cleanup = client.get("/api/v1/history?kind=cleanup").json()["items"]
    assert len(cleanup) == 1 and cleanup[0]["title"] == "Cleared 1 compressed original from quarantine"
    assert cleanup[0]["trigger"] == "maintenance"
    assert cu.job(client, jobs[0]["id"])["original"] == "purged"


def test_legacy_retention_zero_is_clamped_to_seven_days(client, lib):
    cu.preview_off(client)
    assert client.patch("/api/v1/settings", json={"compress_keep_originals_days": 0}).status_code == 200
    jobs = _optimize(client, _images(lib, 2))
    assert all(j["status"] == "done" for j in jobs)
    for j in jobs:
        assert cu.job(client, j["id"])["original"] == "quarantined" and _qpath(j).exists()
    cleanup = client.get("/api/v1/history?kind=cleanup").json()["items"]
    assert cleanup == []
    assert client.get("/api/v1/settings").json()["compress_keep_originals_days"] == 7


def test_retention_keep_minus_1_and_preview_mode_never_purge(client, lib):
    from mediamaster.models import utcnow

    cu.preview_off(client)
    client.patch("/api/v1/settings", json={"compress_keep_originals_days": -1})
    jobs = _optimize(client, _images(lib, 1))
    _age_quarantine(jobs[0]["id"], 400)
    assert _nightly(now=utcnow())["compress"]["deleted"] == 0
    assert _qpath(jobs[0]).exists()
    # Preview mode on: neither keep = 0 nor the nightly purge runs.
    client.patch("/api/v1/settings", json={"compress_keep_originals_days": 0, "dry_run": True})
    more = _images(lib, 3)[1:]
    j2 = _optimize(client, more)
    assert all(j["status"] == "done" for j in j2)
    assert all(_qpath(j).exists() for j in j2)
    client.patch("/api/v1/settings", json={"compress_keep_originals_days": 7})
    _age_quarantine(j2[0]["id"], 30)
    assert "compress" not in _nightly() or _nightly()["compress"]["deleted"] == 0
    assert _qpath(j2[0]).exists()
    assert client.get("/api/v1/compress/status").json()["next_purge_at"] is None


def test_phase8_cleanup_never_takes_compress_originals(client, lib):
    from mediamaster.db import new_session
    from mediamaster.history import purge_quarantine
    from mediamaster.models import utcnow

    cu.preview_off(client)
    jobs = _optimize(client, _images(lib, 2))
    with new_session() as db:
        out = purge_quarantine(db, preview=True, now=utcnow() + timedelta(days=1000))
    assert out["ops"] == [] and out["count"] == 0
    s = client.get("/api/v1/quarantine/summary").json()
    assert s["files"] == 0 and s["bytes"] == 0
    assert s["compress"]["files"] == 2 and s["compress"]["bytes"] == sum(j["src_bytes"] for j in jobs)
    st = client.get("/api/v1/compress/status").json()
    assert st["next_purge_at"] is not None and st["keep_originals_days"] == 7


def test_purge_now_preview_apply_totals_and_a_changed_copy_is_kept(client, lib):
    jobs = _optimize(client, _images(lib, 3))
    st = client.get("/api/v1/compress/status").json()["totals"]["image"]
    assert st["held_files"] == 3 and st["reclaimable_files"] == 0
    for job in jobs:
        _age_quarantine(job["id"], 8)
    st = client.get("/api/v1/compress/status").json()["totals"]["image"]
    assert st["reclaimable_files"] == 3 and st["reclaimed_files"] == 0
    changed = _qpath(jobs[2])
    changed.write_bytes(changed.read_bytes() + b"x")
    pr = client.post("/api/v1/compress/purge", json={"kind": "image"})
    assert pr.status_code == 200 and pr.json()["preview"] is True
    ops = pr.json()["ops"]
    assert [o["op"] for o in ops] == ["delete"] * 3 and all(o["size"] for o in ops)
    assert [o["will"] for o in ops].count("refused") == 1
    assert pr.json()["title"] == "Delete 3 originals from quarantine"
    r = say_so(client, "/api/v1/compress/purge", json={"kind": "image"})
    assert r.status_code == 200 and r.json()["deleted"] == 2 and r.json()["change_id"], r.text
    assert changed.exists() and not _qpath(jobs[0]).exists()
    st = client.get("/api/v1/compress/status").json()["totals"]["image"]
    assert st["reclaimable_files"] == 0 and st["reclaimed_files"] == 2
    assert st["reclaimed_bytes"] == jobs[0]["src_bytes"] + jobs[1]["src_bytes"]


def test_restore_refused_when_the_new_file_was_changed(client, lib):
    cu.preview_off(client)
    p = _images(lib, 1)[0]
    j = _optimize(client, [p])[0]
    p.write_bytes(p.read_bytes() + b"edited")
    new = sha(p)
    r = client.post(f"/api/v1/history/ops/{j['op_id']}/revert")
    assert r.status_code == 409
    assert r.json()["detail"] == ("The compressed file was changed after mediaMaster made it, so it was left "
                                  "alone. The original stays in quarantine.")
    assert sha(p) == new and _qpath(j).exists()
