"""The speech model: where it lives, whether it is ready, and the one-time download.

The archive (Whisper tiny exported to ONNX by k2-fsa/sherpa-onnx, GitHub release asset) is
fetched through the scheduler (SPEC §5.7) into <models_dir>/.download, checked against a
pinned sha256, and only the two int8 model files are extracted (members named exactly, each
checked against its own sha256). The archive is then removed through the executor's
`discard_app_file` (SPEC §13 rule 2). About 116 MB to download, about 103 MB kept.
"""

from __future__ import annotations

import hashlib
import logging
import os
import tarfile
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class ModelSpec:
    name: str
    folder: str
    archive_sha256: str
    archive_bytes: int
    members: dict[str, tuple[str, int]]  # archive member -> (sha256, bytes)

    @property
    def kept_bytes(self) -> int:
        return sum(n for _h, n in self.members.values())


WHISPER_TINY = ModelSpec(
    name="Whisper tiny (multilingual, ONNX int8)",
    folder="whisper-tiny",
    archive_sha256="c46116994e539aa165266d96b325252728429c12535eb9d8b6a2b10f129e66b1",
    archive_bytes=116_204_861,
    members={
        "sherpa-onnx-whisper-tiny/tiny-encoder.int8.onnx":
            ("d24fb083ae3b1041fc24e97971d60e280c9342201fbb67b0ab428a8b4a51a434", 12_937_772),
        "sherpa-onnx-whisper-tiny/tiny-decoder.int8.onnx":
            ("d2fece8dd42771f1df975c6c0445770d0c292bf7547c2cae04a6c0cc57540925", 89_855_401),
    },
)

STATE_KEY = "speech_model"  # setting: {"status", "message", "at"}


def model_dir(models_dir: Path, spec: ModelSpec = WHISPER_TINY) -> Path:
    return Path(models_dir) / spec.folder


def model_files(models_dir: Path, spec: ModelSpec = WHISPER_TINY) -> dict[str, Path]:
    d = model_dir(models_dir, spec)
    return {"encoder": d / Path(next(m for m in spec.members if "encoder" in m)).name,
            "decoder": d / Path(next(m for m in spec.members if "decoder" in m)).name}


def is_ready(models_dir: Path, spec: ModelSpec = WHISPER_TINY) -> bool:
    """Both files present with their expected sizes (the hash was checked when written)."""
    d = model_dir(models_dir, spec)
    for member, (_h, size) in spec.members.items():
        p = d / Path(member).name
        try:
            if p.stat().st_size != size:
                return False
        except OSError:
            return False
    return True


def size_text(spec: ModelSpec = WHISPER_TINY) -> str:
    return (f"{spec.archive_bytes / 1e6:.0f} MB download once, "
            f"{spec.kept_bytes / 1e6:.0f} MB kept in your config folder")


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def extract(archive: Path, models_dir: Path, spec: ModelSpec = WHISPER_TINY) -> None:
    """Check the archive, then stream out only the named members, each checked by hash.

    Members are written to hidden partial names and linked into place (never overwriting);
    nothing else from the archive touches the disk."""
    if _sha256(archive) != spec.archive_sha256:
        raise ValueError("The downloaded speech model is not the expected file; it was not used.")
    d = model_dir(models_dir, spec)
    d.mkdir(parents=True, exist_ok=True)
    wanted = dict(spec.members)
    from mediamaster.duplicates.executor import discard_partial

    with tarfile.open(archive, "r|bz2") as tf:
        for info in tf:
            if info.name not in wanted:
                continue
            sha, size = wanted.pop(info.name)
            if not info.isfile() or info.size != size:
                raise ValueError("The speech model archive has an unexpected layout.")
            final = d / Path(info.name).name
            tmp = d / f".{final.name}.mm-partial"
            src = tf.extractfile(info)
            assert src is not None
            h = hashlib.sha256()
            try:
                with open(tmp, "xb") as out:
                    for chunk in iter(lambda: src.read(1 << 20), b""):
                        h.update(chunk)
                        out.write(chunk)
                if h.hexdigest() != sha:
                    raise ValueError("A speech model file did not match its checksum.")
                if final.exists():  # a ready copy from an earlier run: never overwritten
                    if final.stat().st_size != size:
                        raise ValueError(f"{final} exists and is not the expected file.")
                else:
                    os.link(tmp, final)
            finally:
                if tmp.exists():
                    discard_partial(tmp)
    if wanted:
        raise ValueError("The speech model archive is missing files.")


def _download_path(models_dir: Path) -> Path:
    d = Path(models_dir) / ".download"
    d.mkdir(parents=True, exist_ok=True)
    return d / "speech-model.tar.bz2.download"


def remove_download(models_dir: Path) -> None:
    p = _download_path(models_dir)
    from mediamaster.duplicates.executor import discard_app_file

    discard_app_file(p, p.parent, (".download",))


async def ensure(scheduler, models_dir: Path, url: str, spec: ModelSpec = WHISPER_TINY) -> str:
    """Download and unpack the model when it is not ready. One attempt; raises on failure
    (SourceError from the scheduler, ValueError for a wrong file). Returns "ready" or
    "downloaded"."""
    import asyncio

    if is_ready(models_dir, spec):
        return "ready"
    dest = _download_path(models_dir)
    try:
        await scheduler.download("speechmodel", url, str(dest),
                                 max_bytes=spec.archive_bytes + 1024)
        await asyncio.to_thread(extract, dest, models_dir, spec)
    finally:
        if dest.exists():
            remove_download(models_dir)
    if not is_ready(models_dir, spec):
        raise ValueError("The speech model could not be unpacked.")
    return "downloaded"
