#!/usr/bin/env python3
"""Build a staging tree of fixture files (SPEC §14). Never real media.

    python tools/make_fixtures.py OUT_DIR [--no-video] [--scale] [--messy] [--anime-scale] [--duplicates]

- Tiny files with realistic names for movies, TV, anime and junk, plus
  sidecars, samples, a disc folder and a disc image.
- A few one-second real videos made with ffmpeg ``lavfi`` (test pattern and
  sine tone, with language tags) so ffprobe and language detection can be
  tested. Skipped with a notice when ffmpeg is missing or ``--no-video``.
- ``--scale`` adds the scale fixture: one series with 1,000 episodes in 20
  seasons, and a 500-series library, all as empty files.
- ``--anime-scale`` adds 1,000 anime episodes of one show with absolute numbers.
- ``--messy`` adds the messy-library fixture under ``messy/`` (Movies, TV, Anime).
- ``--duplicates`` adds the Phase 5 duplicate library under ``dups/`` (needs ffmpeg: every
  file is a real, distinct little video so the keeper passes ffprobe): an identity pair
  (Alien, a better and a worse copy, the worse one with an .en.srt and an .nfo), an exact
  pair (Home Movie, byte-identical) and a two-part movie (not duplicates).
- Writes ``manifest.json`` (what was made) next to the tree.

Safety: OUT_DIR must be empty or missing, or a directory this tool created
before (it holds the ``.mediamaster-fixtures`` marker). Inside the
repository only ``testdata/`` (gitignored) is allowed, and never a tracked
path. Existing fixture files are never overwritten (only manifest.json
is rewritten) and nothing is deleted.
Uses only the standard library; works with ffmpeg 4.4 and later.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

MARKER = ".mediamaster-fixtures"
REPO = Path(__file__).resolve().parents[1]

MOVIES = [
    "The.Matrix.1999.1080p.BluRay.x264-GROUP/The.Matrix.1999.1080p.BluRay.x264-GROUP.mkv",
    "The.Matrix.1999.1080p.BluRay.x264-GROUP/The.Matrix.1999.1080p.BluRay.x264-GROUP.nfo",
    "The.Matrix.1999.1080p.BluRay.x264-GROUP/Subs/English.srt",
    "The.Matrix.1999.1080p.BluRay.x264-GROUP/Sample/sample-the.matrix.1999.mkv",
    "Inception (2010) {imdb-tt1375666}/Inception (2010).mkv",
    "Inception (2010) {imdb-tt1375666}/Inception (2010).en.srt",
    "Blade.Runner.1982.Final.Cut.1080p.BluRay.DV.HDR10.TrueHD.Atmos.7.1-X.mkv",
    "Blade.Runner.1982.Final.Cut.1080p.BluRay.DV.HDR10.TrueHD.Atmos.7.1-X.en.srt",
    "Movie.Name.2010.CD1.avi",
    "Movie.Name.2010.CD2.avi",
    "Godzilla.1954.1080p.mkv",
    "Godzilla.2014.1080p.mkv",
    "Dune Part Two (2024) {tmdb-693134} [Bluray-2160p][DV HDR10]-GRP.mkv",
    "Some.Film.2015.720p.WEB-DL.DD5.1.H264-FGT/sf-720p.mkv",
    "Amelie.2001.FRENCH.1080p.BluRay.mkv",
    "Movie Name (2010) - Trailer.mp4",
]

TV = [
    "Breaking.Bad.S01.1080p.BluRay.x264-GRP/Breaking.Bad.S01E01.1080p.BluRay.x264-GRP.mkv",
    "Breaking.Bad.S01.1080p.BluRay.x264-GRP/Breaking.Bad.S01E02.1080p.BluRay.x264-GRP.mkv",
    "Breaking.Bad.S01.1080p.BluRay.x264-GRP/Breaking.Bad.S01E02.1080p.BluRay.x264-GRP.en.srt",
    "Show Name (2019)/Season 01/Show Name (2019) - S01E01 - Pilot.mkv",
    "Show Name (2019)/Season 01/Show Name (2019) - S01E02 - Second.mkv",
    "Show Name (2019)/Specials/Show Name - S00E01 - Special.mkv",
    "Show.Name.S01E01E02.720p.WEB-DL.DDP5.1.H.264-NTb.mkv",
    "The.Daily.Show.2026.11.27.Guest.720p.WEB.h264-EDITH.mkv",
    "The Office (US)/Season 1/The Office (US) - S01E01 - Pilot.mkv",
    "Trailer.Park.Boys.S01E01.mkv",
    "Long Show/Season 20/Long Show - S20E150.mkv",
]

ANIME = [
    "[SubsPlease] Sousou no Frieren - 05 (1080p) [F00DBA12].mkv",
    "[SubsPlease] Sousou no Frieren - 06 (1080p) [0BADF00D].mkv",
    "[Judas] One Piece - 1071v2 [1080p][HEVC x265 10bit][Multi-Subs].mkv",
    "[SubsPlease] Oshi no Ko S2 - 05 (1080p) [ABCD1234].mkv",
    "[Group] Title (01-03) [BD 1080p]/[Group] Title - 01 [BD 1080p].mkv",
    "[Group] Title (01-03) [BD 1080p]/[Group] Title - 02 [BD 1080p].mkv",
    "[Group] Title (01-03) [BD 1080p]/[Group] Title - 03 [BD 1080p].mkv",
    "[Group] Title (01-03) [BD 1080p]/[Group] Title - 03 [BD 1080p].ass",
    "[Group] Some Anime - NCOP [1080p].mkv",
]

JUNK = [
    "junk/video.mkv",
    "junk/IMG_1234.mp4",
    "junk/readme.txt",
    "junk/Sample.mkv",
    "junk/Movie.Name.2010.1080p.mkv.part",
    "junk/.hidden.mkv",
    "junk/Some.Disc.2005/VIDEO_TS/VTS_01_1.VOB",
    "junk/Some.Disc.2005/VIDEO_TS/VIDEO_TS.IFO",
    "junk/Other.Disc.2007.iso",
]

# Messy-library fixture (SPEC §14): Movies, TV and Anime folders with misplaced items.
# The expected end tree and Needs-you / duplicate lists are in tests/messy/expected.yaml.
MESSY = [
    "Movies/The Matrix (1999)/The Matrix (1999).mkv",  # already right
    "Movies/Inception.2010.1080p.BluRay.x264-GRP.mkv",  # loose in the root
    "Movies/Blade Runner (1982)/blade.runner.1982.1080p.mkv",  # right folder, wrong name
    "Movies/Blade Runner (1982)/blade.runner.1982.1080p.en.srt",  # its subtitle follows
    "Movies/Breaking Bad (2008)/Season 01/Breaking Bad - S01E01 - Pilot.mkv",  # a series in Movies
    "Movies/Unknown Home Video.mkv",  # cannot be identified
    "TV/Show Name (2019)/Season 01/Show Name - S01E01 - Pilot.mkv",  # already right
    "TV/Show Name (2019)/Season 02/Show Name - S01E02 - Second.mkv",  # wrong season folder
    "TV/Show Name (2019)/Show Name - S01E03 - Episode 3.mkv",  # loose in the series folder
    "TV/Show Name (2019)/Show.Name.S01E01.720p.WEB.mkv",  # second copy of S01E01
    "TV/Show Name (2019)/Season 01/Breaking Bad - S01E02.mkv",  # another series' episode
    "TV/Godzilla (2014)/Godzilla.2014.1080p.mkv",  # a movie in TV
    "TV/Trailer Park Boys (2001)/Season 01/trailer.park.boys.s01e02.720p.mkv",  # wrong name
    "TV/Random Stuff/clip0001.mkv",  # cannot be identified
    "Anime/[SubsPlease] Sousou no Frieren - 05 (1080p) [F00DBA12].mkv",  # loose in Anime
    "TV/Frieren/[SubsPlease] Sousou no Frieren - 06 (1080p) [0BADF00D].mkv",  # anime in TV
]

# (relative path, language tag, title) — one-second real videos via lavfi
VIDEOS = [
    ("videos/Real.Movie.2020.1080p.WEB.x264-FIX.mkv", "eng", "English audio"),
    ("videos/Real.Show.S01E01.720p.WEB.x264-FIX.mkv", "jpn", "Japanese audio"),
    ("videos/[Fix] Real Anime - 01 [720p] [00000000].mkv", "jpn", "Japanese audio"),
    ("videos/Real.Film.2021.FRENCH.720p.mp4", "fra", "French audio"),
]


class Refused(SystemExit):
    pass


def _tracked_paths() -> set[Path]:
    try:
        out = subprocess.run(
            ["git", "-C", str(REPO), "ls-files", "-z"],
            check=True,
            capture_output=True,
        ).stdout
    except (OSError, subprocess.CalledProcessError):
        return set()
    return {(REPO / p).resolve() for p in out.decode().split("\0") if p}


def check_target(out: Path) -> None:
    """Refuse unsafe targets. Raises Refused with a reason."""
    out = out.resolve()
    if out == Path(out.anchor):
        raise Refused("refusing to write into a filesystem root")
    if out == REPO or out in REPO.parents:
        raise Refused("refusing to write into the repository root or above it")
    if out.is_relative_to(REPO):
        allowed = (REPO / "testdata").resolve()
        if not out.is_relative_to(allowed):
            raise Refused("inside the repository only testdata/ (gitignored) is allowed")
        tracked = _tracked_paths()
        if any(t == out or t.is_relative_to(out) for t in tracked):
            raise Refused("target contains files tracked by git")
    if out.exists():
        if not out.is_dir():
            raise Refused(f"{out} exists and is not a directory")
        entries = [e for e in os.listdir(out)]
        if entries and MARKER not in entries:
            raise Refused(f"{out} is not empty and was not created by this tool")


def _touch(path: Path, size: int, made: list[str], root: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with open(path, "xb") as f:  # x: never overwrite an existing file
            if size:
                f.truncate(size)
    except FileExistsError:
        return
    made.append(path.relative_to(root).as_posix())


def _make_video(ffmpeg: str, path: Path, lang: str, title: str) -> bool:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        return True
    cmd = [
        ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-n",
        "-f", "lavfi", "-i", "testsrc=size=160x90:rate=10:duration=1",
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=22050:duration=1",
        "-map", "0:v", "-map", "1:a",
        "-c:v", "mpeg4", "-q:v", "10", "-c:a", "aac", "-b:a", "32k",
        "-metadata:s:a:0", f"language={lang}", "-metadata:s:a:0", f"title={title}",
        "-shortest", str(path),
    ]  # fmt: skip
    try:
        subprocess.run(cmd, check=True, capture_output=True, timeout=60)
        return True
    except (OSError, subprocess.SubprocessError):
        return False


# Phase 5 duplicate library (SPEC §8): (path under dups/, width, height, seconds, pattern)
DUP_VIDEOS = [
    ("Movies/Alien (1979)/Alien (1979).mkv", 320, 180, 2, "testsrc"),
    ("Movies/Alien (1979) SD/Alien.1979.DVDRip.mkv", 160, 90, 2, "testsrc2"),
    ("Movies/Home Movie (2004)/Home Movie (2004).mkv", 160, 90, 1, "smptebars"),
    ("Movies/Aliens (1986)/Aliens (1986) - cd1.mkv", 160, 90, 1, "rgbtestsrc"),
    ("Movies/Aliens (1986)/Aliens (1986) - cd2.mkv", 160, 90, 2, "rgbtestsrc"),
]
DUP_COPIES = [("Movies/Home Movie (2004)/Home Movie (2004).mkv", "Movies/Backup/Home Movie (2004).mkv")]
DUP_SIDECARS = [("Movies/Alien (1979) SD/Alien.1979.DVDRip.en.srt", b"1\n00:00:00,000 --> 00:00:01,000\nHello\n"),
                ("Movies/Alien (1979) SD/Alien.1979.DVDRip.nfo", b"<movie><title>Alien</title></movie>\n")]


def _make_dup_video(ffmpeg: str, path: Path, w: int, h: int, secs: int, pattern: str) -> bool:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        return True
    cmd = [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-n",
           "-f", "lavfi", "-i", f"{pattern}=size={w}x{h}:rate=10:duration={secs}",
           "-f", "lavfi", "-i", f"anullsrc=r=48000:cl=stereo:d={secs}",
           "-c:v", "mpeg4", "-q:v", "8", "-c:a", "aac", "-metadata:s:a:0", "language=eng",
           str(path)]  # fmt: skip
    try:
        subprocess.run(cmd, check=True, capture_output=True, timeout=60)
        return True
    except (OSError, subprocess.SubprocessError):
        return False


def build_duplicates(out: Path, made: list[str], *, subtitles: bool = True) -> str:
    """Use tagged program audio. A separate subtitle can require manual review."""
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        return "skipped (ffmpeg not found)"
    root = out / "dups"
    for rel, w, h, secs, pat in DUP_VIDEOS:
        if not (root / rel).exists():
            if not _make_dup_video(ffmpeg, root / rel, w, h, secs, pat):
                return "failed"
            made.append((root / rel).relative_to(out).as_posix())
    for src, dst in DUP_COPIES:
        d = root / dst
        if not d.exists():
            d.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(root / src, d)
            made.append(d.relative_to(out).as_posix())
    for rel, data in DUP_SIDECARS:
        if not subtitles and rel.endswith(".srt"):
            continue
        p = root / rel
        if not p.exists():
            p.write_bytes(data)
            made.append(p.relative_to(out).as_posix())
    return "made"


def scale_paths() -> list[str]:
    paths = [
        f"scale/Huge Show (2001)/Season {s:02d}/Huge Show - S{s:02d}E{e:03d}.mkv"
        for s in range(1, 21)
        for e in range(1, 51)
    ]
    paths += [f"scale/library/Series {n:03d} (2000)/Season 01/Series {n:03d} - S01E01.mkv" for n in range(1, 501)]
    return paths


def anime_scale_paths() -> list[str]:
    """SPEC §15 Phase 4: 1,000 episodes of one anime (absolute numbers, fansub style). With
    the real dataset sample, One Piece maps to 20+ TMDB seasons with zero source calls."""
    return [f"anime-scale/One Piece/[Group] One Piece - {n:04d} [1080p].mkv" for n in range(1, 1001)]


def build(out: Path, *, video: bool = True, scale: bool = False, messy: bool = False,
          anime_scale: bool = False, duplicates: bool = False) -> dict:
    check_target(out)
    out.mkdir(parents=True, exist_ok=True)
    (out / MARKER).touch(exist_ok=True)
    made: list[str] = []
    groups = {"movies": MOVIES, "tv": TV, "anime": ANIME}
    for group, names in groups.items():
        for rel in names:
            _touch(out / "staging" / group / rel, 1024, made, out)
    for rel in JUNK:
        _touch(out / "staging" / rel, 64, made, out)
    if scale:
        for rel in scale_paths():
            _touch(out / rel, 0, made, out)
    if messy:
        for rel in MESSY:
            _touch(out / "messy" / rel, 2048, made, out)
    if anime_scale:
        for rel in anime_scale_paths():
            _touch(out / rel, 0, made, out)
    dup_note = build_duplicates(out, made) if duplicates else "not requested"
    videos: list[str] = []
    video_note = "skipped (--no-video)"
    if video:
        ffmpeg = shutil.which("ffmpeg")
        if ffmpeg is None:
            video_note = "skipped (ffmpeg not found)"
        else:
            ok = all(_make_video(ffmpeg, out / "staging" / rel, lang, t) for rel, lang, t in VIDEOS)
            videos = [f"staging/{rel}" for rel, _, _ in VIDEOS]
            video_note = "made" if ok else "failed"
    manifest = {
        "files": sorted(made),
        "videos": videos,
        "video_status": video_note,
        "video_languages": {f"staging/{r}": lang for r, lang, _ in VIDEOS} if videos else {},
        "scale": scale,
        "messy": messy,
        "anime_scale": anime_scale,
        "duplicates": dup_note,
    }
    mpath = out / "manifest.json"
    tmp = out / ".manifest.json.tmp"
    tmp.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    os.replace(tmp, mpath)
    return manifest


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("out_dir", type=Path)
    ap.add_argument("--no-video", action="store_true", help="skip the ffmpeg-generated videos")
    ap.add_argument("--scale", action="store_true", help="add the 1,000-episode and 500-series fixtures")
    ap.add_argument("--messy", action="store_true", help="add the messy-library fixture (messy/)")
    ap.add_argument("--anime-scale", action="store_true",
                    help="add 1,000 anime episodes with absolute numbers (anime-scale/)")
    ap.add_argument("--duplicates", action="store_true",
                    help="add the Phase 5 duplicate library (dups/, needs ffmpeg)")
    args = ap.parse_args(argv)
    try:
        m = build(args.out_dir, video=not args.no_video, scale=args.scale, messy=args.messy,
                  anime_scale=args.anime_scale, duplicates=args.duplicates)
    except Refused as e:
        print(f"make_fixtures: {e.code}", file=sys.stderr)
        return 2
    print(f"make_fixtures: {len(m['files'])} new files, videos {m['video_status']}, in {args.out_dir}")
    return 1 if "failed" in (m["video_status"], m["duplicates"]) else 0


if __name__ == "__main__":
    sys.exit(main())
