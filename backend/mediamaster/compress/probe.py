"""ffmpeg feature detection and the encoder ladder (plan §1.5, §6.1).

Which encoders are compiled in comes from `ffmpeg -encoders`; each remaining rung is tried
with a real 1-second encode of a test pattern, and the first that exits 0 wins. ffmpeg's
error text is never used to decide anything (it goes to the log only). The result is cached
in the process (keyed by the ffmpeg path and its version line, so the test suite probes
once) and saved in the setting `compress_capabilities` so a restart knows it.
"""

from __future__ import annotations

import importlib.util
import logging
import re
import shutil
import subprocess
import threading
from collections.abc import Callable
from datetime import UTC, datetime

from mediamaster.compress import commands
from mediamaster.config import get_settings

log = logging.getLogger(__name__)

Runner = Callable[[list[str], float], tuple[int, str, str]]

# (rung, encoder, label, variants tried in order, bit depth per variant)
HEVC_LADDER = (
    (1, "hevc_qsv", "Intel Quick Sync, 10-bit", ("qsv10",)),
    (2, "hevc_qsv", "Intel Quick Sync, 8-bit", ("qsv8",)),
    (3, "hevc_qsv", "Intel Quick Sync, constant quality", ("qsv10_cqp", "qsv8_cqp")),
    (4, "hevc_nvenc", "NVIDIA, 10-bit", ("nvenc",)),
    (5, "libx265", "Processor (libx265), 10-bit", ("x265_10",)),
    (6, "libx265", "Processor (libx265), 8-bit", ("x265_8",)),
)
HEVC_LABEL = {"hevc_qsv": "Intel Quick Sync", "hevc_nvenc": "NVIDIA", "libx265": "Processor (libx265)"}
AV1_LABEL = {"av1_qsv": "Intel Quick Sync (AV1)", "libsvtav1": "Processor (SVT-AV1)"}

NOT_BUILT = "Not in this ffmpeg build."
NOT_HERE = "Not available on this machine."
NOT_TRIED = "Not tried: an encoder higher in the list works."
NO_FFMPEG = "ffmpeg was not found, so video can't be compressed."
NO_ENCODER = ("No working HEVC encoder was found in this ffmpeg, so video can't be compressed. "
              "Images still can.")
NO_ENCODER_409 = ("No working HEVC encoder was found in this ffmpeg, so video can't be compressed. "
                  "Check ffmpeg, then press Re-detect.")
CPU_WORDS = ("CPU mode: slow. No supported graphics hardware was found, so video is encoded on "
             "the processor.")
EIGHT_BIT = " This ffmpeg can only make 8-bit HEVC."
PROBE_TIMEOUT = 30.0

_lock = threading.Lock()  # one probe at a time
_cache: dict[tuple, dict] = {}
_current: dict | None = None
_probing = False


def _default_run(argv: list[str], timeout: float) -> tuple[int, str, str]:
    from mediamaster.media import _low_priority

    try:
        cp = subprocess.run(argv, capture_output=True, timeout=timeout, preexec_fn=_low_priority,
                            check=False, text=True, errors="replace")
    except subprocess.TimeoutExpired:
        return 124, "", "timed out"
    except OSError as exc:
        return 127, "", str(exc)
    return cp.returncode, cp.stdout or "", cp.stderr or ""


def _names(listing: str) -> set[str]:
    """Names from `ffmpeg -encoders` / `-filters` (flags column, then the name)."""
    out = set()
    for line in listing.splitlines():
        parts = line.split()
        if len(parts) >= 2 and re.fullmatch(r"[A-Z.|]{3,8}", parts[0]):
            out.add(parts[1])
    return out


def _version(line: str) -> str | None:
    m = re.search(r"version\s+n?(\d+(?:\.\d+)+)", line)
    if m:
        return m.group(1)
    m = re.search(r"version\s+(\S+)", line)
    return m.group(1) if m else None


def svt_variant(help_text: str) -> str:
    """libsvtav1 takes -crf from ffmpeg 5.1 on; before that, -rc cqp -qp (plan §6.4)."""
    return "svt_crf" if re.search(r"^\s*-crf\b", help_text, re.M) else "svt_cqp"


def _images() -> dict:
    pil = importlib.util.find_spec("PIL") is not None
    return {"png": pil and importlib.util.find_spec("oxipng") is not None,
            "jpeg": pil and importlib.util.find_spec("mozjpeg_lossless_optimization") is not None}


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _empty(found: bool, version: str | None, words: str) -> dict:
    return {"state": "ready", "probed_at": _now(), "ffmpeg": {"found": found, "version": version},
            "hevc": {"available": False, "encoder": None, "rung": None, "bit_depth": None,
                     "hardware": False, "cpu_mode": False, "label": None},
            "av1": {"available": False, "encoder": None, "label": None},
            "vmaf": False, "images": _images(), "words": words, "ladder": [],
            "_hevc_variant": None, "_av1_variant": None, "_timing": "vsync"}


def encoder_args(variant: str, q: int, fps: str | None = None) -> list[str]:
    """Probe, Test and full encodes must all exercise the same encoder options."""
    return commands.video_args(variant, q, fps, fast=get_settings().compress_speed == "fast")


def run_probe(runner: Runner | None = None, ffmpeg: str | None = "") -> dict:
    """Probe now (no cache). `ffmpeg=""` means: find it on PATH."""
    if ffmpeg == "":
        ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return _empty(False, None, NO_FFMPEG)
    run = runner or _default_run
    rc, out, _err = run([ffmpeg, "-version"], 10)
    first = (out.splitlines() or [""])[0]
    if rc != 0:
        return _empty(False, None, NO_FFMPEG)
    version = _version(first)
    _rc, enc_out, _ = run([ffmpeg, "-hide_banner", "-encoders"], 15)
    compiled = _names(enc_out)
    _rc, filt_out, _ = run([ffmpeg, "-hide_banner", "-filters"], 15)
    vmaf = "libvmaf" in _names(filt_out)
    res = _empty(True, version, NO_ENCODER)
    res["vmaf"] = vmaf
    # Passthrough frame timing: -fps_mode where this ffmpeg has it (5.1 and later; 6.1 calls
    # -vsync deprecated), else -vsync (4.4). Decided from the option list, never from errors.
    _rc, help_out, _ = run([ffmpeg, "-hide_banner", "-h", "long"], 15)
    res["_timing"] = "fps_mode" if re.search(r"^-fps_mode\b", help_out or "", re.M) else "vsync"

    def tries(variant: str) -> bool:
        enc = commands.VARIANTS[variant][0]
        q = commands.quality(enc, "transparent")
        rc, _o, err = run(commands.probe_encode_argv(ffmpeg, encoder_args(variant, q)), PROBE_TIMEOUT)
        if rc != 0:
            log.info("compress probe: %s failed (exit %s): %s", variant, rc, (err or "")[-400:].strip())
        return rc == 0

    ladder = []
    won = None
    for rung, enc, label, variants in HEVC_LADDER:
        row = {"rung": rung, "encoder": enc, "label": label, "ok": False, "reason": None}
        if won is not None:
            row["ok"], row["reason"] = None, NOT_TRIED
        elif enc not in compiled:
            row["reason"] = NOT_BUILT
        else:
            for v in variants:
                if tries(v):
                    won = (rung, enc, v)
                    row["ok"] = True
                    break
            else:
                row["reason"] = NOT_HERE
        ladder.append(row)
    res["ladder"] = ladder
    if won is not None:
        rung, enc, v = won
        depth = commands.VARIANTS[v][2]
        cpu = enc == "libx265"
        res["hevc"] = {"available": True, "encoder": enc, "rung": rung, "bit_depth": depth,
                       "hardware": not cpu, "cpu_mode": cpu, "label": HEVC_LABEL[enc]}
        res["_hevc_variant"] = v
        if enc == "hevc_qsv":
            res["words"] = "Intel Quick Sync (hardware, fast)."
        elif enc == "hevc_nvenc":
            res["words"] = "NVIDIA (hardware, fast)."
        else:
            res["words"] = CPU_WORDS + (EIGHT_BIT if depth == 8 else "")
    # AV1 (opt-in): reported as available, used only when compress_codec is av1.
    for enc in ("av1_qsv", "libsvtav1"):
        if enc not in compiled:
            continue
        v = "av1_qsv"
        if enc == "libsvtav1":
            _rc, help_out, _ = run([ffmpeg, "-hide_banner", "-h", "encoder=libsvtav1"], 15)
            v = svt_variant(help_out)
        if tries(v):
            res["av1"] = {"available": True, "encoder": enc, "label": AV1_LABEL[enc]}
            res["_av1_variant"] = v
            break
    return res


def public(caps: dict | None, state: str | None = None) -> dict:
    """The API shape (plan §5.1): internal keys left out."""
    if caps is None:
        caps = _empty(bool(shutil.which("ffmpeg")), None, "")
        caps["probed_at"] = None
        caps["state"] = state or "unknown"
        return {k: v for k, v in caps.items() if not k.startswith("_")}
    out = {k: v for k, v in caps.items() if not k.startswith("_")}
    out["images"] = _images()
    if state:
        out["state"] = state
    return out


def _key(ffmpeg: str | None) -> tuple:
    if not ffmpeg:
        return (None, None)
    rc, out, _ = _default_run([ffmpeg, "-version"], 10)
    return (ffmpeg, (out.splitlines() or [""])[0] if rc == 0 else None)


def _matches_speed(caps: dict | None) -> bool:
    # Older saved probes use only the FFmpeg path and version as a key.
    key = caps.get("_key") if isinstance(caps, dict) else None
    return isinstance(key, (tuple, list)) and len(key) == 3 and key[2] == get_settings().compress_speed


def state() -> str:
    if _probing:
        return "probing"
    return "ready" if current() is not None else "unknown"


def current() -> dict | None:
    return _current if _matches_speed(_current) else None


def capabilities(db=None, *, force: bool = False) -> dict:
    """The probe result: cached in the process, else the saved one (same ffmpeg), else probe
    now. `force` probes again (Re-detect)."""
    global _current, _probing
    with _lock:
        speed = get_settings().compress_speed
        if not force and _matches_speed(_current):
            return _current
        ffmpeg = shutil.which("ffmpeg")
        key = (*_key(ffmpeg), speed)
        if not force:
            if key in _cache:
                _current = _cache[key]
                return _current
            saved = None
            if db is not None:
                from mediamaster.settings_store import get_setting

                saved = get_setting(db, "compress_capabilities")
            if isinstance(saved, dict) and saved.get("_key") == list(key):
                _current = _cache[key] = saved
                return _current
        _probing = True
        try:
            from mediamaster.events import bus

            bus.publish("compress", {"type": "capabilities", "state": "probing"})
            from mediamaster.activity.probe import run_sync_probe

            # shown as a probe job when the encoder check runs past two seconds (plan §3.8, probe)
            res = run_sync_probe("Checking the encoders", lambda: run_probe(ffmpeg=ffmpeg))
            res["_key"] = list(key)
        finally:
            _probing = False
        _cache[key] = _current = res
        if db is not None:
            from mediamaster.settings_store import set_setting

            set_setting(db, "compress_capabilities", res)
            db.commit()
        bus.publish("compress", {"type": "capabilities", "state": "ready"})
        log.info("compress probe: hevc=%s av1=%s vmaf=%s", res["hevc"]["encoder"], res["av1"]["encoder"],
                 res["vmaf"])
        return res


def saved_or_none(db) -> dict | None:
    """Do not advertise encoder results from a different effort setting."""
    caps = current()
    if caps is not None or db is None:
        return caps
    from mediamaster.settings_store import get_setting

    saved = get_setting(db, "compress_capabilities")
    return saved if _matches_speed(saved) else None


def timing_of(caps: dict | None) -> str:
    """"fps_mode" or "vsync" (a result saved before this was probed: -vsync, which every
    version from 4.4 to 7 accepts)."""
    return "fps_mode" if (caps or {}).get("_timing") == "fps_mode" else "vsync"


def out_depth(caps: dict | None, codec: str) -> int | None:
    """Bit depth of the encoder a job of this codec would use; None before a probe."""
    v = (caps or {}).get("_av1_variant" if codec == "av1" else "_hevc_variant")
    return commands.VARIANTS[v][2] if v in commands.VARIANTS else None


def video_variant(caps: dict, codec: str) -> tuple[str, str] | None:
    """(variant, encoder) for an encode of this codec, or None when there is none."""
    if codec == "av1":
        v = caps.get("_av1_variant")
        return (v, caps["av1"]["encoder"]) if v and caps["av1"]["available"] else None
    v = caps.get("_hevc_variant")
    return (v, caps["hevc"]["encoder"]) if v and caps["hevc"]["available"] else None
