"""Phase 9: Compress video (audio and subtitles untouched). Jobs on generated fixtures:
layout, chapters, duration, packet count and stream hashes are checked after each job; the
original waits in quarantine and History restores it byte for byte."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

import compress_util as cu
from compress_util import say_so, sha


@pytest.fixture
def lib(client, admin, tmp_path):
    return cu.library(client, tmp_path)


def _layout(info: dict) -> list:
    keys = ("default", "forced")
    out = []
    for s in info["streams"]:
        if s["codec_type"] not in ("audio", "subtitle", "attachment"):
            continue
        d = s.get("disposition") or {}
        lang = (s.get("tags") or {}).get("language")
        out.append((s["codec_type"], s.get("codec_name"), s.get("channels"),
                    None if lang in (None, "", "und") else lang, tuple(d.get(k, 0) for k in keys),
                    (s.get("tags") or {}).get("filename")))
    return out


def _quarantine_row(op_id: int):
    rows = cu.journal(id=op_id)
    assert rows and rows[0].op == "quarantine"
    return rows[0]


def test_mp4_and_mkv_job_every_check_holds(client, lib, compress_media):
    mp4 = compress_media.copy("mp4", lib["movie"] / "Mövie (2020)")
    mkv = compress_media.copy("mkv", lib["tv"] / "Shöw [x]" / "Season 01")
    before = {}
    for p in (mp4, mkv):
        before[p] = dict(sha=sha(p), size=p.stat().st_size, info=cu.ffprobe(p), packets=cu.packets(p),
                         hash=cu.stream_hash(p))
    cu.scan(client)
    ids = [cu.cand(client, mp4.name)["id"], cu.cand(client, mkv.name)["id"]]
    r = cu.compress(client, ids)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["preview"] is False and body["queued"] == 2 and len(body["jobs"]) == 2
    for j in body["jobs"]:
        assert j["status"] == "done", j
        p = Path(j["path"])
        b = before[p]
        assert j["out_path"] == str(p)  # same container, same name
        info = cu.ffprobe(p)
        v = [s for s in info["streams"] if s["codec_type"] == "video"][0]
        assert v["codec_name"] == "hevc"
        assert _layout(info) == _layout(b["info"])
        assert len(info["chapters"]) == len(b["info"]["chapters"]) == 2
        assert abs(float(info["format"]["duration"]) - float(b["info"]["format"]["duration"])) <= 2
        assert cu.packets(p) == b["packets"]
        assert cu.stream_hash(p) == b["hash"]
        assert p.stat().st_size <= b["size"] * 0.9
        assert j["out_bytes"] == p.stat().st_size and j["src_bytes"] == b["size"]
        assert j["saved_bytes"] == b["size"] - p.stat().st_size and j["original"] == "quarantined"
        q = _quarantine_row(j["op_id"])
        assert q.src == str(p) and Path(q.dst).exists() and ".mediamaster-trash" in q.dst
        assert sha(q.dst) == b["sha"]
        assert not list(p.parent.glob("*.mm-compress.part"))
    hist = client.get("/api/v1/history?kind=compress").json()["items"]
    assert len(hist) == 1 and hist[0]["kind"] == "compress"
    assert hist[0]["counts"]["compressed"] == 2 and hist[0]["title"].startswith("Compressed 2 videos, saved ")
    assert hist[0]["revertible"] is True
    assert {j["change_id"] for j in body["jobs"]} == {hist[0]["id"]}


def test_two_subtitles_without_default_keep_both_flags_off(client, lib, compress_media):
    src = compress_media.copy("mkv2", lib["movie"] / "Twö")
    subs = cu.streams(src, "subtitle")
    assert len(subs) == 2 and all(s["disposition"]["default"] == 0 for s in subs)
    cu.preview_off(client)
    cu.scan(client)
    r = cu.compress(client, [cu.cand(client, src.name)["id"]])
    assert r.json()["jobs"][0]["status"] == "done", r.text
    out = cu.streams(src, "subtitle")
    assert [s["disposition"]["default"] for s in out] == [0, 0]
    assert [s["disposition"]["forced"] for s in out] == [0, 0]


def test_restore_per_file_and_whole_run(client, lib, compress_media):
    a = compress_media.copy("mp4", lib["movie"] / "A")
    b = compress_media.copy("mkv2", lib["movie"] / "B")
    digest = {a: sha(a), b: sha(b)}
    cu.scan(client)
    ids = [cu.cand(client, a.name)["id"], cu.cand(client, b.name)["id"]]
    jobs = {Path(j["path"]): j for j in cu.compress(client, ids).json()["jobs"]}
    assert all(j["status"] == "done" for j in jobs.values())
    # One file, through History's per-file restore (preview first: preview mode is on).
    ja = jobs[a]
    pr = client.post(f"/api/v1/history/ops/{ja['op_id']}/revert")
    assert pr.status_code == 200 and pr.json()["preview"] is True
    assert [o["op"] for o in pr.json()["ops"]] == ["swap_out", "restore"]
    r = say_so(client, f"/api/v1/history/ops/{ja['op_id']}/revert")
    assert r.status_code == 200, r.text
    assert sha(a) == digest[a] and not list(a.parent.glob("*.part"))
    assert cu.job(client, ja["id"])["status"] == "restored"
    assert cu.job(client, ja["id"])["original"] == "restored"
    assert sha(b) != digest[b]  # the other file is still the compressed one
    # The whole run restores what is left.
    cid = ja["change_id"]
    r = say_so(client, f"/api/v1/history/{cid}/revert")
    assert r.status_code == 200, r.text
    assert sha(b) == digest[b]
    assert cu.job(client, jobs[b]["id"])["status"] == "restored"
    kinds = [c["kind"] for c in client.get("/api/v1/history").json()["items"]]
    assert kinds.count("restore") == 2
    # Restored files are not offered again until they change.
    cu.scan(client)
    for p in (a, b):
        c = cu.cand(client, p.name)
        assert c["state"] == "restored" and c["reason_code"] == "restored" and c["reason"]
    assert not [i for i in cu.candidates(client, state="ready") if i["name"] in (a.name, b.name)]


def test_skips_with_reasons(client, lib, compress_media):
    m = lib["movie"]
    compress_media.copy("hevc", m / "H")
    compress_media.copy("hdr", m / "R")
    compress_media.copy("interlaced", m / "I")
    one = compress_media.copy("mkv2", m / "L", "Linked One.mkv")
    os.link(one, m / "L" / "Linked Two.mkv")
    target = compress_media.copy("mkv2", m / "S", "Target.mkv")
    os.symlink(target, m / "S" / "Pointer.mkv")
    fresh = compress_media.copy("mkv2", m / "F", "Fresh.mkv")
    os.utime(fresh)  # changed just now
    compress_media.copy("avi", m / "T")
    (m / "T" / "Old Film (1999).mkv").write_bytes(b"something already here")
    cu.age(m / "T" / "Old Film (1999).mkv")
    (m / "U").mkdir()
    (m / "U" / "Stream.ts").write_bytes(b"\x47" * 188 * 10)
    cu.age(m / "U" / "Stream.ts")
    cu.scan(client)
    want = {
        "Already Small (2019).mkv": "already",
        "Bright HDR (2021).mp4": "hdr",
        "Old TV (1990).mkv": "interlaced",
        "Linked One.mkv": "hardlink",
        "Linked Two.mkv": "hardlink",
        "Pointer.mkv": "link",
        "Fresh.mkv": "recent",
        "Old Film (1999).avi": "name_taken",
        "Stream.ts": "unsupported",
    }
    for name, code in want.items():
        c = cu.cand(client, name)
        assert c["reason_code"] == code, (name, c)
        assert c["reason"], c
        assert c["state"] == ("unsupported" if code == "unsupported" else "skipped")
    assert "HEVC" in cu.cand(client, "Already Small (2019).mkv")["reason"]
    assert "Old Film (1999).mkv" in cu.cand(client, "Old Film (1999).avi")["reason"]
    assert cu.cand(client, "Target.mkv")["state"] == "ready"
    ready = {i["name"] for i in cu.candidates(client, state="ready")}
    assert ready == {"Target.mkv"}
    skipped = {i["name"] for i in cu.candidates(client, state="skipped")}
    assert set(want) <= skipped


def test_not_worth_it_discards_and_is_not_retried(client, lib, compress_media):
    src = compress_media.copy("mkv2", lib["movie"] / "N")
    st0 = src.stat()
    digest = sha(src)
    cu.preview_off(client)
    assert client.patch("/api/v1/settings", json={"compress_min_saving": 90}).status_code == 200
    # 99 is above the allowed range; the check uses the highest allowed value with a fixture
    # that cannot shrink that much.
    cu.scan(client)
    r = cu.compress(client, [cu.cand(client, src.name)["id"]])
    j = r.json()["jobs"][0]
    assert j["status"] == "not_worth_it", j
    assert "smaller" in j["error"]
    assert not list(src.parent.glob("*.part"))
    st = src.stat()
    assert sha(src) == digest and st.st_mtime_ns == st0.st_mtime_ns
    assert cu.journal(op="quarantine") == []
    cu.scan(client)
    c = cu.cand(client, src.name)
    assert c["state"] == "not_worth_it" and c["reason_code"] == "not_worth_it" and "90%" in c["reason"]
    # The file changes: judged again, ready.
    os.utime(src, (st0.st_atime - 3600, st0.st_mtime - 3600))
    cu.scan(client)
    assert cu.cand(client, src.name)["state"] == "ready"


def test_min_saving_99_is_refused_by_settings(client, admin):
    r = client.patch("/api/v1/settings", json={"compress_min_saving": 99})
    assert r.status_code == 422


def test_legacy_containers_become_mkv_mov_stays_and_restore(client, lib, compress_media):
    srcs = [compress_media.copy(n, lib["movie"] / n.upper()) for n in ("avi", "wmv", "flv", "mov")]
    before = {p: (sha(p), cu.stream_hash(p), cu.packets(p)) for p in srcs}
    cu.preview_off(client)
    cu.scan(client)
    c = {p: cu.cand(client, p.name) for p in srcs}
    for p in srcs:
        assert c[p]["state"] == "ready"
        want = ".mov" if p.suffix == ".mov" else ".mkv"
        assert c[p]["out_name"] == p.stem + want and c[p]["container_changes"] is (want != p.suffix)
    r = cu.compress(client, [c[p]["id"] for p in srcs])
    jobs = {Path(j["path"]): j for j in r.json()["jobs"]}
    for p in srcs:
        j = jobs[p]
        assert j["status"] == "done", j
        out = Path(j["out_path"])
        assert out.suffix == (".mov" if p.suffix == ".mov" else ".mkv")
        assert out.exists() and (out == p or not p.exists())
        assert cu.streams(out, "video")[0]["codec_name"] == "hevc"
        assert cu.stream_hash(out) == before[p][1] and cu.packets(out) == before[p][2]
    cid = jobs[srcs[0]]["change_id"]
    r = say_so(client, f"/api/v1/history/{cid}/revert")
    assert r.status_code == 200, r.text
    for p in srcs:
        assert p.exists() and sha(p) == before[p][0]
        if p.suffix != ".mov":
            assert not p.with_suffix(".mkv").exists()


def test_webm_vp8_becomes_mkv_vp9_is_skipped(client, lib, compress_media):
    vp8 = compress_media.copy("webm8", lib["movie"] / "W8")
    vp9 = compress_media.copy("webm9", lib["movie"] / "W9")
    digest, h = sha(vp8), cu.stream_hash(vp8)
    cu.preview_off(client)
    cu.scan(client)
    assert cu.cand(client, vp9.name)["reason_code"] == "already"
    j = cu.compress(client, [cu.cand(client, vp8.name)["id"]]).json()["jobs"][0]
    assert j["status"] == "done", j
    out = vp8.with_suffix(".mkv")
    assert out.exists() and not vp8.exists() and cu.stream_hash(out) == h
    assert [s["codec_name"] for s in cu.streams(out, "subtitle")] == ["webvtt"]
    r = say_so(client, f"/api/v1/history/ops/{j['op_id']}/revert")
    assert r.status_code == 200, r.text
    assert sha(vp8) == digest and not out.exists()


def test_av1_opt_in(client, lib, compress_media):
    caps = client.get("/api/v1/compress/capabilities").json()
    if not caps["av1"]["available"]:
        pytest.skip("this ffmpeg has no working AV1 encoder (libsvtav1 / av1_qsv)")
    src = compress_media.copy("mkv2", lib["movie"] / "AV")
    h = cu.stream_hash(src)
    cu.preview_off(client)
    assert client.patch("/api/v1/settings", json={"compress_codec": "av1"}).status_code == 200
    cu.scan(client)
    j = cu.compress(client, [cu.cand(client, src.name)["id"]]).json()["jobs"][0]
    assert j["status"] in ("done", "not_worth_it"), j
    assert j["encoder"] == caps["av1"]["encoder"]
    if j["status"] == "done":
        assert cu.streams(src, "video")[0]["codec_name"] == "av1" and cu.stream_hash(src) == h


def _patched_encode(monkeypatch, change):
    from mediamaster.compress import commands

    real = commands.encode_argv

    def wrapped(*a, **k):
        return change(real(*a, **k))

    monkeypatch.setattr(commands, "encode_argv", wrapped)


def _drop_audio(argv):
    i = argv.index("0:a?")
    return argv[:i - 1] + argv[i + 1:]


def _fewer_frames(argv):
    i = argv.index("-progress")
    return argv[:i] + ["-frames:v", "10"] + argv[i:]


@pytest.mark.parametrize("change,words", [(_drop_audio, "audio or subtitle tracks came out different"),
                                          (_fewer_frames, "number of frames")])
def test_verification_failure_discards_the_part(client, lib, compress_media, monkeypatch, change, words):
    src = compress_media.copy("mkv2", lib["movie"] / "V")
    digest, st0 = sha(src), src.stat()
    _patched_encode(monkeypatch, change)
    cu.preview_off(client)
    cu.scan(client)
    j = cu.compress(client, [cu.cand(client, src.name)["id"]]).json()["jobs"][0]
    assert j["status"] == "failed", j
    assert words in j["error"]
    assert not list(src.parent.glob("*.part"))
    assert sha(src) == digest and src.stat().st_mtime_ns == st0.st_mtime_ns
    cu.scan(client)
    c = cu.cand(client, src.name)
    assert c["state"] == "failed" and c["reason_code"] == "failed_before" and words in c["reason"]


# --- command builders (pure functions) ------------------------------------------------------


X265 = ["-c:v", "libx265", "-preset", "fast", "-crf", "19", "-pix_fmt", "yuv420p10le",
        "-x265-params", "log-level=error"]
HEAD = ["ffmpeg", "-hide_banner", "-nostdin", "-v", "error", "-y"]
# Every frame with its own timestamp, in the input's time base (Jalon's request of
# 2026-11-29T17:35Z; tests/test_compress_quality.py proves what it is for).
TIMING = ["-vsync", "passthrough", "-enc_time_base:v", "-1"]


# A constant-rate source into MP4 / MOV: that rate (ffmpeg 4.4's MOV muxer wrote a bogus last
# duration under passthrough: 1.849 fps instead of 24 measured on the PC).
CFR = ["-vsync", "cfr", "-r", "24/1"]


def _argv(src_ext, out_ext, codec="hevc", va=X265, audio=None, subs=None, rate=None):
    from mediamaster.compress import commands as cm

    return cm.encode_argv("ffmpeg", f"/m/A{src_ext}", f"/m/A{out_ext}.mm-compress.part", src_ext=src_ext,
                          out_ext=out_ext, video_args=va, codec=codec,
                          audio=audio if audio is not None else [{"disposition": {"default": 1}}],
                          subs=subs if subs is not None else [], rate=rate)


def test_video_args_per_encoder():
    from mediamaster.compress import commands as cm

    assert cm.video_args("x265_10", 19) == X265
    assert cm.video_args("x265_8", 21)[-4:] == ["-pix_fmt", "yuv420p", "-x265-params", "log-level=error"]
    assert cm.video_args("qsv10", 20) == ["-c:v", "hevc_qsv", "-preset", "slow", "-global_quality", "20",
                                          "-pix_fmt", "p010le", "-profile:v", "main10"]
    assert cm.video_args("qsv8", 23) == ["-c:v", "hevc_qsv", "-preset", "slow", "-global_quality", "23",
                                         "-pix_fmt", "nv12"]
    assert cm.video_args("qsv10_cqp", 20) == ["-c:v", "hevc_qsv", "-preset", "slow", "-q:v", "20",
                                              "-pix_fmt", "p010le", "-profile:v", "main10"]
    assert cm.video_args("nvenc", 22) == ["-c:v", "hevc_nvenc", "-preset", "p7", "-tune", "hq", "-rc", "vbr",
                                          "-cq", "22", "-b:v", "0", "-spatial-aq", "1", "-temporal-aq", "1",
                                          "-rc-lookahead", "32", "-pix_fmt", "p010le"]
    assert cm.video_args("svt_crf", 24) == ["-c:v", "libsvtav1", "-preset", "6", "-crf", "24",
                                            "-pix_fmt", "yuv420p10le"]
    assert cm.video_args("svt_cqp", 24) == ["-c:v", "libsvtav1", "-preset", "6", "-rc", "cqp", "-qp", "24",
                                            "-pix_fmt", "yuv420p10le"]
    assert cm.video_args("av1_qsv", 24) == ["-c:v", "av1_qsv", "-preset", "slow", "-global_quality", "24",
                                            "-pix_fmt", "p010le"]
    assert cm.quality("libx265", "transparent") == 19 and cm.quality("libx265", "smaller") == 24
    assert cm.quality("hevc_qsv", "balanced") == 23 and cm.quality("hevc_nvenc", "transparent") == 22
    assert cm.quality("libsvtav1", "smaller") == 31 and cm.quality("av1_qsv", "balanced") == 27


def test_svtav1_crf_or_cqp_from_the_encoder_help():
    from mediamaster.compress import probe

    with_crf = "  -crf               <int>        E..V....... Constant Rate Factor value (from 0 to 63)\n"
    without = "  -rc                <int>        E..V....... Bit rate control mode\n  -qp  <int> E..V.......\n"
    assert probe.svt_variant(with_crf) == "svt_crf"
    assert probe.svt_variant(without) == "svt_cqp"


def test_encode_argv_matroska():
    subs = [{"disposition": {"default": 0, "forced": 1}}, {"disposition": {"default": 0}}]
    audio = [{"disposition": {"default": 1, "original": 1}}, {"disposition": {"comment": 1}}]
    assert _argv(".mkv", ".mkv", audio=audio, subs=subs) == HEAD + [
        "-noautorotate", "-i", "/m/A.mkv", "-map", "0:V:0", "-map", "0:a?", "-map", "0:s?", "-map", "0:t?",
        "-map_metadata", "0", "-map_chapters", "0", *X265, *TIMING, "-c:a", "copy", "-c:s", "copy", "-c:t", "copy",
        "-disposition:a:0", "default+original", "-disposition:a:1", "comment",
        "-disposition:s:0", "forced", "-disposition:s:1", "0",
        "-default_mode", "passthrough", "-progress", "pipe:1", "-f", "matroska", "/m/A.mkv.mm-compress.part"]


def test_encode_argv_mp4_mov_and_legacy():
    mp4 = _argv(".mp4", ".mp4")
    assert mp4 == HEAD + [
        "-noautorotate", "-i", "/m/A.mp4", "-map", "0:V:0", "-map", "0:a?", "-map", "0:s?", "-map_metadata", "0",
        "-map_chapters", "0", *X265, *TIMING, "-tag:v", "hvc1", "-c:a", "copy", "-c:s", "copy",
        "-disposition:a:0", "default", "-movflags", "+faststart", "-progress", "pipe:1", "-f", "mp4",
        "/m/A.mp4.mm-compress.part"]
    m4v = _argv(".m4v", ".m4v")
    assert m4v[-2:] == ["mp4", "/m/A.m4v.mm-compress.part"] and "-tag:v" in m4v
    mov = _argv(".mov", ".mov")
    assert mov[-3:] == ["-f", "mov", "/m/A.mov.mm-compress.part"] and "hvc1" in mov
    av1_mp4 = _argv(".mp4", ".mp4", codec="av1", va=["-c:v", "libsvtav1", "-preset", "6", "-crf", "24"])
    assert "-tag:v" not in av1_mp4 and "hvc1" not in av1_mp4
    for ext in (".avi", ".wmv", ".flv", ".webm"):
        a = _argv(ext, ".mkv")
        assert a[6:11] == ["-fflags", "+genpts", "-noautorotate", "-i", f"/m/A{ext}"]
        assert a[-2:] == ["matroska", "/m/A.mkv.mm-compress.part"] and "-default_mode" in a
        assert "-map" in a and a[a.index("0:t?") - 1] == "-map"
    assert "-fflags" not in _argv(".mkv", ".mkv") and "-fflags" not in mp4
    mov24 = _argv(".mov", ".mov", audio=[], rate="24/1")
    assert mov24 == HEAD + [
        "-noautorotate", "-i", "/m/A.mov", "-map", "0:V:0", "-map", "0:a?", "-map", "0:s?", "-map_metadata", "0",
        "-map_chapters", "0", *X265, *CFR, "-tag:v", "hvc1", "-c:a", "copy", "-c:s", "copy",
        "-movflags", "+faststart", "-progress", "pipe:1", "-f", "mov", "/m/A.mov.mm-compress.part"]
    assert _argv(".mp4", ".mp4", rate="24/1") == [*mp4[:mp4.index("-vsync")], *CFR,
                                                  *mp4[mp4.index("-vsync") + len(TIMING):]]
    for src in (".mkv", ".avi"):  # Matroska output keeps passthrough whatever the source's rate
        assert _argv(src, ".mkv", rate="24/1") == _argv(src, ".mkv")


def test_encode_argv_never_maps_everything_or_sets_a_bitrate():
    from mediamaster.compress import commands as cm

    for src, out in ((".mkv", ".mkv"), (".mp4", ".mp4"), (".mov", ".mov"), (".avi", ".mkv")):
        for va in (X265, cm.video_args("svt_crf", 24), cm.video_args("qsv10", 20)):
            a = _argv(src, out, va=va)
            assert all(not (x == "-map" and y == "0") for x, y in zip(a, a[1:]))
            assert not {"-b:v", "-maxrate", "-bufsize", "-b:a", "-minrate"} & set(a)
    nv = _argv(".mkv", ".mkv", va=cm.video_args("nvenc", 22))
    assert nv[nv.index("-b:v") + 1] == "0"  # "no bitrate target", never a target


def test_container_rules():
    from mediamaster.compress import commands as cm

    assert cm.output_ext(".mkv", "h264") == ".mkv"
    assert cm.output_ext(".MP4", "h264") == ".mp4"
    assert cm.output_ext(".avi", "mpeg4") == ".mkv"
    assert cm.output_ext(".webm", "vp8") == ".mkv"
    assert cm.output_ext(".webm", "vp9") is None
    assert cm.output_ext(".ts", "h264") is None


def test_progress_parser():
    from mediamaster.compress import commands as cm

    p = cm.parse_progress("frame=120\nfps=0.00\nout_time_us=5000000\nspeed=2.5x\nprogress=continue\n")
    assert p == {"frame": 120, "fps": 0.0, "out_time": 5.0, "speed": 2.5, "progress": "continue"}
    p = cm.parse_progress("frame=12\nout_time_ms=1500000\nprogress=end\n")
    assert p["out_time"] == 1.5 and p["progress"] == "end"
    assert cm.parse_progress("garbage\n") == {}


def test_test_endpoint_reports_and_writes_nothing(client, lib, compress_media):
    src = compress_media.copy("mkv2", lib["movie"] / "T")
    cu.scan(client)
    before = cu.tree(lib["lib"])
    cid = cu.cand(client, src.name)["id"]
    r = client.post("/api/v1/compress/test?wait=true", json={"candidate_ids": [cid]})
    assert r.status_code == 200, r.text
    res = r.json()["results"]
    assert len(res) == 1 and res[0]["id"] == cid
    t = res[0]["test"]
    assert t["status"] == "done", t
    assert t["fps"] > 0 and isinstance(t["est_saving_pct"], int) and t["est_out_bytes"] > 0
    assert t["vmaf"] is None and t["samples"] == 1 and t["preset"] == "transparent" and t["codec"] == "hevc"
    assert cu.tree(lib["lib"]) == before
    assert cu.cand(client, src.name)["test"]["status"] == "done"
    assert client.post("/api/v1/compress/test", json={"candidate_ids": list(range(1, 22))}).status_code == 422
