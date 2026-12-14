"""Generated fixtures for tests/test_compress_quality.py (Phase 9, rule set of Jalon's
2026-11-29T17:35Z request: compression must not lose frames, frame rate or picture quality).

Small and short on purpose (the check runs on 2 CPUs): 320x240 or 160x120, 2 to 5 s, built
with encoders both ffmpeg 4.4 and 6.1 have (libx264, mpeg4, ffv1). Never real media."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import compress_util as cu

NOISY = "mandelbrot=s={size}:r={rate},noise=alls=12:allf=t"


def ff(*args: str, cwd: Path | None = None) -> None:
    cp = subprocess.run([cu.FFMPEG, "-hide_banner", "-nostdin", "-v", "error", "-y", *args], cwd=cwd,
                        capture_output=True, text=True, check=False)
    if cp.returncode != 0:
        raise RuntimeError(f"ffmpeg failed: {' '.join(args)}\n{cp.stderr[-1500:]}")


def probe_video(p: Path | str) -> dict:
    cp = subprocess.run([cu.FFPROBE, "-v", "error", "-select_streams", "V:0", "-show_streams", "-of", "json",
                         str(p)], capture_output=True, text=True, check=True)
    return (json.loads(cp.stdout).get("streams") or [{}])[0]


def frame_times(p: Path | str) -> list[float]:
    """Every decoded frame's presentation time, sorted (what a player shows, and when)."""
    cp = subprocess.run([cu.FFPROBE, "-v", "error", "-select_streams", "V:0", "-show_entries",
                         "frame=pts_time,best_effort_timestamp_time", "-of", "json", str(p)],
                        capture_output=True, text=True, check=True)
    out = []
    for f in json.loads(cp.stdout).get("frames") or []:
        t = f.get("pts_time", f.get("best_effort_timestamp_time"))
        out.append(float(t))
    return sorted(out)


def decoded_frames(p: Path | str) -> int:
    cp = subprocess.run([cu.FFPROBE, "-v", "error", "-count_frames", "-select_streams", "V:0", "-show_entries",
                         "stream=nb_read_frames", "-of", "csv=p=0", str(p)], capture_output=True, text=True,
                        check=True)
    return int(cp.stdout.strip().split(",")[0])


def rotation(p: Path | str) -> int:
    s = probe_video(p)
    for sd in s.get("side_data_list") or []:
        if "rotation" in sd:
            return int(round(float(sd["rotation"]))) % 360
    tag = (s.get("tags") or {}).get("rotate")
    return (-int(tag)) % 360 if tag not in (None, "") else 0


H264 = cu.H264


class Store:
    """Builds each fixture once per test module into `base`; `copy` puts one into a library
    folder with old file times (the 15-minute rule)."""

    def __init__(self, base: Path) -> None:
        self.base = base
        self.base.mkdir(parents=True, exist_ok=True)
        self.built: dict[str, Path] = {}

    def path(self, name: str) -> Path:
        if name not in self.built:
            self.built[name] = getattr(self, "_" + name)()
        return self.built[name]

    def copy(self, name: str, folder: Path, as_name: str | None = None) -> Path:
        src = self.path(name)
        folder.mkdir(parents=True, exist_ok=True)
        dst = folder / (as_name or src.name)
        shutil.copy2(src, dst)
        cu.age(dst)
        return dst

    # --- the fixtures --------------------------------------------------------------------------

    def _many(self) -> Path:
        """120 frames (5 s at 24 fps, 160x120): one frame is less than 1 %, the tolerance the
        old check allowed."""
        p = self.base / "Many Frames (2001).mkv"
        ff("-f", "lavfi", "-i", NOISY.format(size="160x120", rate=24), *H264, "-t", "5", str(p))
        return p

    def _small(self) -> Path:
        """48 frames (2 s at 24 fps, 160x120): the clip the broken encodes start from."""
        p = self.base / "Small Clip (2003).mkv"
        ff("-f", "lavfi", "-i", NOISY.format(size="160x120", rate=24), *H264, "-t", "2", str(p))
        return p

    def _vfr(self) -> Path:
        """Variable frame rate: 24 frames at 24 fps, then 24 at 30 fps (1.8 s), in MP4, whose
        default in ffmpeg is a constant rate (frames were duplicated or dropped to fit it)."""
        p = self.base / "Phone Clip VFR (2016).mp4"
        ff("-f", "lavfi", "-i", NOISY.format(size="320x240", rate=24) + ",settb=1/120,"
           "setpts='if(lt(N,24),N*5,120+(N-24)*4)'", "-frames:v", "48", *H264, "-vsync", "passthrough",
           "-enc_time_base:v", "1/120", str(p))
        times = frame_times(p)
        want = [n / 24 for n in range(24)] + [1 + n / 30 for n in range(24)]
        if len(times) != 48 or max(abs(a - b) for a, b in zip(times, want)) > 0.001:
            raise AssertionError(f"the VFR fixture came out wrong on this ffmpeg: {times}")
        return p

    def _nvop(self) -> Path:
        """An AVI with one MPEG-4 N-VOP (a "not coded" placeholder packet, as packed-bitstream
        and drop-frame AVIs carry): 49 packets, 48 decoded frames."""
        raw = self.base / "nvop.m4v"
        ff("-f", "lavfi", "-t", "2", "-i", NOISY.format(size="320x240", rate=24), "-c:v", "mpeg4", "-q:v", "2",
           "-bf", "0", "-g", "300", "-f", "m4v", str(raw))
        data = raw.read_bytes()
        starts = [i for i in range(len(data) - 3) if data[i:i + 4] == b"\x00\x00\x01\xb6"]
        # vop_coding_type P (01), modulo_time_base 0, marker 1, vop_time_increment (5 bits for a
        # time base of 1/24) 00111, marker 1, vop_coded 0, then stuffing 01111.
        nvop = b"\x00\x00\x01\xb6" + int("0101" + "00111" + "10" + "01111", 2).to_bytes(2, "big")
        cut = starts[6]
        (self.base / "nvop2.m4v").write_bytes(data[:cut] + nvop + data[cut:])
        p = self.base / "Placeholder Frame (1998).avi"
        ff("-r", "24", "-i", "nvop2.m4v", "-c", "copy", str(p), cwd=self.base)
        return p

    def _tagged(self) -> Path:
        p = self.base / "Tagged Colour (2012).mkv"
        ff("-f", "lavfi", "-t", "2", "-i", NOISY.format(size="320x240", rate=24), *H264,
           "-vf", "setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709",
           "-color_primaries", "bt709",
           "-color_trc", "bt709", "-colorspace", "bt709", "-color_range", "tv", "-t", "2", str(p))
        return p

    def _ten(self) -> Path:
        p = self.base / "Ten Bit Master (2018).mkv"
        ff("-f", "lavfi", "-t", "2", "-i", NOISY.format(size="320x240", rate=24), "-c:v", "ffv1",
           "-pix_fmt", "yuv420p10le", "-t", "2", str(p))
        return p

    def _four22(self) -> Path:
        p = self.base / "Studio Master 422 (2017).mkv"
        ff("-f", "lavfi", "-t", "2", "-i", NOISY.format(size="320x240", rate=24), "-c:v", "ffv1",
           "-pix_fmt", "yuv422p", "-t", "2", str(p))
        return p

    def _full(self) -> Path:
        """Full range (PC levels, yuvj420p), as many phones and MJPEG cameras record."""
        p = self.base / "Full Range Phone (2019).mp4"
        ff("-f", "lavfi", "-t", "2", "-i", NOISY.format(size="320x240", rate=24), "-c:v", "libx264",
           "-preset", "ultrafast", "-qp", "12", "-pix_fmt", "yuvj420p", "-t", "2", str(p))
        return p

    def _rotated(self) -> Path:
        """A phone video stored sideways with a 90° display rotation. 6.1 sets it with the input
        option -display_rotation, 4.4 with the stream tag rotate."""
        plain = self.base / "plain.mp4"
        ff("-f", "lavfi", "-t", "2", "-i", NOISY.format(size="320x240", rate=24), *H264, "-t", "2", str(plain))
        p = self.base / "Sideways Phone (2020).mp4"
        try:
            ff("-display_rotation", "90", "-i", str(plain), "-c", "copy", str(p))
        except RuntimeError:
            ff("-i", str(plain), "-c", "copy", "-metadata:s:v:0", "rotate=90", str(p))
        return p
