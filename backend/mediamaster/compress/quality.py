"""The measured picture check (plan §6.6, SPEC §18; Jalon's request of 2026-11-29T17:35Z).

One ffmpeg run decodes the original and the new file once each and, frame by frame:
- writes every frame's timestamp of each file to its own pipe (frame count and timing),
- compares frame n of the new file with frame n of the original with the `ssim` and `psnr`
  filters (both in ffmpeg 4.4), and with `libvmaf` when this ffmpeg has it, and prints the
  per-frame scores on stdout (the `metadata` filter).
Nothing is written next to the media: the scores come through pipes, and VMAF's log (only
with libvmaf) goes to the config folder and is removed through the executor afterwards.
Only aggregates are kept in memory (sums, minimums, and the timestamps as int64 arrays).

The gate: the average and the worst single frame must both clear the thresholds below. They
were chosen by measurement on the generated fixtures (plan §6.6): every Transparent encode,
the noisy ones included, scored at least SSIM 0.9258 average / 0.9090 worst and PSNR
36.74 dB / 34.95 dB; every clearly degraded encode (CRF 35 and 45, half size and back, a
blur) scored at most PSNR 31.80 dB / 30.70 dB. VMAF is measured and reported when present
but does not decide: no machine here has libvmaf, so no VMAF threshold could be measured."""

from __future__ import annotations

import math
import os
import re
import subprocess
import threading
import time
from array import array
from collections.abc import Callable

THRESHOLDS = {"ssim": 0.91, "ssim_min": 0.89, "psnr": 35.0, "psnr_min": 33.0}
LABELS = {"ssim": "average SSIM", "ssim_min": "worst frame SSIM", "psnr": "average PSNR",
          "psnr_min": "worst frame PSNR"}
PSNR_SAME = 100.0  # a frame identical to the original (ffmpeg says "inf")
_SAFE_PATH = re.compile(r"^[A-Za-z0-9/_.\-]+$")  # VMAF log paths go into a filter graph unescaped

Register = Callable[[subprocess.Popen | None], None]


class Measure:
    """Running totals of one or more comparisons (the Test adds up its samples)."""

    def __init__(self) -> None:
        self.frames = 0
        self.ssim_sum = 0.0
        self.ssim_min = math.inf
        self.mse_sum = 0.0  # Σ 10^(-psnr/10): the average PSNR is that of the mean error
        self.psnr_min = math.inf
        self.vmaf_sum = 0.0
        self.vmaf_min = math.inf
        self.vmaf_n = 0
        self.src_pts = array("q")  # microseconds, every decoded frame of the original
        self.out_pts = array("q")
        self.no_pts = False
        self.ok = False
        self.stopped = False  # terminated from outside (Cancel, a stop), not failed

    def add(self, other: Measure) -> None:
        self.frames += other.frames
        self.ssim_sum += other.ssim_sum
        self.ssim_min = min(self.ssim_min, other.ssim_min)
        self.mse_sum += other.mse_sum
        self.psnr_min = min(self.psnr_min, other.psnr_min)
        self.vmaf_sum += other.vmaf_sum
        self.vmaf_min = min(self.vmaf_min, other.vmaf_min)
        self.vmaf_n += other.vmaf_n

    def scores(self) -> dict:
        """The API shape (plan §5.7 `quality`). Shown values are rounded down, so a score that
        failed never reads as the threshold."""
        if not self.frames:
            return {"ssim": None, "ssim_min": None, "psnr": None, "psnr_min": None, "vmaf": None,
                    "vmaf_min": None, "frames": 0, "passed": False, "needed": dict(THRESHOLDS)}
        raw = self.raw()
        out = {"ssim": _down(raw["ssim"], 4), "ssim_min": _down(raw["ssim_min"], 4),
               "psnr": _down(raw["psnr"], 2), "psnr_min": _down(raw["psnr_min"], 2),
               "vmaf": _down(self.vmaf_sum / self.vmaf_n, 2) if self.vmaf_n else None,
               "vmaf_min": _down(self.vmaf_min, 2) if self.vmaf_n else None,
               "frames": self.frames, "passed": gate(raw) is None, "needed": dict(THRESHOLDS)}
        return out

    def raw(self) -> dict:
        psnr = PSNR_SAME if self.mse_sum <= 0 else min(PSNR_SAME, -10 * math.log10(self.mse_sum / self.frames))
        return {"ssim": self.ssim_sum / self.frames, "ssim_min": self.ssim_min, "psnr": psnr,
                "psnr_min": min(PSNR_SAME, self.psnr_min)}


def _down(v: float, places: int) -> float:
    f = 10 ** places
    return math.floor(v * f) / f


def _shown(key: str, v: float) -> str:
    if key.startswith("ssim"):
        return f"{_down(v, 3):.3f}"
    return f"{_down(v, 1):.1f} dB"


def _needed(key: str) -> str:
    v = THRESHOLDS[key]
    return f"{v:g}" if key.startswith("ssim") else f"{v:g} dB"


def gate(raw: dict) -> str | None:
    """None when every score clears its threshold, else the plain words for the first that
    does not."""
    for key in ("ssim", "ssim_min", "psnr", "psnr_min"):
        if raw[key] < THRESHOLDS[key]:
            return (f"The picture would change visibly ({LABELS[key]} {_shown(key, raw[key])}, needed "
                    f"{_needed(key)}); the original was left as it was.")
    return None


def graph(fd_src: int, fd_out: int, fmt: str, rng: str, vmaf_log: str | None = None) -> str:
    """Both pictures in the same pixel format and range (the range is passed explicitly, so a
    level change is measured instead of hidden by a conversion), each split into a timestamp
    branch (settb=AVTB: microseconds, printed to its own pipe) and the comparison branches,
    where frame n meets frame n (setpts=N) whatever the containers' time bases."""
    conv = f"scale=in_range={rng}:out_range={rng},format={fmt}"
    n_src, n_out = (4, 3) if vmaf_log else (3, 2)
    g = [f"[0:V:0]{conv},split={n_src}" + "".join(f"[s{i}]" for i in range(n_src)),
         f"[1:V:0]{conv},split={n_out}" + "".join(f"[o{i}]" for i in range(n_out)),
         f"[s0]settb=AVTB,metadata=mode=add:key=mm:value=1,metadata=mode=print:file=/dev/fd/{fd_src},nullsink",
         f"[o0]settb=AVTB,metadata=mode=add:key=mm:value=1,metadata=mode=print:file=/dev/fd/{fd_out},nullsink",
         "[s1]settb=AVTB,setpts=N[ra]", "[s2]settb=AVTB,setpts=N[rb]", "[o1]settb=AVTB,setpts=N[da]",
         "[da][ra]ssim[x]", "[x][rb]psnr[y]", "[y]metadata=mode=print:file=-[out]"]
    if vmaf_log:
        g += ["[s3]settb=AVTB,setpts=N[rv]", "[o2]settb=AVTB,setpts=N[dv]",
              f"[dv][rv]libvmaf=log_fmt=json:log_path={vmaf_log},nullsink"]
    return ";".join(g)


def compare_argv(ffmpeg: str, src: str, out: str, *, fd_src: int, fd_out: int, fmt: str, rng: str,
                 src_input: list[str] | None = None, out_input: list[str] | None = None,
                 vmaf_log: str | None = None) -> list[str]:
    return [ffmpeg, "-hide_banner", "-nostdin", "-v", "error", *(src_input or []), "-noautorotate", "-i", src,
            *(out_input or []), "-noautorotate", "-i", out,
            "-filter_complex", graph(fd_src, fd_out, fmt, rng, vmaf_log), "-map", "[out]", "-f", "null", "-"]


def _read_pts(fd: int, into: array, flag: list) -> None:
    with os.fdopen(fd, "r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if not line.startswith("frame:"):
                continue
            m = re.search(r"\bpts:(\S+)", line)
            try:
                into.append(int(m.group(1)) if m else 0)
            except ValueError:  # NOPTS
                flag.append(True)
                into.append(0)


def _vmaf_frames(path: str) -> list[float]:
    import json

    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return []
    out = []
    for f in data.get("frames") or []:
        v = (f.get("metrics") or {}).get("vmaf")
        if isinstance(v, (int, float)):
            out.append(float(v))
    return out


def measure(ffmpeg: str, src: str, out: str, *, fmt: str, rng: str, src_input: list[str] | None = None,
            out_input: list[str] | None = None, vmaf_log: str | None = None, timeout: float = 3600,
            register: Register | None = None) -> Measure:
    """Run the comparison. `ok` is False when ffmpeg failed, timed out or was stopped (the
    caller then fails the job: a result that cannot be shown to be right is not kept). With
    `vmaf_log`, a run that fails is tried once more without VMAF (libvmaf's model files may be
    missing); the scores then carry no VMAF."""
    if vmaf_log and not _SAFE_PATH.match(vmaf_log):
        vmaf_log = None
    m = _measure_once(ffmpeg, src, out, fmt=fmt, rng=rng, src_input=src_input, out_input=out_input,
                      vmaf_log=vmaf_log, timeout=timeout, register=register)
    if not m.ok and vmaf_log and m.frames == 0 and not m.stopped:
        m = _measure_once(ffmpeg, src, out, fmt=fmt, rng=rng, src_input=src_input, out_input=out_input,
                          vmaf_log=None, timeout=timeout, register=register)
    return m


def _measure_once(ffmpeg, src, out, *, fmt, rng, src_input, out_input, vmaf_log, timeout, register) -> Measure:
    from mediamaster.media import _low_priority

    m = Measure()
    ra, wa = os.pipe()
    rb, wb = os.pipe()
    argv = compare_argv(ffmpeg, src, out, fd_src=wa, fd_out=wb, fmt=fmt, rng=rng, src_input=src_input,
                        out_input=out_input, vmaf_log=vmaf_log)
    try:
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                pass_fds=(wa, wb), preexec_fn=_low_priority)
    except OSError:
        for fd in (ra, wa, rb, wb):
            os.close(fd)
        return m
    os.close(wa)
    os.close(wb)
    if register:
        register(proc)
    flags: list = []
    err = bytearray()

    def drain_stderr() -> None:
        with proc.stderr as stderr:
            err.extend(stderr.read()[-4096:])

    readers = [threading.Thread(target=_read_pts, args=(ra, m.src_pts, flags), daemon=True),
               threading.Thread(target=_read_pts, args=(rb, m.out_pts, flags), daemon=True),
               threading.Thread(target=drain_stderr, daemon=True)]
    for t in readers:
        t.start()
    killer = threading.Timer(timeout, lambda: proc.poll() is None and proc.kill())
    killer.start()
    t0 = time.monotonic()
    try:
        for raw in proc.stdout:
            if raw.startswith(b"lavfi.ssim.All="):
                v = float(raw[15:])
                m.ssim_sum += v
                m.ssim_min = min(m.ssim_min, v)
                m.frames += 1
            elif raw.startswith(b"lavfi.psnr.psnr_avg="):
                text = raw[20:].strip()
                v = math.inf if text in (b"inf", b"nan") else float(text)
                m.psnr_min = min(m.psnr_min, v)
                if v != math.inf:
                    m.mse_sum += 10 ** (-v / 10)
    except ValueError:
        proc.kill()
    finally:
        proc.stdout.close()
        rc = proc.wait()
        killer.cancel()
        for t in readers:
            t.join(timeout=10)
        if register:
            register(None)
    m.no_pts = bool(flags)
    m.stopped = rc < 0 and time.monotonic() - t0 < timeout  # terminated by Cancel or a stop
    m.ok = rc == 0 and m.frames > 0
    if not m.ok:
        import logging

        logging.getLogger(__name__).warning("compress: comparison failed (exit %s): %s", rc,
                                            err.decode("utf-8", "replace")[-600:])
    if vmaf_log:
        vals = _vmaf_frames(vmaf_log)
        if vals:
            m.vmaf_sum, m.vmaf_min, m.vmaf_n = sum(vals), min(vals), len(vals)
    return m
