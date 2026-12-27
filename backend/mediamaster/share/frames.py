"""Pick and preview a background from the exact video served by a share."""
from __future__ import annotations

import asyncio
import base64
import functools
import io
import math
import shutil
import subprocess
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PIL import Image, ImageChops, ImageStat

from . import accent, card, config, db, discord, media

# Bound both scrub requests and automatic sampling on low-power NAS hardware.
_decoders = threading.BoundedSemaphore(2)
_saving: set[str] = set()


def _quality(frame: Image.Image) -> float:
    """Reward sharp, exposed detail in the open part of a 16:9 share card."""
    gray = frame.convert("L").resize((240, 135), Image.Resampling.BILINEAR)

    def detail(region: Image.Image) -> float:
        stats = ImageStat.Stat(region)
        mean = stats.mean[0]
        # Comparing adjacent pixels discounts flat fades and out-of-focus shots.
        edges = ImageChops.difference(region, ImageChops.offset(region, 1, 1))
        sharpness = ImageStat.Stat(edges.crop((1, 1, *region.size))).mean[0]
        exposure = max(0., min(1., (mean - 12) / 50, (245 - mean) / 50))
        return exposure * (min(sharpness, 34) * 2 + min(stats.stddev[0], 67))

    # The poster ends before x=.382. The player covers the centre and the
    # facts occupy the top and bottom. Favour the right-hand golden section.
    window = gray.crop((137, 52, 233, 84))
    subject = gray.crop((137, 43, 179, 89))
    clear_side = gray.crop((174, 20, 229, 90))
    return .32 * detail(window) + .20 * detail(subject) + .38 * detail(clear_side) + .10 * detail(gray)


@functools.lru_cache(maxsize=24)
def _grab(path: Path, size: int, modified_ns: int, seconds: float) -> bytes:
    # The file identity in the cache key changes after a remux or replacement.
    with _decoders:
        try:
            r = subprocess.run(
                ["ffmpeg", "-nostdin", "-v", "error", "-threads", "2", "-ss", f"{seconds:.3f}",
                 "-i", str(path), "-map", "0:V:0", "-frames:v", "1", "-an", "-sn",
                 "-vf", "scale=1280:720:force_original_aspect_ratio=decrease",
                 "-c:v", "mjpeg", "-q:v", "3", "-f", "image2pipe", "pipe:1"],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=10, check=True)
        except (subprocess.SubprocessError, OSError) as exc:
            raise media.JobError("Could not read that frame. Try another time.") from exc
    if not r.stdout:
        raise media.JobError("There is no picture at that time.")
    return r.stdout


def frame(path: Path, duration: float, seconds: float) -> bytes:
    if not math.isfinite(seconds) or seconds < 0 or seconds >= duration:
        raise media.JobError("Choose a time inside the shared video.")
    stat = path.stat()
    return _grab(path, stat.st_size, stat.st_mtime_ns, seconds)


def choices(path: Path, duration: float) -> list[tuple[float, float, bytes]]:
    """Return chronologically spaced shots, ranked without rescanning the movie."""
    points = (.08, .18, .29, .41, .53, .62, .73, .84) if duration >= 15 else (.12, .41, .68)
    samples = []
    times = list(dict.fromkeys(round(duration * p, 2) for p in points))
    # Sample two shots at a time within the existing shared decoder limit.
    # Read in chronological order so equal scores still pick the same shot.
    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="share-frame") as pool:
        for start in range(0, len(times), 2):
            batch = [(at, pool.submit(frame, path, duration, at)) for at in times[start:start + 2]]
            for at, task in batch:
                try:
                    data = task.result()
                    with Image.open(io.BytesIO(data)) as image:
                        score = _quality(card.picture(image, (320, 180)))
                    samples.append((at, score, data))
                except (media.JobError, OSError):
                    if not samples and at >= duration * .29:
                        raise media.JobError("No usable background frames could be read.") from None
    if not samples:
        raise media.JobError("No usable background frames could be read.")
    return samples


def select(path: Path, duration: float, seconds: float | None) -> tuple[float, bytes]:
    if seconds is None:
        at, _, data = max(choices(path, duration), key=lambda item: item[1])
        return at, data
    return seconds, frame(path, duration, seconds)


def write(out: Path, data: bytes) -> None:
    (out / "thumb.jpg").write_bytes(data)
    card.video_frame(out)


def suggest(s: dict) -> dict:
    samples = choices(media.served_path(s), s["duration"])
    rows = []
    for at, _, data in samples:
        with Image.open(io.BytesIO(data)) as image:
            buf = io.BytesIO()
            card.picture(image, (240, 135)).save(buf, "JPEG", quality=82)
        rows.append({"seconds": at, "image": "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()})
    return {"recommended": max(samples, key=lambda item: item[1])[0], "frames": rows}


def _compose(s: dict, out: Path, seconds: float | None) -> tuple[float, Path]:
    at, data = select(media.served_path(s), s["duration"], seconds)
    write(out, data)
    bg = out / config.VIDEO_THUMB
    meta = s.get("meta") or {}
    if not meta.get("card"):
        card.video_frame(out, card.resolution(s.get("width"), s.get("height")))
        return at, bg
    poster = media.cache_dir(s["token"]) / "meta_poster.jpg"
    if poster.is_file():
        shutil.copyfile(poster, out / poster.name)
    card.render({**meta, "quality_label": card.resolution(s.get("width"), s.get("height"))},
                out, bg, accent.color(s))
    return at, out / "card.jpg"


def preview(s: dict, seconds: float) -> bytes:
    with tempfile.TemporaryDirectory() as folder:
        _, image = _compose(s, Path(folder), seconds)
        return image.read_bytes()


async def apply(s: dict, seconds: float | None) -> None:
    """Build replacement artwork and the inspection track before switching either."""
    token = s["token"]
    if token in _saving or token in media.RUNNING:
        raise media.JobError("This video is being prepared. Try again in a moment.")
    _saving.add(token)
    try:
        folder = media.cache_dir(token)
        with tempfile.TemporaryDirectory(dir=folder) as temp:
            out = Path(temp)
            at, image = await asyncio.to_thread(_compose, s, out, seconds)
            names = {"thumb.jpg", config.VIDEO_THUMB, image.name}
            # Even a short, unmatched video needs an inspection track once
            # the user has chosen artwork. Keep the movie bytes unchanged.
            await discord._index_track(s, out / discord.INDEX, out / "ffmpeg.log")
            names.add(discord.INDEX)
            current = db.get_live(token)
            if (not current or current["status"] != "ready" or current["meta"] != s["meta"]
                    or current["options"] != s["options"] or current["size"] != s["size"]):
                raise media.JobError("The share changed. Reopen the background picker.")
            for name in names:
                (out / name).replace(folder / name)
            version = time.time_ns() // 1_000_000
            opts = dict(s["options"], background_at=at, background_auto=seconds is None,
                        background_version=version)
            meta = {**s["meta"], "at": version} if s.get("meta") else None
            db.update(token, options=opts, meta=meta, thumb_w=config.THUMB_SIZE[0], thumb_h=config.THUMB_SIZE[1])
    finally:
        _saving.discard(token)
