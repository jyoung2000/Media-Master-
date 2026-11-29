"""Phase 9, Jalon's request of 2026-11-29T17:35Z: "Ensure compression doesnt lose fps or video
quality." It replaces COMPRESS_PROMPT's 1 % frame tolerance and its "Smaller" preset that
accepted small losses. Re-encoding can't be bit-exact and smaller at once, so the rules are:

1. No frame is dropped or duplicated, the frame rate fields and every frame's timestamp stay
   (variable frame rate included); frames are counted decoded, not as container packets.
2. The picture keeps its format (size, pixel shape, field order, chroma, bit depth, colour
   tags, rotation); what the encoder can't keep is skipped at scan, with the reason.
3. A measured check on every file: SSIM and PSNR, average and worst frame, above thresholds
   chosen by measurement (plan §6.6); a file that fails is `failed` with plain words, its
   .part discarded, the original untouched, not retried until it changes.
4. Every preset meets the same check; Test reports the sample's SSIM and PSNR.

The patched encodes each break one rule; each must end `failed` with its words and the
original untouched. Most server tests share one module-scoped server and one run of jobs
(`batch`) to stay fast on 2 CPUs; the tests that need their own server come first, because
the shared one lives until the end of this module."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

import pytest

import compress_util as cu
import quality_util as qu
from compress_util import sha

# --- pure functions ------------------------------------------------------------------------------


def test_quality_gate_thresholds_and_words():
    from mediamaster.compress import quality

    assert quality.THRESHOLDS == {"ssim": 0.91, "ssim_min": 0.89, "psnr": 35.0, "psnr_min": 33.0}
    ok = {"ssim": 0.93, "ssim_min": 0.91, "psnr": 38.0, "psnr_min": 36.7}
    assert quality.gate(ok) is None
    w = quality.gate(dict(ok, ssim_min=0.8899))
    assert w == ("The picture would change visibly (worst frame SSIM 0.889, needed 0.89); the original was "
                 "left as it was.")
    assert quality.gate(dict(ok, psnr=31.17)) == ("The picture would change visibly (average PSNR 31.1 dB, needed "
                                                  "35 dB); the original was left as it was.")
    m = quality.Measure()
    m.frames, m.ssim_sum, m.ssim_min, m.psnr_min = 2, 1.84, 0.90999, 35.0
    m.mse_sum = 10 ** (-3.7) + 10 ** (-3.5)  # frames at 37 and 35 dB
    s = m.scores()
    assert s["ssim_min"] == 0.9099 and s["passed"] is True and s["frames"] == 2  # shown rounded down
    assert s["psnr"] == 35.88  # the PSNR of the mean error (35.886), below the mean of the dB values (36)
    assert s["needed"] == quality.THRESHOLDS and s["vmaf"] is None
    m.mse_sum = 10 ** (-3.6) + 10 ** (-3.4)  # 36 and 34 dB: 34.886 on average, below 35
    assert m.scores()["passed"] is False and m.scores()["psnr"] == 34.88


def test_picture_format_helpers():
    from mediamaster.compress import picture

    assert [picture.chroma_of(p) for p in ("yuv420p", "yuvj420p", "nv12", "p010le", "yuv422p10le", "yuv444p",
                                           "gbrp", "rgb24", "yuv411p", "gray", "pal8")] == \
        ["4:2:0", "4:2:0", "4:2:0", "4:2:0", "4:2:2", "4:4:4", "4:4:4", "4:4:4", "4:1:1", "gray", None]
    assert [picture.depth_of(p) for p in ("yuv420p", "nv12", "yuv420p10le", "p010le", "yuv420p12le")] == \
        [8, 8, 10, 10, 12]
    assert picture.has_alpha({"pix_fmt": "yuva420p"}) and picture.has_alpha({"tags": {"alpha_mode": "1"}})
    # A VP8 stream says nothing at stream level; its decoder reports BT.601 (what ffmpeg gives the encoder).
    assert picture.colour_of({"color_space": "unknown"}, {"color_space": "bt470bg"})["color_space"] == "bt470bg"
    assert picture.full_range({"pix_fmt": "yuvj420p"}) and not picture.full_range({"pix_fmt": "yuv420p"})
    assert picture.colour_for_compare({"pix_fmt": "yuv420p"})["color_range"] == "tv"
    assert picture.rotation_of({"side_data_list": [{"rotation": -90}]}) == 270
    assert picture.rotation_of({"tags": {"rotate": "90"}}) == 270  # 4.4's tag, same sign as its side data
    assert picture.rate_of("24000/1001") == pytest.approx(23.976, abs=1e-3) and picture.rate_of("0/0") is None
    skip = picture.format_skip
    assert skip({"chroma": "4:2:2", "depth": 8}, 10)[0] == "chroma"
    assert "4:2:2" in skip({"chroma": "4:2:2", "depth": 8}, 10)[1]
    assert skip({"chroma": "4:2:0", "depth": 12}, 10)[0] == "deep"
    assert skip({"chroma": "4:2:0", "depth": 10}, 8)[0] == "eight_bit"
    assert skip({"chroma": "4:2:0", "depth": 10}, None) is None  # encoder not probed yet: the job checks
    assert skip({"chroma": "4:2:0", "depth": 8, "captions": True}, 10)[0] == "captions"
    assert skip({"chroma": "4:2:0", "depth": 8, "alpha": True}, 10)[0] == "alpha"
    assert skip({"chroma": None, "pix_fmt": "pal8"}, 10)[0] == "pix_fmt"


def test_encode_keeps_frames_timing_rotation_and_colour():
    from mediamaster.compress import commands as cm

    va = cm.video_args("x265_10", 19)
    a = cm.encode_argv("ffmpeg", "/m/A.mkv", "/m/A.mkv.mm-compress.part", src_ext=".mkv", out_ext=".mkv",
                       video_args=va, codec="hevc", audio=[], subs=[])
    assert a[a.index("-i") - 1] == "-noautorotate"
    assert a[a.index("-vsync") + 1] == "passthrough" and a[a.index("-enc_time_base:v") + 1] == "-1"
    assert "-fps_mode" not in a and "-r" not in a and "-vf" not in a
    b = cm.encode_argv("ffmpeg", "/m/A.mp4", "/m/A.mp4.mm-compress.part", src_ext=".mp4", out_ext=".mp4",
                       video_args=va, codec="hevc", audio=[], subs=[], timing="fps_mode",
                       colour={"color_primaries": "bt709", "color_transfer": "bt709", "color_space": "weird",
                               "color_range": None}, full=True)
    assert b[b.index("-fps_mode") + 1] == "passthrough" and "-vsync" not in b
    assert b[b.index("-vf") + 1] == "scale=in_range=pc:out_range=pc,format=yuv420p10le"
    assert b[b.index("-color_primaries") + 1] == "bt709" and b[b.index("-color_trc") + 1] == "bt709"
    assert b[b.index("-color_range") + 1] == "pc" and "-colorspace" not in b  # unknown values are not passed
    # A constant-rate source: MP4 / MOV at that rate, in 1/rate; Matroska keeps passthrough.
    for out_ext, fmt in ((".mov", "mov"), (".mp4", "mp4")):
        for timing, opt in (("vsync", "-vsync"), ("fps_mode", "-fps_mode")):
            c = cm.encode_argv("ffmpeg", "/m/A.mov", f"/m/A{out_ext}.part", src_ext=".mov", out_ext=out_ext,
                               video_args=va, codec="hevc", audio=[], subs=[], timing=timing, rate="24/1")
            assert c[c.index(opt):c.index(opt) + 4] == [opt, "cfr", "-r", "24/1"], c
            assert "-enc_time_base:v" not in c and "passthrough" not in c and c[c.index("-f") + 1] == fmt
    d = cm.encode_argv("ffmpeg", "/m/A.mkv", "/m/A.mkv.part", src_ext=".mkv", out_ext=".mkv", video_args=va,
                       codec="hevc", audio=[], subs=[], rate="24/1")
    assert d[d.index("-vsync") + 1] == "passthrough" and "-r" not in d and "cfr" not in d
    # libx265 is told the real average frame rate (a VFR clip's r_frame_rate is the rate every
    # timestamp fits: 120 for 24 + 30 fps, which starved its rate control); never a timestamp change.
    from mediamaster.compress import picture

    assert cm.video_args("x265_10", 19, fps="5760/217")[-1] == "log-level=error:fps=5760/217"
    assert picture.encoder_fps({"avg_frame_rate": "5760/217", "r_frame_rate": "120/1"}) == "5760/217"
    assert picture.encoder_fps({"avg_frame_rate": "0/0", "r_frame_rate": "24/1"}) == "24/1"
    assert picture.encoder_fps({"avg_frame_rate": "0/0"}) is None
    s = cm.sample_argv("ffmpeg", "/m/A.mkv", 1.0, 2.0, va, "/config/compress-test/test-1-0.mkv")
    assert s[-1] == "/config/compress-test/test-1-0.mkv" and "-noautorotate" in s and "passthrough" in s


def test_probe_picks_fps_mode_or_vsync():
    from mediamaster.compress import probe

    def runner(help_text):
        def run(argv, timeout):
            if argv[1:] == ["-version"]:
                return 0, "ffmpeg version 6.1.1\n", ""
            if "-encoders" in argv:
                return 0, " V....D libx265              fake\n", ""
            if "-filters" in argv:
                return 0, "", ""
            if "-h" in argv:
                return 0, help_text, ""
            return 0, "", ""
        return run

    assert probe.run_probe(runner=runner("-fps_mode   set framerate mode\n"), ffmpeg="ffmpeg")["_timing"] == "fps_mode"
    assert probe.run_probe(runner=runner("-vsync   video sync method\n"), ffmpeg="ffmpeg")["_timing"] == "vsync"
    assert probe.timing_of({}) == "vsync" and probe.timing_of(None) == "vsync"
    assert probe.out_depth({"_hevc_variant": "x265_8"}, "hevc") == 8 and probe.out_depth(None, "hevc") is None


def test_migration_0011_adds_the_quality_column(tmp_path):
    import sqlalchemy as sa
    from alembic import command
    from alembic.config import Config

    from mediamaster.db import make_engine

    eng = make_engine(tmp_path / "mm.db")
    cfg = Config()
    cfg.set_main_option("script_location", str(Path(__file__).resolve().parents[1] / "backend" / "mediamaster"
                                               / "migrations"))

    def go(target, down=False):
        with eng.begin() as conn:
            cfg.attributes["connection"] = conn
            (command.downgrade if down else command.upgrade)(cfg, target)

    go("0010")
    with eng.begin() as c:
        c.execute(sa.text("INSERT INTO compress_jobs (kind, candidate_id, path, out_path, status, created_at) "
                          "VALUES ('video', 1, '/m/a.mkv', '/m/a.mkv', 'done', '2026-11-29 10:00:00')"))
    go("head")
    assert "quality" in {c["name"] for c in sa.inspect(eng).get_columns("compress_jobs")}
    with eng.begin() as c:
        assert c.execute(sa.text("SELECT path, quality FROM compress_jobs")).one() == ("/m/a.mkv", None)
    go("0010", down=True)
    assert "quality" not in {c["name"] for c in sa.inspect(eng).get_columns("compress_jobs")}
    with eng.connect() as c:
        assert c.execute(sa.text("SELECT count(*) FROM compress_jobs")).scalar() == 1


# --- tests with their own server (before the shared one) --------------------------------------------


@pytest.fixture(scope="module")
def store(tmp_path_factory):
    return qu.Store(tmp_path_factory.mktemp("quality-fixtures"))


def test_rule2_scan_skips_what_the_encoder_cannot_keep(client, admin, tmp_path, store, monkeypatch):
    """4:2:2 is skipped (the output is 4:2:0); a 10-bit file is skipped when only an 8-bit
    encoder works, and ready when a 10-bit one does."""
    from mediamaster.compress import probe

    lib = cu.library(client, tmp_path)
    ten = store.copy("ten", lib["movie"] / "Ten")
    four22 = store.copy("four22", lib["movie"] / "Studio")
    caps = client.get("/api/v1/compress/capabilities").json()
    assert caps["hevc"]["bit_depth"] == 10  # libx265 10-bit here
    cu.scan(client)
    assert cu.cand(client, ten.name)["state"] == "ready"
    c = cu.cand(client, four22.name)
    assert c["state"] == "skipped" and c["reason_code"] == "chroma", c
    assert c["reason"] == ("This video keeps more colour detail (4:2:2) than the compressed file would (4:2:0), "
                           "so it is left alone.")
    eight = dict(probe.current(), _hevc_variant="x265_8")
    eight["hevc"] = dict(eight["hevc"], rung=6, bit_depth=8)
    monkeypatch.setattr(probe, "_current", eight)
    cu.scan(client)
    c = cu.cand(client, ten.name)
    assert c["state"] == "skipped" and c["reason_code"] == "eight_bit", c
    assert "10-bit" in c["reason"] and "8-bit" in c["reason"]
    r = client.post("/api/v1/compress/jobs", json={"kind": "video", "candidate_ids": [c["id"]]})
    assert r.status_code == 200 and r.json()["preview"] is True, r.text  # preview mode is on
    assert [o["will"] for o in r.json()["ops"]] == ["refused"]  # not offered


# --- the shared run ----------------------------------------------------------------------------------

# name in the library → (fixture, folder, change to the encode or None, preset)
DROP = "select='not(eq(n,60))'"


def _insert(*extra):
    def change(argv):
        i = argv.index("-progress")
        return argv[:i] + list(extra) + argv[i:]
    return change


def _no_passthrough(argv):
    out = []
    skip = False
    for x in argv:
        if skip:
            skip = False
            continue
        if x in ("-vsync", "-fps_mode", "-enc_time_base:v"):
            skip = True
            continue
        out.append(x)
    return out


def _rate25(argv):
    return _insert("-vf", "setpts=N/(25*TB)", "-r", "25")(_no_passthrough(argv))


def _eight_bit(argv):
    return ["yuv420p" if x == "yuv420p10le" else x for x in argv]


def _crf45(argv):
    i = argv.index("-crf")
    return argv[:i + 1] + ["45"] + argv[i + 2:]


CASES = {
    # rule 1
    "drop": ("many", _insert("-vf", DROP)),
    "dup": ("many", _insert("-vf", "loop=loop=1:size=1:start=60")),
    "rate": ("small", _rate25),
    "vfr": ("vfr", None),
    "nvop": ("nvop", None),
    # rule 2
    "scale": ("small", _insert("-vf", "scale=iw/2:ih/2")),
    "tags": ("tagged", _insert("-bsf:v", "hevc_metadata=colour_primaries=2:transfer_characteristics=2:"
                                         "matrix_coefficients=2")),
    "depth": ("ten", _eight_bit),
    "full": ("full", None),
    "rotated": ("rotated", None),
    "four22": ("four22", None),
    # rule 3
    "blur": ("small", _insert("-vf", "boxblur=1:1")),
    "halfup": ("small", _insert("-vf", "scale=iw/2:ih/2,scale=iw*2:ih*2")),
    "crf45": ("small", _crf45),
    # rule 4 (preset smaller)
    "smaller": ("many", None),
}
STANDARD = ("mp4", "mkv", "avi", "wmv", "flv", "mov", "webm8", "mkv2")  # tests/compress_util.py


@dataclass
class Batch:
    files: dict = field(default_factory=dict)  # case → original path
    before: dict = field(default_factory=dict)  # case → (sha256, mtime_ns, packets, frame times)
    jobs: dict = field(default_factory=dict)  # case → job JSON (GET /compress/jobs)
    cands: dict = field(default_factory=dict)  # case → candidate JSON after a rescan
    test: dict = field(default_factory=dict)
    lib_before: dict = field(default_factory=dict)
    lib_after_test: dict = field(default_factory=dict)
    skipped_std: dict = field(default_factory=dict)
    argv: dict = field(default_factory=dict)  # library file name → the encode argv it got


def _static_store_copy(compress_media, name, folder):
    try:
        return compress_media.copy(name, folder)
    except pytest.skip.Exception as exc:  # e.g. no libvpx on the PC
        return str(exc)


@pytest.fixture(scope="module")
def batch(tmp_path_factory, compress_media, store):
    from fastapi.testclient import TestClient

    from mediamaster.auth import login_throttle
    from mediamaster.compress import commands
    from mediamaster.config import get_settings

    tmp = tmp_path_factory.mktemp("quality-batch")
    mp = pytest.MonkeyPatch()
    for k, v in {"MEDIAMASTER_CONFIG_DIR": str(tmp / "config"), "MEDIAMASTER_FRONTEND_DIR": str(tmp / "nofe"),
                 "MEDIAMASTER_WATCH_ENABLED": "false", "MEDIAMASTER_DATASETS_AUTO": "false",
                 "MEDIAMASTER_BROWSE_ROOTS": str(tmp), "MEDIAMASTER_COMPRESS_PROBE_AT_START": "false"}.items():
        mp.setenv(k, v)
    get_settings.cache_clear()
    login_throttle._fails.clear()
    out = Batch()
    try:
        from mediamaster.app import create_app

        with TestClient(create_app()) as c:
            assert c.post("/api/v1/setup", json={"username": "admin", "password": "correct horse"}).status_code == 201
            lib = cu.library(c, tmp)
            for case, (fx, _change) in CASES.items():
                src = compress_media if fx in cu.FIXTURES else store
                out.files[case] = src.copy(fx, lib["movie"] / case, f"{case.title()} ({fx}){src.path(fx).suffix}")
            for name in STANDARD:
                p = _static_store_copy(compress_media, name, lib["tv"] / name)
                if isinstance(p, Path):
                    out.files["std-" + name] = p
                else:
                    out.skipped_std[name] = p
            for case, p in out.files.items():
                out.before[case] = (sha(p), p.stat().st_mtime_ns, cu.packets(p), qu.frame_times(p))
            changes = {out.files[k].name: ch for k, (_fx, ch) in CASES.items() if ch}
            real = commands.encode_argv

            def patched(*a, **k):
                argv = real(*a, **k)
                out.argv[Path(a[1]).name] = argv
                ch = changes.get(Path(a[1]).name)
                return ch(argv) if ch else argv

            mp.setattr(commands, "encode_argv", patched)
            cu.preview_off(c)
            out.lib_before = cu.tree(lib["lib"])
            cu.scan(c)
            listed = {i["name"]: i for i in cu.candidates(c)}
            missing = [p.name for p in out.files.values() if p.name not in listed]
            assert not missing, (missing, sorted(listed), cu.tree(lib["lib"]).keys())
            ids = {case: listed[p.name]["id"] for case, p in out.files.items()}
            # Test (samples) first: it writes nothing in the library.
            r = c.post("/api/v1/compress/test?wait=true", json={"candidate_ids": [ids["tags"]]})
            assert r.status_code == 200, r.text
            out.test = r.json()["results"][0]["test"]
            out.lib_after_test = cu.tree(lib["lib"])
            ready = [i for case, i in ids.items() if case not in ("smaller", "four22")]
            r = cu.compress(c, ready)
            assert r.status_code == 200, r.text
            r = cu.compress(c, [ids["smaller"]], preset="smaller")
            assert r.status_code == 200, r.text
            jobs = c.get("/api/v1/compress/jobs?limit=500").json()["items"]
            by_cand = {j["candidate_id"]: j for j in jobs}
            out.jobs = {case: by_cand.get(i) for case, i in ids.items()}
            cu.scan(c)
            after = {i["name"]: i for i in cu.candidates(c)}  # a finished AVI is a new .mkv row
            out.cands = {case: after.get(p.name) for case, p in out.files.items()}
            yield out
    finally:
        mp.undo()
        get_settings.cache_clear()


def _out(b: Batch, case: str) -> Path:
    return Path(b.jobs[case]["out_path"])


def _failed_untouched(b: Batch, case: str, words: str) -> dict:
    """The job failed with these words, its .part is gone, the original is untouched (sha256,
    mtime), and a rescan does not offer it again until it changes."""
    j = b.jobs[case]
    assert j["status"] == "failed", (case, j)
    assert words in j["error"], (case, j["error"])
    p = b.files[case]
    assert sha(p) == b.before[case][0] and p.stat().st_mtime_ns == b.before[case][1], case
    assert not list(p.parent.glob("*.part")) and sorted(x.name for x in p.parent.iterdir()) == [p.name]
    c = b.cands[case]
    assert c["state"] == "failed" and c["reason_code"] == "failed_before" and words in c["reason"], c
    assert j["original"] is None and j["op_id"] is None
    return j


def test_rule1_a_dropped_frame_fails(batch):
    _failed_untouched(batch, "drop", "The new file has a different number of frames (119 instead of 120).")


def test_rule1_a_duplicated_frame_fails(batch):
    _failed_untouched(batch, "dup", "The new file has a different number of frames (121 instead of 120).")


def test_rule1_a_changed_frame_rate_fails(batch):
    _failed_untouched(batch, "rate", "The frame rate would change (25 fps instead of 24 fps).")


def test_rule1_variable_frame_rate_keeps_every_timestamp(batch):
    j = batch.jobs["vfr"]
    assert j["status"] == "done", j
    times = batch.before["vfr"][3]
    assert len(times) == 48 and times[-1] == pytest.approx(1 + 23 / 30, abs=1e-3)  # 24 at 24 fps, 24 at 30 fps
    assert times[25] - times[24] == pytest.approx(1 / 30, abs=1e-3) and times[1] == pytest.approx(1 / 24, abs=1e-3)
    after = qu.frame_times(_out(batch, "vfr"))
    assert len(after) == 48 and max(abs(x - y) for x, y in zip(times, after)) < 0.001
    # The encoder was told the real average rate, so the picture is as good as at a constant rate.
    assert j["quality"]["psnr"] > 37 and j["quality"]["ssim"] > 0.92, j["quality"]
    assert qu.probe_video(_out(batch, "vfr"))["codec_name"] == "hevc"


def test_rule1_counts_decoded_frames_not_packets(batch):
    """An AVI with an N-VOP placeholder: 49 packets, 48 pictures. The old packet count failed it."""
    assert batch.before["nvop"][2] == 49 and len(batch.before["nvop"][3]) == 48
    j = batch.jobs["nvop"]
    assert j["status"] == "done", j
    out = _out(batch, "nvop")
    assert out.suffix == ".mkv" and qu.decoded_frames(out) == 48 and j["quality"]["frames"] == 48
    after = qu.frame_times(out)
    assert max(abs(x - y) for x, y in zip(batch.before["nvop"][3], after)) < 0.001  # the gap stays a gap


def test_rule2_a_scaled_picture_fails(batch):
    _failed_untouched(batch, "scale", "The picture size would change (80x60 instead of 160x120).")


def test_rule2_dropped_colour_tags_fail(batch):
    _failed_untouched(batch, "tags", "The colour information would change (primaries: none instead of bt709).")


def test_rule2_ten_bit_made_eight_bit_fails(batch):
    _failed_untouched(batch, "depth", "The colour depth would drop (8-bit instead of 10-bit).")


def test_rule2_full_range_rotation_and_colour_tags_are_kept(batch):
    full, rot = batch.jobs["full"], batch.jobs["rotated"]
    assert full["status"] == "done" and rot["status"] == "done", (full, rot)
    v = qu.probe_video(_out(batch, "full"))
    assert v["color_range"] == "pc" and v["pix_fmt"] == "yuv420p10le"
    v = qu.probe_video(_out(batch, "rotated"))
    assert (v["width"], v["height"]) == (320, 240) and qu.rotation(_out(batch, "rotated")) == 90
    assert batch.cands["four22"]["state"] == "skipped" and batch.cands["four22"]["reason_code"] == "chroma"
    assert batch.jobs["four22"] is None  # never queued


@pytest.mark.parametrize("case", ["blur", "halfup", "crf45"])
def test_rule3_a_visibly_changed_picture_fails_the_measured_check(batch, case):
    j = _failed_untouched(batch, case, "The picture would change visibly (")
    assert j["error"].endswith("; the original was left as it was.") and "needed" in j["error"]
    q = j["quality"]
    assert q and q["passed"] is False and q["frames"] == 48
    assert q["psnr"] < q["needed"]["psnr"] and q["psnr_min"] < q["needed"]["psnr_min"]


def test_rule3_transparent_passes_on_every_fixture(batch):
    from mediamaster.compress import quality

    done = [k for k in batch.files if k.startswith("std-")] + ["vfr", "nvop", "full", "rotated"]
    assert len(done) >= 11, batch.skipped_std
    for case in done:
        j = batch.jobs[case]
        assert j["status"] == "done" and j["preset"] == "transparent", (case, j)
        q = j["quality"]
        assert set(q) == {"ssim", "ssim_min", "psnr", "psnr_min", "vmaf", "vmaf_min", "frames", "passed",
                          "needed"}, q
        assert q["passed"] is True and q["needed"] == quality.THRESHOLDS
        for k in ("ssim", "ssim_min", "psnr", "psnr_min"):
            assert q[k] >= q["needed"][k], (case, q)
        assert q["frames"] == len(batch.before[case][3])


def test_rule1_constant_rate_into_mp4_mov_passthrough_otherwise(batch):
    """MP4 / MOV output of a constant-rate source: `cfr -r <its rate>` (ffmpeg 4.4's MOV muxer
    wrote a bogus last duration under passthrough); a variable-rate source and every Matroska
    output: passthrough in the input's time base. Rule 3's run proves both kept every frame."""
    seen = set()
    for case, p in batch.files.items():
        a = batch.argv.get(p.name)
        if a is None:
            continue
        opt = "-fps_mode" if "-fps_mode" in a else "-vsync"
        out = a[a.index("-f") + 1] if "-f" in a else None
        if out in ("mp4", "mov") and case != "vfr":
            assert a[a.index(opt) + 1:a.index(opt) + 4] == ["cfr", "-r", "24/1"], (case, a)
            assert "-enc_time_base:v" not in a and "passthrough" not in a[a.index(opt):a.index("-progress")]
            seen.add(out)
        else:
            assert a[a.index(opt) + 1] == "passthrough" and a[a.index("-enc_time_base:v") + 1] == "-1", (case, a)
            assert "-r" not in a, (case, a)
            seen.add("vfr" if case == "vfr" else out)
    assert {"mov", "mp4", "matroska", "vfr"} <= seen, seen


def test_constant_rate_and_steady_timestamps():
    from mediamaster.compress import commands as cm
    from mediamaster.compress import picture

    assert picture.constant_rate({"r_frame_rate": "24/1", "avg_frame_rate": "48/2"}) == "24/1"
    assert picture.constant_rate({"r_frame_rate": "24000/1001", "avg_frame_rate": "24000/1001"}) == "24000/1001"
    assert picture.constant_rate({"r_frame_rate": "30/1", "avg_frame_rate": "1440/53"}) is None  # the VFR clip
    assert picture.constant_rate({"r_frame_rate": "24/1", "avg_frame_rate": "0/0"}) is None
    assert picture.constant_rate({"r_frame_rate": "24/1"}) is None and picture.constant_rate(None) is None
    # B-frames come in decode order; presentation order is what counts.
    assert picture.steady("0\n1024\n512\n1536\n", "1/12288", "24/1")
    assert not picture.steady("0\n512\n1536\n", "1/12288", "24/1")  # a frame missing
    assert not picture.steady("0\n512\n768\n", "1/12288", "24/1")  # one at 48 fps
    assert not picture.steady("0\nN/A\n1024\n", "1/12288", "24/1")
    assert not picture.steady("0\n", "1/12288", "24/1") and not picture.steady("0\n512\n", None, "24/1")
    assert cm.packet_pts_argv("ffprobe", "/m/A.mov") == [
        "ffprobe", "-v", "error", "-select_streams", "V:0", "-show_entries", "packet=pts", "-of", "csv=p=0",
        "/m/A.mov"]
    assert [cm.constant_rate_output(e) for e in (".mp4", ".M4V", ".mov", ".mkv")] == [True, True, True, False]


def test_rule4_every_preset_meets_the_same_check(batch):
    from mediamaster.compress import quality

    j = batch.jobs["smaller"]
    assert j["preset"] == "smaller" and j["quality"]["needed"] == quality.THRESHOLDS, j
    if j["status"] == "done":
        assert j["quality"]["passed"] is True
    else:  # measured here: 34.1 dB average on this noisy 160x120 clip, below 35 dB
        _failed_untouched(batch, "smaller", "The picture would change visibly (")


def test_rule4_test_reports_the_samples_ssim_and_psnr(batch):
    from mediamaster.compress import quality

    t = batch.test
    assert t["status"] == "done", t
    q = t["quality"]
    # One sample of min(20 s, duration / 3) from 0 on a 2 s clip: about 16 frames.
    assert 10 <= q["frames"] <= 20 and q["needed"] == quality.THRESHOLDS and isinstance(q["passed"], bool)
    assert t["samples"] == 1 and t["sample_seconds"] == pytest.approx(0.7, abs=0.05)
    assert 0.9 < q["ssim"] <= 1 and 30 < q["psnr"] <= 100 and q["ssim_min"] <= q["ssim"]
    assert t["vmaf"] is None and q["vmaf"] is None  # no libvmaf here
    assert batch.lib_after_test == batch.lib_before  # nothing written in the library


def test_rule1_to_3_words_reach_the_jobs_list(batch):
    """GET /compress/jobs carries the scores (null where no comparison ran)."""
    assert batch.jobs["scale"]["quality"] is None  # failed before the comparison
    assert batch.jobs["drop"]["quality"] is None  # frames no longer line up: no picture scores
    assert all(re.search(r"\d", batch.jobs[c]["error"]) for c in ("drop", "dup", "rate", "scale", "depth"))
    assert json.dumps(batch.jobs["blur"]["quality"], allow_nan=False)  # plain JSON (no inf / nan)
