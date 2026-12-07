"""Opt-in spoken-language detection for untagged audio tracks (SPEC §7, Phase 7).

Off by default. Nothing in this package imports numpy or onnxruntime at module level: they
are an optional extra (`uv sync --extra speech`), loaded only by the engine when the worker
has work and the user turned detection on. A detected language is stored as *detected*, with
its confidence, beside the file's real tags; it never replaces a real tag and the media file
is never modified.

Engine: Whisper tiny (multilingual) as ONNX, run with onnxruntime. SPEC §7 names
faster-whisper; its models are hosted only on huggingface.co, which this build could not
reach, so the engine sits behind `engine.Detector` and the Whisper ONNX export published on
GitHub releases (k2-fsa/sherpa-onnx) is used instead (see session-notes.md, Deviations).
"""

from __future__ import annotations

import importlib.util

SETTING = "speech_detect"  # bool, default True (settings_store.DEFAULTS)
# A detection is stored as a language only at or above this confidence (language probability
# times the chance that the window holds speech). Below it the track is "unsure".
MIN_CONFIDENCE = 0.6


def packages_missing() -> list[str]:
    """The optional packages that are not installed (checked without importing them)."""
    return [m for m in ("numpy", "onnxruntime") if importlib.util.find_spec(m) is None]
