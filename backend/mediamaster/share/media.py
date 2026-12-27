"""ffprobe/ffmpeg pipeline.

For each share it decides how to make a file every browser, Discord and iMessage can
play, then builds a poster frame and a short preview clip:

  direct    - already H.264/AAC MP4 within the quality limits: served straight off the NAS
  remux     - H.264 in another container (MKV etc.): streams copied into MP4, no re-encode
  transcode - anything else (HEVC, 10-bit, HDR, clips, burned-in subs): H.264/AAC MP4
  audio     - music/podcasts: cover art (or a waveform) + audio rendered as a still-image MP4,
              so Discord and iMessage get a playable embed too
  image     - served as-is, with a resized JPEG for the preview card
"""
import asyncio
import json
import logging
import stat
import threading
import time
from collections import OrderedDict
from concurrent.futures import Future
from fractions import Fraction
from pathlib import Path

from . import accent, cachefs, config, db, discord, locate, metadata

log = logging.getLogger("mediamaster.share")

HDR_TRC = {"smpte2084", "arib-std-b67"}
BITMAP_SUBS = {"hdmv_pgs_subtitle", "dvd_subtitle", "dvb_subtitle", "xsub"}
PREVIEW_MAX_BYTES = 8 * 1024 * 1024  # iMessage inline previews top out around 10 MB total

QUEUE: asyncio.Queue = asyncio.Queue()
LOOP: asyncio.AbstractEventLoop | None = None


def enqueue(token: str | tuple[str, str]) -> None:
    """Queue a share for preparing, from the event loop or from any thread."""
    loop = LOOP
    if loop is None or loop.is_closed():
        return  # not started (no workers): the next start picks it up from the database
    try:
        running = asyncio.get_running_loop()
    except RuntimeError:
        running = None
    if running is loop:
        QUEUE.put_nowait(token)
    else:
        loop.call_soon_threadsafe(QUEUE.put_nowait, token)


_THREAD: threading.Thread | None = None
_TASKS: list[asyncio.Task] = []


def start() -> None:
    """Run the worker and the janitor on an event loop of their own, in their own thread, so a slow
    database or ffmpeg step never holds up mediaMaster's own loop. Re-queues unfinished shares."""
    global _THREAD
    if _THREAD is not None and _THREAD.is_alive():
        return
    ready = threading.Event()

    def run() -> None:
        global QUEUE, LOOP, _TASKS
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        QUEUE, LOOP = asyncio.Queue(), loop
        _TASKS = [loop.create_task(worker(i)) for i in range(config.MAX_JOBS)]
        _TASKS.append(loop.create_task(janitor()))
        try:
            for t in db.pending_tokens():
                db.update(t, status="queued", progress=0)
                QUEUE.put_nowait(t)
            # Existing shares stay playable while the worker builds missing
            # Discord renditions. Never re-run the original encode or scrape.
            for s in db.all_shares():
                if s["status"] == "ready" and discord.needs_preparation(s):
                    QUEUE.put_nowait((s["token"], "discord"))
        except Exception:  # noqa: BLE001
            log.exception("could not re-queue unfinished shares")
        ready.set()
        try:
            loop.run_until_complete(asyncio.gather(*_TASKS, return_exceptions=True))
        finally:
            loop.close()

    _THREAD = threading.Thread(target=run, name="share-engine", daemon=True)
    _THREAD.start()
    ready.wait(10)


def stop(timeout: float = 10.0) -> None:
    global LOOP, _THREAD
    loop, LOOP = LOOP, None
    for proc in list(RUNNING.values()):
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
    if loop is not None and not loop.is_closed():
        for t in _TASKS:
            loop.call_soon_threadsafe(t.cancel)
    if _THREAD is not None:
        _THREAD.join(timeout)
    _THREAD = None
RUNNING: dict[str, asyncio.subprocess.Process] = {}


class JobError(Exception):
    pass


# ---------------------------------------------------------------- paths

def cache_dir(token: str) -> Path:
    return config.CACHE_DIR / token


class Gone(Exception):
    """The shared file is not anywhere mediaMaster knows right now."""


def source_path(share: dict) -> Path:
    """Where the file is now: followed by its identity through compress, sort, move and rename."""
    p = locate.current(share)
    if p is None:
        raise Gone(share["token"])
    return p


def served_path(share: dict) -> Path:
    if share["mode"] in ("direct", "image"):
        return source_path(share)
    return cache_dir(share["token"]) / "video.mp4"


def preview_path(share: dict) -> Path | None:
    if share["preview"] == "preview":
        return cache_dir(share["token"]) / "preview.mp4"
    if share["preview"] == "video":
        return served_path(share)
    return None


def video_thumb(out: Path) -> Path:
    wide = out / config.VIDEO_THUMB
    return wide if wide.is_file() else out / "thumb.jpg"


def thumb_path(share: dict) -> Path:
    out = cache_dir(share["token"])
    return video_thumb(out) if share["kind"] == "video" else out / "thumb.jpg"


def alive(token: str) -> bool:
    return db.get(token) is not None


# ---------------------------------------------------------------- probing

async def _reap(proc: asyncio.subprocess.Process) -> None:
    """Close both pipes and reap the child before a share worker's event loop closes."""
    if proc.returncode is None:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
    await proc.communicate()


async def _run(args: list[str], timeout: float = 120) -> tuple[int, bytes, bytes]:
    proc = await asyncio.create_subprocess_exec(
        *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        await _reap(proc)
        raise JobError(f"{args[0]} timed out") from None
    except asyncio.CancelledError:
        await _reap(proc)
        raise
    return proc.returncode, out, err


# The dialog, share worker and playback checks can run on different loops.
# Store immutable JSON only, never permissions, share URLs or mutable results.
_ProbeKey = tuple[str, int, int, int, int, int]
_probe_lock = threading.Lock()
_probes: OrderedDict[_ProbeKey, tuple[float, bytes]] = OrderedDict()
_probing: dict[_ProbeKey, Future[bytes | None]] = {}


def _probe_key(path: Path) -> _ProbeKey | None:
    try:
        st = path.stat()
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode):
        return None
    return str(path), st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


async def probe(path: Path) -> dict:
    """Share a single ffprobe while the source identity is unchanged."""
    while True:
        key = await asyncio.to_thread(_probe_key, Path(path))
        if key is None:
            return json.loads(await _probe_bytes(path))
        with _probe_lock:
            cached = _probes.get(key)
            if cached and cached[0] > time.monotonic():
                _probes.move_to_end(key)
                data = cached[1]
            else:
                data = None
                pending = _probing.get(key)
                if pending is None:
                    pending = _probing[key] = Future()
                    break
        if data is None:
            data = await asyncio.shield(asyncio.wrap_future(pending))
        if data is not None:
            return json.loads(data)
        # The original caller disconnected or the source changed. Recheck it.

    try:
        data = await _probe_bytes(path)
        result = json.loads(data)
        unchanged = key == await asyncio.to_thread(_probe_key, Path(path))
        if unchanged and len(data) <= 256 * 1024:
            with _probe_lock:
                _probes[key] = (time.monotonic() + 60, data)
                _probes.move_to_end(key)
                while len(_probes) > 64:
                    _probes.popitem(last=False)
        pending.set_result(data if unchanged else None)
        return result
    except asyncio.CancelledError:
        pending.set_result(None)
        raise
    except Exception as exc:
        pending.set_exception(exc)
        raise
    finally:
        with _probe_lock:
            _probing.pop(key, None)


async def _probe_bytes(path: Path) -> bytes:
    rc, out, err = await _run(
        ["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)], 60
    )
    if rc != 0:
        raise JobError("ffprobe could not read the file: " + err.decode(errors="replace").strip()[-300:])
    return out or b"{}"


def streams(info: dict, ctype: str) -> list[dict]:
    return [s for s in info.get("streams", []) if s.get("codec_type") == ctype]


def video_stream(info: dict) -> dict | None:
    for s in streams(info, "video"):
        if not s.get("disposition", {}).get("attached_pic"):
            return s
    return None


def attached_pic(info: dict) -> dict | None:
    for s in streams(info, "video"):
        if s.get("disposition", {}).get("attached_pic"):
            return s
    return None


def english(stream: dict) -> bool:
    tags = stream.get("tags", {})
    lang = (tags.get("language") or "und").lower().split("-")[0]
    return lang in ("eng", "en", "english") or (
        lang == "und" and "english" in (tags.get("title") or "").lower())


def pick(candidates: list[dict], index: int | None) -> dict | None:
    if index is not None:
        for s in candidates:
            if s["index"] == index:
                return s
    main = [s for s in candidates if not s.get("disposition", {}).get("comment")
            and not any(x in (s.get("tags", {}).get("title") or "").lower()
                        for x in ("commentary", "descriptive"))]
    candidates = [s for s in main if english(s)] or main or candidates
    for s in candidates:
        if s.get("disposition", {}).get("default"):
            return s
    return candidates[0] if candidates else None


def duration(info: dict, stream: dict | None = None) -> float:
    for v in (info.get("format", {}).get("duration"), (stream or {}).get("duration")):
        try:
            d = float(v)
            if d > 0:
                return d
        except (TypeError, ValueError):
            pass
    return 0.0


def display_dims(v: dict) -> tuple[int, int]:
    """Width/height as the viewer sees them (non-square pixels and phone rotation applied)."""
    w, h = int(v.get("width") or 0), int(v.get("height") or 0)
    try:
        n, d = (int(x) for x in (v.get("sample_aspect_ratio") or "1:1").split(":"))
        if n > 0 and d > 0 and n != d:
            w = round(w * n / d)
    except ValueError:
        pass
    rot = 0
    try:
        rot = int(float(v.get("tags", {}).get("rotate", 0)))
    except ValueError:
        pass
    for sd in v.get("side_data_list") or []:
        if "rotation" in sd:
            try:
                rot = int(float(sd["rotation"]))
            except ValueError:
                pass
    if abs(rot) % 180 == 90:
        w, h = h, w
    return w, h


def fit(w: int, h: int, short_max: int | None) -> tuple[int, int]:
    """Scale so the short side is at most short_max, keeping even dimensions."""
    if short_max and min(w, h) > short_max:
        f = short_max / min(w, h)
        w, h = w * f, h * f
    return max(2, int(round(w / 2)) * 2), max(2, int(round(h / 2)) * 2)


def fit_long(w: int, h: int, long_max: int) -> tuple[int, int]:
    if max(w, h) > long_max:
        f = long_max / max(w, h)
        w, h = w * f, h * f
    return max(2, int(round(w / 2)) * 2), max(2, int(round(h / 2)) * 2)


async def image_dims(path: Path) -> tuple[int, int]:
    info = await probe(path)
    s = (info.get("streams") or [{}])[0]
    return int(s.get("width") or 0), int(s.get("height") or 0)


def _tail(log_path: Path, lines: int = 4) -> str:
    try:
        with log_path.open("rb") as log_file:
            size = log_file.seek(0, 2)
            log_file.seek(max(0, size - 4000))
            data = log_file.read().decode(errors="replace")
    except OSError:
        return ""
    keep = [l for l in data.splitlines() if l.strip() and not l.startswith("$ ")]
    return " | ".join(keep[-lines:])[-600:]


# ---------------------------------------------------------------- ffmpeg runner

async def ffmpeg(token: str, args: list[str], total: float, log_path: Path,
                 span: tuple[float, float] = (0.0, 1.0)) -> None:
    """Run ffmpeg, mapping its -progress output onto [span] of the share's progress bar."""
    lo, hi = span
    cmd = ["ffmpeg", "-hide_banner", "-nostdin", "-y", "-progress", "pipe:1", "-nostats", *args]
    with open(log_path, "ab") as lf:
        lf.write(("\n$ " + " ".join(cmd) + "\n").encode())
        lf.flush()
        proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE, stderr=lf)
        RUNNING[token] = proc
        last = 0.0
        try:
            async for line in proc.stdout:
                if total > 0 and line.startswith(b"out_time_us="):
                    try:
                        t = int(line.split(b"=", 1)[1]) / 1e6
                    except ValueError:
                        continue
                    now = time.monotonic()
                    if now - last >= 1:
                        last = now
                        db.update(token, progress=round(lo + (hi - lo) * min(1.0, max(0.0, t / total)), 4))
            rc = await proc.wait()
        except (asyncio.CancelledError, Exception):
            await _reap(proc)
            raise
        finally:
            RUNNING.pop(token, None)
    if rc != 0:
        raise JobError(f"ffmpeg failed ({rc}): {_tail(log_path)}")


# ---------------------------------------------------------------- video

def _clip(opts: dict, dur: float) -> tuple[float, float, bool]:
    start = max(0.0, float(opts.get("start") or 0))
    end = float(opts.get("end") or 0)
    if dur and end:
        end = min(end, dur)
    stop = end or dur
    if stop and start >= stop:
        raise JobError("Start time is after the end of the clip")
    return start, (stop - start) if stop else 0.0, bool(start or end)


def validate_video(source: dict, output: dict, expected: float, *, clipped: bool = False) -> dict:
    """Reject a failed video track even when intact audio masks the damage."""
    video = video_stream(output)
    if not video or not video.get("width") or not video.get("height"):
        raise JobError("The prepared file has no playable video track.")
    source_duration = duration({}, source)
    video_duration = duration({}, video)
    target = expected if clipped else source_duration or expected
    if target and video_duration and video_duration < target - max(2, target * .015):
        raise JobError("The video track ended early. Check the source file for damage.")

    # Matroska often has no frame count. Only use its rate as a conservative
    # fallback when the average and nominal frame rates agree. Allow VFR.
    def number(value) -> float:
        try:
            return float(Fraction(str(value)))
        except (ValueError, ZeroDivisionError, OverflowError):
            return 0.0

    count = number(video.get("nb_frames"))
    original = number(source.get("nb_frames")) if not clipped else 0
    avg, nominal = number(source.get("avg_frame_rate")), number(source.get("r_frame_rate"))
    if count and original >= 60 and count < original * .95:
        raise JobError("Video frames went missing during preparation. Check the source file for damage.")
    if not original and count and target >= 20 and avg > 0 and abs(avg - nominal) < .01 * avg:
        if count < target * avg * .5:
            raise JobError("The prepared video lost too many frames. Check the source file for damage.")
    return video


async def _publish_video(tmp: Path, dst: Path, source: dict, audio: bool, expected: float,
                         clipped: bool, mode: str) -> dict:
    info = await probe(tmp)
    video = validate_video(source, info, expected, clipped=clipped)
    if audio and not streams(info, "audio"):
        raise JobError("The prepared video lost its audio track.")
    w, h = display_dims(video)
    result = {"mode": mode, "duration": duration(info, video) or expected, "width": w,
              "height": h, "size": tmp.stat().st_size}
    tmp.replace(dst)
    return result


def _transcode_args(src_in: Path, v: dict, a: dict | None, sub: dict | None, sub_rel: int | None,
                    start: float, out_dur: float, clip: bool, tw: int, th: int,
                    cap: int, crf: int, hw: str, dst: Path) -> list[str]:
    args: list[str] = ["-xerror"]
    if start > 0:
        args += ["-ss", f"{start:.3f}"]
    if hw == "vaapi":
        args += ["-init_hw_device", f"vaapi=va:{config.VAAPI_DEVICE}", "-filter_hw_device", "va"]
    args += ["-i", str(src_in)]

    chain: list[str] = []
    if v.get("color_transfer") in HDR_TRC:  # HDR10 / HLG -> SDR so it doesn't look washed out
        chain += [
            f"zscale=w={tw}:h={th}:tin={v['color_transfer']}:min=bt2020nc:pin=bt2020:t=linear:npl=100",
            "format=gbrpf32le", "zscale=p=bt709", "tonemap=tonemap=hable:desat=0",
            "zscale=t=bt709:m=bt709:r=tv",
        ]
    else:
        chain.append(f"scale={tw}:{th}")
    chain.append("setsar=1")
    if sub is not None and sub.get("codec_name") not in BITMAP_SUBS:
        # src_in is a symlink with a filter-safe name; shift timestamps back for clips so subs line up
        burn = f"subtitles=filename={src_in}:si={sub_rel}"
        chain += [f"setpts=PTS+{start:.3f}/TB", burn, "setpts=PTS-STARTPTS"] if start > 0 else [burn]
    chain += ["format=nv12", "hwupload"] if hw == "vaapi" else ["format=yuv420p"]

    vin = f"[0:{v['index']}]"
    if sub is not None and sub.get("codec_name") in BITMAP_SUBS:  # PGS / DVD subs: overlay before scaling
        graph = f"{vin}[0:{sub['index']}]overlay[ov];[ov]{','.join(chain)}[v]"
    else:
        graph = f"{vin}{','.join(chain)}[v]"

    args += ["-filter_complex", graph, "-map", "[v]"]
    if a:
        args += ["-map", f"0:{a['index']}", "-c:a", "aac", "-b:a", "160k", "-ac", "2"]
    if clip and out_dur:
        args += ["-t", f"{out_dur:.3f}"]
    if hw == "vaapi":
        args += ["-c:v", "h264_vaapi", "-rc_mode", "VBR", "-b:v", str(int(cap * 0.7)), "-maxrate", str(cap)]
    else:
        args += ["-c:v", "libx264", "-preset", config.X264_PRESET, "-crf", str(crf),
                 "-maxrate", str(cap), "-bufsize", str(cap * 2), "-profile:v", "high"]
    args += ["-sn", "-dn", "-map_chapters", "-1", "-map_metadata", "-1",
             "-movflags", "+faststart", "-f", "mp4", str(dst)]
    return args


async def do_video(s: dict, info: dict, out: Path, logp: Path, *, src: Path | None = None,
                   span: tuple[float, float] = (0.0, 0.92)) -> dict:
    token, o = s["token"], s["options"]
    src = src or source_path(s)
    v = video_stream(info)
    if not v:
        raise JobError("No video stream found in this file")
    auds, subs = streams(info, "audio"), streams(info, "subtitle")
    a = pick(auds, o.get("audio_index"))
    sub = next((x for x in subs if x["index"] == o.get("sub_index")), None)
    dur = duration(info, v)
    start, out_dur, clip = _clip(o, dur)
    short_max, cap, crf = config.QUALITIES.get(o.get("quality"), config.QUALITIES[config.DEFAULT_QUALITY])
    dw, dh = display_dims(v)
    fmt = info.get("format", {})
    br = int(fmt["bit_rate"]) if str(fmt.get("bit_rate", "")).isdigit() else 0

    copyable = (
        v.get("codec_name") == "h264"
        and v.get("pix_fmt") in ("yuv420p", "yuvj420p")
        and v.get("color_transfer") not in HDR_TRC
        and (not short_max or min(dw, dh) <= short_max)
        and (br == 0 or br <= cap * 1.3)
        and not clip
        and sub is None
    )
    if copyable:
        is_mp4 = src.suffix.lower() in (".mp4", ".m4v") and "mp4" in fmt.get("format_name", "")
        audio_ok = a is None or (a.get("codec_name") == "aac" and a is auds[0])
        if is_mp4 and audio_ok and len(info["streams"]) == 1 + int(a is not None):
            return {"mode": "direct", "width": dw, "height": dh, "duration": dur, "size": src.stat().st_size}
        tmp, dst = out / "video.part.mp4", out / "video.mp4"
        args = ["-xerror", "-i", str(src), "-map", f"0:{v['index']}"]
        if a:
            args += ["-map", f"0:{a['index']}"]
        args += ["-c:v", "copy"]
        if a:
            args += ["-c:a", "copy"] if a.get("codec_name") == "aac" else ["-c:a", "aac", "-b:a", "192k", "-ac", "2"]
        args += ["-sn", "-dn", "-map_chapters", "-1", "-movflags", "+faststart", "-f", "mp4", str(tmp)]
        try:
            await ffmpeg(token, args, dur, logp, span)
            return await _publish_video(tmp, dst, v, a is not None, dur, False, "remux")
        except JobError as e:
            if not alive(token):
                raise
            log.warning("remux failed for %s, transcoding instead: %s", token, e)
        finally:
            cachefs.discard(tmp)

    tw, th = fit(dw, dh, short_max)
    src_in, sub_rel = src, None
    if sub is not None:
        sub_rel = subs.index(sub)
        if sub.get("codec_name") not in BITMAP_SUBS:
            link = out / f"src{src.suffix.lower()}"
            if link.is_symlink() or link.exists():
                cachefs.discard(link)
            link.symlink_to(src)
            src_in = link

    tmp, dst = out / "video.part.mp4", out / "video.mp4"
    encoders = ["vaapi", "none"] if config.HWACCEL == "vaapi" else ["none"]
    for i, hw in enumerate(encoders):
        try:
            args = _transcode_args(src_in, v, a, sub, sub_rel, start, out_dur, clip, tw, th, cap, crf, hw, tmp)
            await ffmpeg(token, args, out_dur, logp, span)
            return await _publish_video(tmp, dst, v, a is not None, out_dur, clip, "transcode")
        except JobError as e:
            if i == len(encoders) - 1 or not alive(token):
                raise
            log.warning("VAAPI encode failed for %s, falling back to libx264: %s", token, e)
        finally:
            cachefs.discard(tmp)


# ---------------------------------------------------------------- audio

async def do_audio(s: dict, info: dict, out: Path, logp: Path) -> dict:
    token, o = s["token"], s["options"]
    src = source_path(s)
    a = pick(streams(info, "audio"), o.get("audio_index"))
    if not a:
        raise JobError("No audio stream found in this file")
    start, out_dur, _ = _clip(o, duration(info, a))
    thumb = out / "thumb.jpg"

    pic = attached_pic(info)
    if pic:
        args = ["-i", str(src), "-map", f"0:{pic['index']}", "-frames:v", "1",
                "-vf", "scale=720:720:force_original_aspect_ratio=decrease,pad=ceil(iw/2)*2:ceil(ih/2)*2",
                "-q:v", "3", str(thumb)]
    else:
        args = ["-t", "900", "-i", str(src), "-filter_complex",
                f"[0:{a['index']}]aformat=channel_layouts=mono,showwavespic=s=1280x720:colors={config.THEME_COLOR}",
                "-frames:v", "1", "-q:v", "3", str(thumb)]
    try:
        await ffmpeg(token, args, 0, logp)
    except JobError:
        # last resort: plain colour card
        await ffmpeg(token, ["-f", "lavfi", "-i", f"color=c={config.THEME_COLOR}:s=1280x720", "-frames:v", "1", str(thumb)], 0, logp)

    tmp, dst = out / "video.part.mp4", out / "video.mp4"
    args = ["-loop", "1", "-framerate", "2", "-i", str(thumb)]
    if start > 0:
        args += ["-ss", f"{start:.3f}"]
    args += ["-i", str(src), "-map", "0:v", "-map", f"1:{a['index']}",
             "-c:v", "libx264", "-preset", "veryfast", "-tune", "stillimage", "-crf", "26",
             "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2,format=yuv420p",
             "-c:a", "aac", "-b:a", "192k", "-ac", "2"]
    if out_dur:
        args += ["-t", f"{out_dur:.3f}"]
    args += ["-shortest", "-movflags", "+faststart", "-f", "mp4", str(tmp)]
    await ffmpeg(token, args, out_dur, logp, (0.05, 0.92))
    tmp.replace(dst)
    return {"mode": "audio", "duration": out_dur, "size": dst.stat().st_size}


# ---------------------------------------------------------------- image

async def do_image(s: dict, info: dict, out: Path, logp: Path) -> dict:
    src = source_path(s)
    v = (streams(info, "video") or [None])[0]
    if not v:
        raise JobError("Could not read this image")
    w, h = int(v.get("width") or 0), int(v.get("height") or 0)
    tw, th = fit_long(w, h, 1600)
    await ffmpeg(s["token"], ["-i", str(src), "-frames:v", "1", "-vf", f"scale={tw}:{th}", "-q:v", "3",
                              str(out / "thumb.jpg")], 0, logp)
    return {"mode": "image", "width": w, "height": h, "size": src.stat().st_size, "preview": None}


# ---------------------------------------------------------------- poster + preview

async def make_thumb(token: str, served: Path, at: float, out: Path, logp: Path,
                     label: str = "") -> None:
    from . import card

    cachefs.discard(out / config.VIDEO_THUMB)
    await ffmpeg(token, ["-ss", f"{at:.3f}", "-i", str(served), "-frames:v", "1",
                         "-vf", "scale='min(1280,iw)':-2", "-q:v", "3", str(out / "thumb.jpg")], 0, logp)
    if (out / "thumb.jpg").is_file():
        await asyncio.to_thread(card.video_frame, out, label)


async def make_preview(token: str, kind: str, served: Path, size: int, out_dur: float,
                       w: int, h: int, at: float, out: Path, logp: Path) -> str | None:
    """Short, small clip for crawlers that need a <10 MB og:video (iMessage, etc.)."""
    if size <= PREVIEW_MAX_BYTES:
        return "video"
    dst = out / "preview.mp4"
    if kind == "audio":
        args = ["-i", str(served), "-t", "30", "-c", "copy", "-movflags", "+faststart", "-f", "mp4", str(dst)]
    else:
        secs = config.PREVIEW_SECONDS
        pw, ph = fit(w, h, 480)
        args = ["-ss", f"{at:.3f}", "-i", str(served), "-t", str(secs), "-map", "0:v:0", "-map", "0:a:0?",
                "-vf", f"scale={pw}:{ph},setsar=1,format=yuv420p",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "28", "-maxrate", "1200k", "-bufsize", "2400k",
                "-c:a", "aac", "-b:a", "96k", "-ac", "2", "-movflags", "+faststart", "-f", "mp4", str(dst)]
    await ffmpeg(token, args, 0, logp)
    if kind == "video":
        # A damaged or sparse video timeline can have no frame at the chosen
        # seek point; ffmpeg still writes an audio-only MP4. Try the opening
        # frames once before advertising it as a playable embed preview.
        if not video_stream(await probe(dst)):
            log.warning("preview clip for %s has no video at %.1fs; retrying from the start", token, at)
            retry = list(args)
            retry[retry.index("-ss") + 1] = "0.000"
            await ffmpeg(token, retry, 0, logp)
            if not video_stream(await probe(dst)):
                cachefs.discard(dst)
                return None
    if dst.stat().st_size > PREVIEW_MAX_BYTES:
        cachefs.discard(dst)
        return None
    return "preview"


# ---------------------------------------------------------------- job

async def process(token: str) -> None:
    s = db.get_live(token)
    if not s:
        return
    if s["kind"] == "series":
        from . import series
        await series.prepare(s)
        return
    out = cache_dir(token)
    out.mkdir(parents=True, exist_ok=True)
    logp = out / "ffmpeg.log"
    db.update(token, status="processing", progress=0, error=None)

    src = source_path(s)  # Gone: the worker marks the share "gone" and the janitor retries it
    st = src.stat()
    ident = await asyncio.to_thread(locate.identity_of, src)
    db.update(token, src_size=st.st_size, src_mtime=st.st_mtime, fingerprint=ident["fingerprint"],
              **({"file_uid": ident["file_uid"]} if ident["file_uid"] else {}))
    s = db.get(token)
    info = await probe(src)
    kind = s["kind"]
    if kind == "video" and not video_stream(info) and streams(info, "audio"):
        kind = "audio"  # e.g. an .mp4 that only holds audio
        db.update(token, kind=kind)

    if kind == "video":
        cachefs.discard(out / "saver.mp4")
        cachefs.discard(out / "tracks.json")
        discord.invalidate(token)
    if kind == "image":
        r = await do_image(s, info, out, logp)
    elif kind == "audio":
        r = await do_audio(s, info, out, logp)
    else:
        r = await do_video(s, info, out, logp)
    if not alive(token):
        return

    if kind != "image":
        served = src if r["mode"] == "direct" else out / "video.mp4"
        if kind == "audio":
            vi = await probe(served)
            vs = video_stream(vi)
            if vs:
                r["width"], r["height"] = display_dims(vs)
            r["duration"] = duration(vi, vs) or r.get("duration")
        dur = r.get("duration") or 0
        at = min(dur * 0.15, 120) if dur > config.PREVIEW_SECONDS + 2 else 0
        if kind == "video":
            from . import frames

            opts = s["options"]
            manual = opts.get("background_at") if opts.get("background_auto") is False else None
            try:
                chosen, data = await asyncio.to_thread(frames.select, served, dur, manual)
                if not alive(token):
                    return
                await asyncio.to_thread(frames.write, out, data)
                r["options"] = dict(opts, background_at=chosen, background_auto=manual is None)
            except (OSError, JobError):
                await make_thumb(token, served, at, out, logp)
        db.update(token, progress=0.96)
        try:
            r["preview"] = await make_preview(token, kind, served, r["size"], dur,
                                              r.get("width") or 0, r.get("height") or 0, at, out, logp)
        except JobError as e:
            log.warning("preview clip failed for %s: %s", token, e)
            r["preview"] = None

    if kind == "video" and s["options"].get("metadata", True) and alive(token):
        db.update(token, progress=0.98)
        r["meta"] = await attach_metadata(s, src, out, r)
    if kind == "video" and alive(token):
        if not (r.get("meta") or {}).get("card") and (out / "thumb.jpg").is_file():
            from . import card
            await asyncio.to_thread(card.video_frame, out, card.resolution(r["width"], r["height"]))
        await discord.prepare_safely({**s, **r})

    if not alive(token):
        return
    r["thumb_w"], r["thumb_h"] = await image_dims(video_thumb(out) if kind == "video" else out / "thumb.jpg")
    db.update(token, status="ready", progress=1, error=None, **r)
    log.info("share %s ready (%s)", token, r["mode"])


META_FILES = ("card.jpg", "meta_poster.jpg", "meta_backdrop.jpg", "meta_still.jpg")


async def attach_metadata(s: dict, src: Path, out: Path, r: dict) -> dict | None:
    """Look up movie/TV info and render the info card. Never fails the share."""
    token, opts = s["token"], s["options"]
    try:
        m = await metadata.resolve(src, out, opts.get("meta_id"))
    except Exception as e:  # noqa: BLE001
        log.warning("metadata lookup failed for %s: %s", token, e)
        return None
    m["at"] = int(time.time())  # cache-buster for the card URL after a re-match
    if m.get("matched") and config.INFO_CARD and opts.get("card", True):
        from . import card

        try:
            color = accent.color(s, m)
            m["quality_label"] = card.resolution(r.get("width"), r.get("height"))
            dims = await asyncio.to_thread(card.render, m, out, video_thumb(out), color)
            if dims:
                m.update(card=True, card_w=dims[0], card_h=dims[1], frame_card=config.CARD_VERSION,
                         frame_accent=color)
        except Exception as e:  # noqa: BLE001
            log.warning("info card failed for %s: %s", token, e)
    if m.get("matched") and opts.get("auto_title"):
        t = metadata.display_title(m)
        if t:
            r["title"] = t[:200]
    return m


async def refresh_metadata(token: str, meta_id: str | None, enabled: bool = True) -> dict:
    """Redo only the movie/TV info for a ready share (no re-encode)."""
    s = db.get(token)
    opts = {**s["options"], "meta_id": (meta_id or "").strip() or None, "metadata": enabled}
    db.update(token, options=opts)
    s = db.get(token)
    out = cache_dir(token)
    for f in META_FILES:
        cachefs.discard(out / f)
    r = {"width": s["width"], "height": s["height"]}
    m = await attach_metadata(s, source_path(s), out, r) if enabled else None
    db.update(token, meta=m, **({"title": r["title"]} if "title" in r else {}))
    cachefs.discard(out / discord.INDEX)
    enqueue((token, "discord"))
    return db.get(token)


async def rebuild_card(s: dict) -> None:
    """Upgrade old thumbnails without re-encoding the movie or calling a provider."""
    from . import card

    out = cache_dir(s["token"])
    m = s["meta"] or {}
    try:
        if not (out / config.VIDEO_THUMB).is_file():
            await asyncio.to_thread(card.video_frame, out)
            db.update(s["token"], thumb_w=config.THUMB_SIZE[0], thumb_h=config.THUMB_SIZE[1])
        if not (m.get("matched") and config.INFO_CARD and s["options"].get("card", True)):
            return
        color = accent.color(s, m)
        m["quality_label"] = card.resolution(s.get("width"), s.get("height"))
        dims = await asyncio.to_thread(card.render, m, out, video_thumb(out), color)
        if dims:
            version = time.time_ns() // 1_000_000
            m.update(card=True, frame_card=config.CARD_VERSION, card_w=dims[0], card_h=dims[1],
                     at=version, frame_accent=color, accent_revision=version)
            db.update(s["token"], meta=m)
            cachefs.discard(out / discord.INDEX)
    except Exception as exc:
        log.warning("Thumbnail refresh failed (%s)", type(exc).__name__)


async def worker(n: int) -> None:
    while True:
        job = await QUEUE.get()
        token = job[0] if isinstance(job, tuple) else job
        try:
            if isinstance(job, tuple) and job[1].startswith("watch:"):
                from . import watch
                await watch.prepare(token, job[1].split(":")[1])
            elif isinstance(job, tuple):
                s = db.get_live(token)
                if s and s["status"] == "ready":
                    if accent.stale(s) or not (cache_dir(token) / config.VIDEO_THUMB).is_file():
                        await rebuild_card(s)
                    await discord.prepare_safely(s)
                    from mediamaster.events import bus
                    bus.publish("shares", {})
            else:
                await process(token)
        except asyncio.CancelledError:
            raise
        except Gone:
            if alive(token):
                db.update(token, status="gone", error="The file is not in the library right now.")
        except Exception as e:  # noqa: BLE001 - surface any failure on the share card
            log.exception("job %s failed", token)
            if alive(token):
                db.update(token, status="error", error=str(e)[:800])
        finally:
            QUEUE.task_done()


def purge(token: str) -> None:
    """Delete a share: DB row first (so the worker stops), then the process, then files."""
    db.delete(token)
    clear_cache(token)


def clear_cache(token: str) -> None:
    discord.failed.discard(token)
    proc = RUNNING.get(token)
    if proc and proc.returncode is None:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
    cachefs.discard_tree(cache_dir(token))


def refresh(s: dict) -> dict:
    """Bring a share up to date with its file: follow a move, and prepare it again when the file
    changed (compressed) or came back. Cheap (a database read and a stat); called on page views
    and by the janitor. Returns the share as it is now."""
    if s["kind"] == "series" or s["status"] in ("queued", "processing") or s["token"] in RUNNING:
        return s
    p = locate.current(s)
    if p is None:
        if s["status"] == "ready" and s["mode"] in ("direct", "image"):
            db.update(s["token"], status="gone", error="The file is not in the library right now.")
            return db.get(s["token"])
        return s
    if s["status"] == "gone" or (s["status"] == "ready" and locate.changed(s, p)):
        log.info("share %s: %s, preparing it again", s["token"],
                 "its file is back" if s["status"] == "gone" else "its file changed")
        db.update(s["token"], status="queued", progress=0, error=None)
        enqueue(s["token"])
        return db.get(s["token"])
    return s


async def janitor() -> None:
    while True:
        try:
            for s in db.all_shares():
                if s["status"] in ("ready", "gone") and not (s["expires_at"] and s["expires_at"] < time.time()):
                    refresh(s)
            for t in db.expired_tokens():
                log.info("share %s expired", t)
                purge(t)
            known = {s["token"] for s in db.all_shares()}
            for d in config.CACHE_DIR.iterdir():
                if d.is_dir() and not d.name.startswith("_") and d.name not in known and d.name not in RUNNING:
                    cachefs.discard_tree(d)
        except Exception:  # noqa: BLE001
            log.exception("janitor pass failed")
        await asyncio.sleep(300)
