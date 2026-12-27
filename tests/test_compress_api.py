"""Phase 9 API (plan §5): capabilities and the encoder ladder, every endpoint's shape,
settings, pause / resume / cancel, SSE and the run window."""

from __future__ import annotations

from datetime import datetime

import pytest

import compress_util as cu

JOB_KEYS = {"id", "kind", "candidate_id", "path", "name", "out_path", "status", "encoder", "preset",
            "src_codec", "src_bytes", "out_bytes", "saved_bytes", "saved_pct", "progress", "fps",
            "eta_seconds", "created_at", "started_at", "finished_at", "error", "change_id", "op_id",
            "original", "quality"}
CAND_KEYS = {"id", "kind", "path", "name", "out_name", "container_changes", "size", "codec", "width",
             "height", "resolution", "duration", "bitrate", "state", "reason_code", "reason",
             "est_saving_bytes", "est_saving_pct", "test", "job"}
CAPS_KEYS = {"state", "probed_at", "ffmpeg", "hevc", "av1", "vmaf", "images", "words", "ladder"}


@pytest.fixture
def lib(client, admin, tmp_path):
    return cu.library(client, tmp_path)


def _svc():
    from mediamaster.compress.service import get_service

    return get_service()


# --- capabilities ---------------------------------------------------------------------------


def test_capabilities_real_probe_cpu_mode(client, admin, monkeypatch):
    r = client.get("/api/v1/compress/capabilities")
    assert r.status_code == 200, r.text
    caps = r.json()
    assert set(caps) == CAPS_KEYS
    assert caps["state"] == "ready" and caps["probed_at"] and caps["ffmpeg"]["found"] is True
    h = caps["hevc"]
    assert set(h) == {"available", "encoder", "rung", "bit_depth", "hardware", "cpu_mode", "label"}
    assert h["available"] is True and h["encoder"] == "libx265" and h["cpu_mode"] is True
    assert h["hardware"] is False and h["rung"] in (5, 6) and h["label"] == "Processor (libx265)"
    assert "CPU mode" in caps["words"]
    assert caps["vmaf"] is cu.has_libvmaf()  # false on both machines (no libvmaf)
    assert caps["av1"]["available"] == ("libsvtav1" in cu.encoders())
    assert caps["images"] == {"png": True, "jpeg": True}
    assert [x["rung"] for x in caps["ladder"]][:5] == [1, 2, 3, 4, 5]
    assert all(set(x) >= {"rung", "encoder", "label", "ok", "reason"} for x in caps["ladder"])

    # Re-detect probes again; the encode ladder itself is covered above and by the fake-runner
    # tests, so the second probe returns this real result (saves a few seconds per run).
    from mediamaster.compress import probe

    calls = []
    real_result = {k: v for k, v in probe.current().items() if k != "_key"}
    monkeypatch.setattr(probe, "run_probe", lambda **kw: (calls.append(kw), dict(real_result))[1])
    r = client.post("/api/v1/compress/capabilities/redetect")
    assert r.status_code == 200 and r.json()["hevc"]["encoder"] == "libx265" and len(calls) == 1


ENC_LIST = " V....D {name:20s} fake\n"


def _fake(compiled: set[str], works, svt_help: str = "  -crf   <int>  E..V....... crf\n"):
    calls = []

    def run(argv, timeout):
        if argv[1:] == ["-version"]:
            return 0, "ffmpeg version 4.4.2-0ubuntu0.22.04.1 Copyright (c) 2000-2021\n", ""
        if "-encoders" in argv:
            return 0, "Encoders:\n ------\n" + "".join(ENC_LIST.format(name=n) for n in sorted(compiled)), ""
        if "-filters" in argv:
            return 0, " ... scale  V->V  Scale\n", ""
        if "-h" in argv:
            return 0, svt_help, ""
        enc = argv[argv.index("-c:v") + 1]
        pix = argv[argv.index("-pix_fmt") + 1] if "-pix_fmt" in argv else None
        calls.append((enc, pix, "-q:v" in argv))
        return (0 if works(enc, pix, argv) else 1), "", "error text that is never parsed"

    return run, calls


ALL = {"hevc_qsv", "hevc_nvenc", "libx265", "av1_qsv", "libsvtav1"}


def test_ladder_first_rung_wins():
    from mediamaster.compress import probe

    run, calls = _fake(ALL, lambda e, p, a: e in ("hevc_qsv", "av1_qsv"))
    caps = probe.run_probe(runner=run, ffmpeg="ffmpeg")
    assert caps["hevc"]["encoder"] == "hevc_qsv" and caps["hevc"]["rung"] == 1
    assert caps["hevc"]["hardware"] is True and caps["hevc"]["cpu_mode"] is False
    assert "CPU mode" not in caps["words"] and caps["words"] == "Intel Quick Sync (hardware, fast)."
    assert caps["ffmpeg"]["version"] == "4.4.2"
    assert calls[0] == ("hevc_qsv", "p010le", False)
    assert caps["av1"]["encoder"] == "av1_qsv"


def test_ladder_nothing_works():
    from mediamaster.compress import probe

    run, calls = _fake(ALL, lambda e, p, a: False)
    caps = probe.run_probe(runner=run, ffmpeg="ffmpeg")
    assert caps["hevc"]["available"] is False and caps["hevc"]["encoder"] is None
    assert caps["words"].startswith("No working HEVC encoder was found in this ffmpeg")
    assert caps["av1"]["available"] is False
    assert [c[0] for c in calls if c[0].startswith("hevc") or c[0] == "libx265"] == [
        "hevc_qsv", "hevc_qsv", "hevc_qsv", "hevc_qsv", "hevc_nvenc", "libx265", "libx265"]
    assert all(r["ok"] is False and r["reason"] == "Not available on this machine." for r in caps["ladder"])


def test_ladder_8bit_only_and_nvidia_words():
    from mediamaster.compress import probe

    run, _ = _fake({"libx265"}, lambda e, p, a: e == "libx265" and p == "yuv420p")
    caps = probe.run_probe(runner=run, ffmpeg="ffmpeg")
    assert caps["hevc"]["rung"] == 6 and caps["hevc"]["bit_depth"] == 8 and caps["hevc"]["cpu_mode"] is True
    assert "This ffmpeg can only make 8-bit HEVC." in caps["words"] and "CPU mode" in caps["words"]
    run, _ = _fake(ALL, lambda e, p, a: e == "hevc_nvenc")
    caps = probe.run_probe(runner=run, ffmpeg="ffmpeg")
    assert caps["hevc"]["encoder"] == "hevc_nvenc" and caps["words"] == "NVIDIA (hardware, fast)."


def test_encoder_not_compiled_in_is_not_probed():
    from mediamaster.compress import probe

    run, calls = _fake({"libx265"}, lambda e, p, a: True)
    caps = probe.run_probe(runner=run, ffmpeg="ffmpeg")
    assert {c[0] for c in calls} == {"libx265"}
    assert caps["ladder"][0]["reason"] == "Not in this ffmpeg build." and caps["ladder"][0]["ok"] is False
    assert caps["hevc"]["rung"] == 5 and caps["av1"]["available"] is False


def test_svt_without_crf_uses_cqp():
    from mediamaster.compress import probe

    run, calls = _fake({"libx265", "libsvtav1"}, lambda e, p, a: True, svt_help="  -rc <int>\n  -qp <int>\n")
    caps = probe.run_probe(runner=run, ffmpeg="ffmpeg")
    assert caps["av1"]["encoder"] == "libsvtav1" and caps["av1"]["label"] == "Processor (SVT-AV1)"


def test_no_ffmpeg(monkeypatch):
    from mediamaster.compress import probe

    caps = probe.run_probe(runner=None, ffmpeg=None)
    assert caps["ffmpeg"]["found"] is False and caps["hevc"]["available"] is False
    assert caps["words"] == "ffmpeg was not found, so video can't be compressed."


# --- endpoint shapes -------------------------------------------------------------------------


def test_status_and_candidates_shapes(client, lib, compress_media):
    st = client.get("/api/v1/compress/status").json()
    assert set(st) == {"scan", "queues", "totals", "keep_originals_days", "next_purge_at"}
    assert set(st["queues"]["video"]) == {"state", "paused_reason", "words", "queued", "current", "run_done",
                                         "run_failed"}
    assert set(st["totals"]["video"]) == {"done", "saved_bytes", "reclaimable_files", "reclaimable_bytes",
                                         "held_files", "held_bytes", "reclaimed_files", "reclaimed_bytes"}
    assert st["queues"]["video"]["state"] == "idle" and st["scan"]["scanning"] is False
    compress_media.copy("mkv2", lib["movie"] / "A", "Alpha.mkv")
    compress_media.copy("avi", lib["movie"] / "B", "Beta.avi")
    compress_media.copy("hevc", lib["movie"] / "C", "Gamma.mkv")
    cu.png_with_text(lib["movie"] / "A" / "poster.png", size=32)
    s = cu.scan(client)
    assert set(s) >= {"scanning", "kind", "started_at", "finished_at", "seen", "leftover_parts", "video", "image"}
    assert s["video"] == {"ready": 2, "skipped": 1, "unsupported": 0} and s["image"]["ready"] == 1
    r = client.get("/api/v1/compress/candidates?kind=video")
    body = r.json()
    assert set(body) == {"total", "totals", "items"} and body["total"] == 2
    assert set(body["totals"]) == {"files", "bytes", "est_saving_bytes"} and body["totals"]["files"] == 2
    it = body["items"][0]
    assert set(it) == CAND_KEYS
    assert it["resolution"] == "240p" and it["width"] == 320 and it["est_saving_pct"] > 0
    beta = next(i for i in body["items"] if i["name"] == "Beta.avi")
    assert beta["out_name"] == "Beta.mkv" and beta["container_changes"] is True and beta["codec"] == "mpeg4"
    assert body["totals"]["est_saving_bytes"] == sum(i["est_saving_bytes"] for i in body["items"])
    allv = client.get("/api/v1/compress/candidates?kind=video&state=all&sort=name&dir=asc").json()
    assert [i["name"] for i in allv["items"]] == ["Alpha.mkv", "Beta.avi", "Gamma.mkv"]
    page = client.get("/api/v1/compress/candidates?kind=video&state=all&sort=name&dir=desc&limit=1&offset=1").json()
    assert page["total"] == 3 and [i["name"] for i in page["items"]] == ["Beta.avi"]
    q = client.get("/api/v1/compress/candidates?kind=video&state=all&q=gam").json()
    assert [i["name"] for i in q["items"]] == ["Gamma.mkv"]
    sk = client.get("/api/v1/compress/candidates?kind=video&state=skipped").json()
    assert [i["name"] for i in sk["items"]] == ["Gamma.mkv"] and sk["items"][0]["est_saving_bytes"] is None
    for sort in ("size", "saving", "name", "path", "bitrate"):
        assert client.get(f"/api/v1/compress/candidates?kind=video&sort={sort}").status_code == 200
    for bad in ("", "?kind=sound", "?kind=video&sort=age", "?kind=video&limit=501", "?kind=video&state=gone",
                "?kind=video&offset=-1"):
        assert client.get(f"/api/v1/compress/candidates{bad}").status_code == 422, bad
    img = client.get("/api/v1/compress/candidates?kind=image").json()["items"][0]
    assert img["codec"] == "png" and img["est_saving_bytes"] is None


def test_jobs_shape_filters_and_totals(client, lib, compress_media):
    a = compress_media.copy("mkv2", lib["movie"] / "A", "Alpha.mkv")
    cu.preview_off(client)
    cu.scan(client)
    r = client.post("/api/v1/compress/jobs?wait=true", json={"kind": "video", "all": True, "q": "alp"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert set(body) >= {"preview", "queued", "job_ids", "refused", "jobs"} and body["queued"] == 1
    j = body["jobs"][0]
    assert set(j) == JOB_KEYS and j["status"] == "done" and j["name"] == "Alpha.mkv"
    assert j["saved_pct"] > 0 and j["encoder"] == "libx265" and j["preset"] == "transparent"
    assert j["src_codec"] == "h264" and j["progress"] == 1
    lst = client.get("/api/v1/compress/jobs").json()
    assert set(lst) == {"total", "items"} and lst["total"] == 1
    assert client.get("/api/v1/compress/jobs?status=active").json()["total"] == 0
    assert client.get("/api/v1/compress/jobs?status=done,failed&kind=video").json()["total"] == 1
    assert client.get("/api/v1/compress/jobs?kind=image").json()["total"] == 0
    assert client.get("/api/v1/compress/jobs?limit=501").status_code == 422
    c = cu.cand(client, a.name)
    assert c["state"] == "done" and c["job"]["id"] == j["id"]
    assert [i["name"] for i in cu.candidates(client, state="done")] == ["Alpha.mkv"]
    st = client.get("/api/v1/compress/status").json()
    t = st["totals"]["video"]
    assert t["done"] == 1 and t["saved_bytes"] == j["saved_bytes"]
    assert t["reclaimable_files"] == 0 and t["held_files"] == 1 and t["held_bytes"] == j["src_bytes"]
    assert st["queues"]["video"]["run_done"] == 1
    r = client.post("/api/v1/compress/jobs", json={"kind": "video", "candidate_ids": [c["id"]]})
    assert r.status_code == 409 and r.json()["detail"] == "None of these files can be compressed."
    assert r.json()["refused"][0]["id"] == c["id"]
    for bad in ({"kind": "audio"}, {"kind": "video", "candidate_ids": "x"}, {"kind": "video", "preset": "best"},
                {"kind": "video", "candidate_ids": [1], "codec": "h264"}):
        assert client.post("/api/v1/compress/jobs", json=bad).status_code == 422, bad


def test_auth_required_and_no_folders(client):
    for method, path in (("get", "capabilities"), ("post", "scan"), ("get", "candidates?kind=video"),
                         ("post", "test"), ("post", "jobs"), ("get", "jobs"), ("post", "pause"),
                         ("post", "resume"), ("post", "cancel"), ("get", "status"), ("post", "purge"),
                         ("post", "capabilities/redetect")):
        r = getattr(client, method)(f"/api/v1/compress/{path}")
        assert r.status_code == 401, (path, r.status_code)
    client.post("/api/v1/setup", json={"username": "admin", "password": "correct horse"})
    r = client.post("/api/v1/compress/scan", json={})
    assert r.status_code == 409 and r.json()["detail"] == "Add your folders in Settings first."


def test_scan_already_running_409(client, lib):
    svc = _svc()
    assert svc.scan_lock.acquire(blocking=False)
    try:
        r = client.post("/api/v1/compress/scan", json={"kind": "video"})
        assert r.status_code == 409 and r.json()["detail"] == "A scan is already running."
    finally:
        svc.scan_lock.release()
    r = client.post("/api/v1/compress/scan", json={"kind": "video"})
    # the old field, plus the job (Part 2's compatibility rule: old fields at the top, plus `job`)
    assert r.status_code == 202 and r.json()["scanning"] is True and "job" in r.json(), r.text
    cu.wait_for(lambda: not client.get("/api/v1/compress/status").json()["scan"]["scanning"], 30)


def test_no_encoder_409(client, lib, compress_media, monkeypatch):
    from mediamaster.compress import probe

    src = compress_media.copy("mkv2", lib["movie"] / "A")
    cu.scan(client)
    run, _ = _fake(ALL, lambda e, p, a: False)
    broken = probe.run_probe(runner=run, ffmpeg="ffmpeg")
    monkeypatch.setattr(probe, "capabilities", lambda *a, **k: broken)
    cid = cu.cand(client, src.name)["id"]
    for path, body in (("jobs", {"kind": "video", "candidate_ids": [cid]}), ("test", {"candidate_ids": [cid]})):
        r = client.post(f"/api/v1/compress/{path}", json=body)
        assert r.status_code == 409 and r.json()["detail"].startswith("No working HEVC encoder"), r.text


# --- settings ---------------------------------------------------------------------------------


def test_settings_defaults_validation_and_av1(client, admin, monkeypatch):
    s = client.get("/api/v1/settings").json()
    assert s["compress_codec"] == "hevc" and s["compress_preset"] == "transparent"
    assert s["compress_min_saving"] == 10 and s["compress_verify_hashes"] is True
    assert s["compress_window"] == {"always": True, "start": "01:00", "end": "06:00"}
    assert s["compress_keep_originals_days"] == 7 and s["compress_images"] is True
    assert s["compress_image_min_saving"] == 3
    for bad in ({"compress_min_saving": 0}, {"compress_min_saving": 91}, {"compress_image_min_saving": 0},
                {"compress_image_min_saving": 91}, {"compress_keep_originals_days": -2},
                {"compress_keep_originals_days": 366}, {"compress_preset": "best"}, {"compress_codec": "vp9"},
                {"compress_window": {"always": False, "start": "25:00", "end": "06:00"}},
                {"compress_window": {"always": False, "start": "1:00", "end": "06:00"}},
                {"compress_verify_hashes": "maybe"}):
        assert client.patch("/api/v1/settings", json=bad).status_code == 422, bad
    ok = {"compress_window": {"always": False, "start": "22:00", "end": "06:00"}, "compress_preset": "smaller",
          "compress_min_saving": 90, "compress_keep_originals_days": -1, "compress_images": False}
    r = client.patch("/api/v1/settings", json=ok)
    assert r.status_code == 200 and all(r.json()[k] == v for k, v in ok.items())
    from mediamaster.compress import probe

    run, _ = _fake({"libx265"}, lambda e, p, a: True)
    no_av1 = probe.run_probe(runner=run, ffmpeg="ffmpeg")
    monkeypatch.setattr(probe, "capabilities", lambda *a, **k: no_av1)
    r = client.patch("/api/v1/settings", json={"compress_codec": "av1"})
    assert r.status_code == 422 and "AV1 is not available with this ffmpeg" in r.text
    assert client.get("/api/v1/settings").json()["compress_codec"] == "hevc"


# --- queue control ------------------------------------------------------------------------------


def test_pause_resume_and_cancel_by_id(client, lib, compress_media):
    a = compress_media.copy("mkv2", lib["movie"] / "A", "Alpha.mkv")
    b = compress_media.copy("mkv2", lib["movie"] / "B", "Beta.mkv")
    cu.preview_off(client)
    q = client.post("/api/v1/compress/pause", json={}).json()
    assert q["video"]["state"] == "paused" and q["image"]["state"] == "paused"
    cu.scan(client)
    r = client.post("/api/v1/compress/jobs", json={"kind": "video",
                                                   "candidate_ids": [cu.cand(client, a.name)["id"],
                                                                     cu.cand(client, b.name)["id"]]})
    j1, j2 = r.json()["job_ids"]
    assert client.get("/api/v1/compress/status").json()["queues"]["video"]["queued"] == 2
    r = client.post("/api/v1/compress/cancel", json={"kind": "video", "job_ids": [j1]})
    assert r.status_code == 200 and r.json()["cancelled"] == 1 and "video" in r.json()
    assert cu.job(client, j1)["status"] == "cancelled" and cu.job(client, j2)["status"] == "queued"
    assert cu.cand(client, a.name)["state"] == "ready"
    r = client.post("/api/v1/compress/cancel", json={"kind": "video"})
    assert r.json()["cancelled"] == 1 and cu.job(client, j2)["status"] == "cancelled"
    q = client.post("/api/v1/compress/resume", json={"kind": "video"}).json()
    assert q["video"]["state"] == "idle" and q["video"]["paused_reason"] is None
    assert q["image"]["state"] == "paused"


def test_cancel_stops_the_file_in_progress(client, lib, compress_media):
    src = compress_media.copy("long", lib["movie"] / "L")
    digest = cu.sha(src)
    cu.preview_off(client)
    cu.scan(client)
    jid = client.post("/api/v1/compress/jobs", json={"kind": "video",
                                                     "candidate_ids": [cu.cand(client, src.name)["id"]]}).json()["job_ids"][0]
    cu.wait_for(lambda: cu.job(client, jid)["status"] == "running", 60)
    r = client.post("/api/v1/compress/cancel", json={"kind": "video"})
    assert r.status_code == 200
    cu.wait_for(lambda: cu.job(client, jid)["status"] == "cancelled", 30)
    assert cu.sha(src) == digest and not list(src.parent.glob("*.part"))
    assert _svc().current_process("video") is None


def test_sse_compress_job_event(client, lib, monkeypatch):
    from mediamaster import events

    seen = []
    real = events.bus.publish
    monkeypatch.setattr(events.bus, "publish", lambda ev, data: (seen.append((ev, dict(data))), real(ev, data)))
    cu.png_with_text(lib["movie"] / "P" / "poster.png", size=32)
    cu.preview_off(client)
    cu.scan(client, "image")
    cid = cu.cand(client, "poster.png", "image")["id"]
    jid = client.post("/api/v1/compress/jobs", json={"kind": "image", "candidate_ids": [cid]}).json()["job_ids"][0]
    cu.wait_for(lambda: cu.job(client, jid)["status"] == "done", 30)
    types = [d.get("type") for e, d in seen if e == "compress"]
    assert "job" in types and "queue" in types and "scan" in types and "totals" in types
    done = [d for e, d in seen if e == "compress" and d.get("type") == "job" and d.get("status") == "done"]
    assert done and done[0]["id"] == jid
    assert "history" in [e for e, _ in seen]


def test_run_window_waits_then_runs(client, lib):
    svc = _svc()
    cu.png_with_text(lib["movie"] / "P" / "poster.png", size=32)
    cu.preview_off(client)
    client.patch("/api/v1/settings", json={"compress_window": {"always": False, "start": "01:00", "end": "06:00"}})
    svc.clock = lambda: datetime(2026, 11, 29, 12, 0)
    cu.scan(client, "image")
    cid = cu.cand(client, "poster.png", "image")["id"]
    jid = client.post("/api/v1/compress/jobs", json={"kind": "image", "candidate_ids": [cid]}).json()["job_ids"][0]
    q = cu.wait_for(lambda: (lambda x: x if x["state"] == "waiting" else None)(
        client.get("/api/v1/compress/status").json()["queues"]["image"]), 10)
    assert q["paused_reason"] == "window" and q["words"] == "Waits until 01:00" and q["queued"] == 1
    assert cu.job(client, jid)["status"] == "queued"
    svc.clock = lambda: datetime(2026, 11, 29, 2, 0)
    svc.kick("image")
    cu.wait_for(lambda: cu.job(client, jid)["status"] == "done", 30)
