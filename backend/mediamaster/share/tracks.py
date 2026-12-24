"""Extract switchable tracks into private per-share caches."""
from __future__ import annotations

import json
import re
from pathlib import Path

from . import cachefs, media, series

TYPES = {".mp4": "audio/mp4", ".vtt": "text/vtt", ".sup": "application/octet-stream"}
TEXT = {"subrip", "srt", "ass", "ssa", "mov_text", "webvtt", "text"}
TIMING = re.compile(r"^([\d:.]+) --> ([\d:.]+)", re.M)


def read(folder: Path) -> dict | None:
    try:
        return json.loads((folder / "tracks.json").read_text())
    except (OSError, ValueError):
        return None


def _label(st: dict, key: str, *, base=False) -> dict:
    tags = st.get("tags", {})
    lang = str(tags.get("language") or "und").lower().split("-")[0]
    if not re.fullmatch("[a-z]{2,3}", lang):
        lang = "und"
    if media.english(st):
        lang = "en"
    flags = st.get("disposition", {})
    title = str(tags.get("title") or "").lower()
    note = ("Commentary" if "comment" in title or flags.get("comment") else
            "Forced" if flags.get("forced") or "forced" in title else
            "SDH" if flags.get("hearing_impaired") or "sdh" in title else
            "Description" if flags.get("visual_impaired") or "descriptive" in title else "")
    return dict(id=key, lang=lang, note=note, base=base)


def _seconds(text: str) -> float:
    parts = text.split(":")
    return sum(float(x) * 60**i for i, x in enumerate(reversed(parts)))


def _clock(seconds: float) -> str:
    m, ms = divmod(round(seconds * 1000), 60000)
    return f"{m//60:02}:{m%60:02}:{ms//1000:02}.{ms%1000:03}"


def retime(text: str, start: float, length: float, cuts: list) -> str:
    """Trim WebVTT cues to a clip and collapse any removed source intervals."""
    def position(t):
        return max(0, min(length, t - start - sum(max(0, min(t, b) - a) for a, b in cuts)))
    lines = ["WEBVTT"]
    for cue in text.split("\n\n"):
        match = TIMING.search(cue)
        if match:
            a, b = [position(_seconds(x)) for x in match.groups()]
            if b > a:
                lines.append(f"{_clock(a)} --> {_clock(b)}" + cue[match.end():])
    return "\n\n".join(lines) + "\n"


def _sidecars(src: Path):
    # Only exact basename companions. Never follow links or trust a client-supplied name.
    pattern = re.compile(re.escape(src.stem) + r"(?:\.([a-z]{2,3}))?(?:\.(sdh|forced))?\.(srt|vtt|ass)", re.I)
    for p in src.parent.iterdir():
        m = pattern.fullmatch(p.name)
        if m and not p.is_symlink() and p.is_file() and p.stat().st_size <= 8_000_000:
            yield p, {"tags": {"language": m[1], "title": m[2]}}


async def extract(s: dict, item: dict, folder: Path) -> dict:
    single = s["kind"] == "video"
    src = media.source_path(s) if single else series._source(s, item)
    stat = src.stat()
    if single and (stat.st_size != s["src_size"] or abs(stat.st_mtime - s["src_mtime"]) > .001):
        raise media.Gone("Source changed")
    info = await media.probe(src)
    audio = media.streams(info, "audio")
    opts = s["options"]
    main = media.pick(audio, opts.get("audio_index"))
    result = {"audio": [_label(main, "main", base=True)] if main else [], "subs": []}
    dur = media.duration(info, media.video_stream(info))
    start, length, clip = media._clip(opts, dur)
    cuts = []
    if abs(length - (item.get("duration") or length)) > 2:
        # A repaired video has its own timeline. Never attach out-of-sync source tracks.
        plan = folder / "timeline.json"
        if not plan.is_file():
            return result
        data = json.loads(plan.read_text())
        cuts = data["cuts"]
        if (data["size"] != stat.st_size or data["mtime"] != stat.st_mtime_ns or clip
                or abs(length - sum(b-a for a, b in cuts) - item["duration"]) > .2):
            return result
        length = item["duration"]

    token = s["token"]
    log = folder / "ffmpeg.log"
    args = ["-loglevel", "error", "-i", str(src)]
    outputs = []
    if not cuts:
        for st in media.streams(info, "subtitle")[:48]:
            codec = st["codec_name"]
            if codec in TEXT:
                ext, fmt = "vtt", ["-c:s", "webvtt", "-f", "webvtt"]
            elif codec == "hdmv_pgs_subtitle" and not clip:
                ext, fmt = "sup", ["-c:s", "copy", "-f", "sup"]
            else:
                continue
            name = f"sub-{st['index']}.{ext}"
            outputs.append(("subs", _label(st, name)))
            args += ["-map", f"0:{st['index']}", *fmt, str(folder / name)]
        for st in audio[:12]:
            if st is main:
                continue
            name = f"audio-{st['index']}.mp4"
            outputs.append(("audio", _label(st, name)))
            args += ["-map", f"0:{st['index']}", "-map_metadata", "-1", "-map_chapters", "-1"]
            if clip:
                args += ["-ss", str(start), "-t", str(length)]
            args += ["-c:a", "aac", "-ac", "2", "-b:a", "160k", "-movflags", "+faststart",
                     "-f", "mp4", str(folder / name)]
    if outputs:
        await media.ffmpeg(token, args, 0, log)
    for i, (path, st) in enumerate(_sidecars(src)):
        if i >= 12 or not media.alive(token):
            break
        name = f"side-{i}.vtt"
        fmt = "webvtt" if path.suffix.lower() == ".vtt" else path.suffix[1:].lower()
        try:
            await media.ffmpeg(token, ["-loglevel", "error", "-protocol_whitelist", "file",
                               "-f", fmt, "-i", str(path), "-c:s", "webvtt", str(folder / name)], 0, log)
            outputs.append(("subs", _label(st, name)))
        except media.JobError:
            cachefs.discard(folder / name)
    for kind, label in outputs:
        p = folder / label["id"]
        if not p.is_file() or p.stat().st_size < 12:
            continue
        if p.suffix == ".vtt" and (clip or cuts):
            p.write_text(retime(p.read_text(encoding="utf-8"), start, length, cuts), encoding="utf-8")
        if p.suffix == ".sup" and p.stat().st_size > 64 * 1024**2:
            continue
        result[kind].append(label)
    return result


async def prepare(s: dict, item: dict, folder: Path) -> None:
    data = await extract(s, item, folder)
    if media.alive(s["token"]):
        tmp = folder / "tracks.tmp"
        tmp.write_text(json.dumps(data))
        tmp.replace(folder / "tracks.json")
