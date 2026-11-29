"""Speech language detection engines behind one small interface.

`Detector.detect(path, track, duration)` decodes up to three 30-second windows of one audio
track with ffmpeg (a short-lived low-priority subprocess, 16 kHz mono), and returns the most
likely language with a confidence. The Whisper engine runs the model's first decoder step,
exactly what Whisper's own language detection does: the softmax over the language tokens
gives each language's probability, and the same step's "no speech" token gives the chance
that the window holds no speech. Confidence = P(language) x (1 - P(no speech)), averaged
over the windows. numpy and onnxruntime are imported here only, on first use.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from mediamaster.organize.language import normalize

SAMPLE_RATE = 16000
WINDOW_SECONDS = 30

# Whisper's language codes (ISO 639-1, plus "haw" and "jw") -> ISO 639-3.
WHISPER_TO_639_3 = {
    "af": "afr", "am": "amh", "ar": "ara", "as": "asm", "az": "aze", "ba": "bak", "be": "bel",
    "bg": "bul", "bn": "ben", "bo": "bod", "br": "bre", "bs": "bos", "ca": "cat", "cs": "ces",
    "cy": "cym", "da": "dan", "de": "deu", "el": "ell", "en": "eng", "es": "spa", "et": "est",
    "eu": "eus", "fa": "fas", "fi": "fin", "fo": "fao", "fr": "fra", "gl": "glg", "gu": "guj",
    "ha": "hau", "haw": "haw", "he": "heb", "hi": "hin", "hr": "hrv", "ht": "hat", "hu": "hun",
    "hy": "hye", "id": "ind", "is": "isl", "it": "ita", "ja": "jpn", "jw": "jav", "ka": "kat",
    "kk": "kaz", "km": "khm", "kn": "kan", "ko": "kor", "la": "lat", "lb": "ltz", "ln": "lin",
    "lo": "lao", "lt": "lit", "lv": "lav", "mg": "mlg", "mi": "mri", "mk": "mkd", "ml": "mal",
    "mn": "mon", "mr": "mar", "ms": "msa", "mt": "mlt", "my": "mya", "ne": "nep", "nl": "nld",
    "nn": "nno", "no": "nor", "oc": "oci", "pa": "pan", "pl": "pol", "ps": "pus", "pt": "por",
    "ro": "ron", "ru": "rus", "sa": "san", "sd": "snd", "si": "sin", "sk": "slk", "sl": "slv",
    "sn": "sna", "so": "som", "sq": "sqi", "sr": "srp", "su": "sun", "sv": "swe", "sw": "swa",
    "ta": "tam", "te": "tel", "tg": "tgk", "th": "tha", "tk": "tuk", "tl": "tgl", "tr": "tur",
    "tt": "tat", "uk": "ukr", "ur": "urd", "uz": "uzb", "vi": "vie", "yi": "yid", "yo": "yor",
    "zh": "zho",
}  # fmt: skip


@dataclass
class Detection:
    language: str | None  # ISO 639-3 of the best guess (None when nothing could be heard)
    confidence: float  # 0..1
    p_language: float = 0.0  # mean language probability of the best guess
    no_speech: float = 1.0  # mean "no speech" probability
    windows: int = 0
    top: list[tuple[str, float]] = field(default_factory=list)  # (639-3, mean probability)


class Detector(Protocol):
    engine: str  # stored with each result, e.g. "whisper-tiny-onnx"

    def detect(self, path: str, track: int, duration: float | None) -> Detection: ...

    def close(self) -> None: ...


def window_starts(duration: float | None) -> list[float]:
    """Up to three windows: one from the start for short files, else at 10 %, 45 %, 80 %."""
    if not duration or duration <= 3 * WINDOW_SECONDS:
        return [0.0]
    return [round(duration * f, 2) for f in (0.10, 0.45, 0.80)]


def decode_window(path: str, track: int, start: float, ffmpeg: str = "ffmpeg") -> bytes:
    """16 kHz mono signed 16-bit PCM of one window of audio track `track` (0-based)."""
    from mediamaster.media import _low_priority

    cmd = [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-ss", f"{start:.2f}",
           "-i", path, "-map", f"0:a:{track}", "-t", str(WINDOW_SECONDS), "-vn", "-sn", "-dn",
           "-ac", "1", "-ar", str(SAMPLE_RATE), "-f", "s16le", "-"]
    cp = subprocess.run(cmd, capture_output=True, timeout=120, preexec_fn=_low_priority,
                        check=False)
    if cp.returncode != 0:
        raise RuntimeError("The audio track could not be decoded.")
    return cp.stdout


class WhisperOnnxDetector:
    """Whisper tiny (multilingual) ONNX export from k2-fsa/sherpa-onnx, run with onnxruntime
    on one CPU thread. Holds about 150 MB while loaded; the worker closes it when idle."""

    engine = "whisper-tiny-onnx"

    def __init__(self, encoder: Path, decoder: Path, ffmpeg: str = "ffmpeg") -> None:
        import numpy as np
        import onnxruntime as ort

        self.np = np
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 1
        opts.inter_op_num_threads = 1
        opts.log_severity_level = 3
        # Measured 2026-11-28: with ORT's memory arena the process grew to ~850 MB after a few
        # detections; without it the peak stays about 290 MB above idle (model ~200 MB plus
        # one 30 s window). Basic graph optimization is as fast here and no larger.
        opts.enable_cpu_mem_arena = False
        opts.enable_mem_pattern = False
        opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_BASIC
        opts.add_session_config_entry("session.disable_prepacking", "1")
        self.enc = ort.InferenceSession(str(encoder), opts, providers=["CPUExecutionProvider"])
        self.dec = ort.InferenceSession(str(decoder), opts, providers=["CPUExecutionProvider"])
        meta = self.enc.get_modelmeta().custom_metadata_map
        self.codes = meta["all_language_codes"].split(",")
        self.lang_tokens = np.array([int(x) for x in meta["all_language_tokens"].split(",")])
        self.sot = int(meta["sot"])
        self.no_speech_token = int(meta["no_speech"])
        self.n_mels = int(meta["n_mels"])
        self.n_text_layer = int(meta["n_text_layer"])
        self.n_text_ctx = int(meta["n_text_ctx"])
        self.n_text_state = int(meta["n_text_state"])
        self.frames = 2 * int(meta["n_audio_ctx"])  # 3000 mel frames = 30 s
        self.filters = _mel_filters(np, SAMPLE_RATE, 400, self.n_mels)
        self.ffmpeg = ffmpeg

    def close(self) -> None:
        self.enc = self.dec = None  # type: ignore[assignment]
        release_memory()

    def _log_mel(self, audio):
        """Whisper's log-mel spectrogram: 25 ms Hann windows every 10 ms, 80 Slaney mel bands,
        log10, floor at max - 8, scaled to about [-1, 1]; padded to 30 s."""
        np = self.np
        n_fft, hop = 400, 160
        a = np.concatenate([audio.astype(np.float32),
                            np.zeros(SAMPLE_RATE * WINDOW_SECONDS, np.float32)])
        a = np.pad(a, n_fft // 2, mode="reflect")
        window = (0.5 - 0.5 * np.cos(2 * np.pi * np.arange(n_fft) / n_fft)).astype(np.float32)
        n_frames = 1 + (len(a) - n_fft) // hop
        frames = np.lib.stride_tricks.sliding_window_view(a, n_fft)[::hop][:n_frames]
        power = np.abs(np.fft.rfft(frames * window, axis=1)) ** 2
        power = power[:-1].T  # Whisper drops the last frame
        mel = np.log10(np.maximum(self.filters @ power, 1e-10))
        mel = np.maximum(mel, mel.max() - 8.0)
        mel = (mel + 4.0) / 4.0
        return mel[:, : self.frames].astype(np.float32)

    def probabilities(self, audio):
        """(language probabilities over self.codes, P(no speech)) for one window of audio."""
        np = self.np
        mel = self._log_mel(audio)[None]
        k, v = self.enc.run(None, {"mel": mel})
        cache = np.zeros((self.n_text_layer, 1, self.n_text_ctx, self.n_text_state), np.float32)
        logits = self.dec.run(None, {
            "tokens": np.array([[self.sot]], np.int64),
            "in_n_layer_self_k_cache": cache, "in_n_layer_self_v_cache": cache,
            "n_layer_cross_k": k, "n_layer_cross_v": v,
            "offset": np.array([0], np.int64),
        })[0][0, -1].astype(np.float64)
        full = np.exp(logits - logits.max())
        full /= full.sum()
        lang = logits[self.lang_tokens]
        p = np.exp(lang - lang.max())
        p /= p.sum()
        return p, float(full[self.no_speech_token])

    def detect(self, path: str, track: int, duration: float | None) -> Detection:
        np = self.np
        probs, no_speech, n = None, 0.0, 0
        for start in window_starts(duration):
            raw = decode_window(path, track, start, self.ffmpeg)
            audio = np.frombuffer(raw, np.int16).astype(np.float32) / 32768.0
            if audio.size < SAMPLE_RATE:  # under a second of audio in this window
                continue
            p, ns = self.probabilities(audio)
            probs = p if probs is None else probs + p
            no_speech += ns
            n += 1
        if not n:
            return Detection(None, 0.0, windows=0)
        probs = probs / n
        no_speech /= n
        order = np.argsort(-probs)[:3]
        top = [(WHISPER_TO_639_3.get(self.codes[i], self.codes[i]), round(float(probs[i]), 4))
               for i in order]
        best = int(order[0])
        p_best = float(probs[best])
        lang = normalize(WHISPER_TO_639_3.get(self.codes[best])) or \
            WHISPER_TO_639_3.get(self.codes[best])
        return Detection(lang, round(p_best * (1.0 - no_speech), 4), round(p_best, 4),
                         round(no_speech, 4), n, top)


def release_memory() -> None:
    """Give freed model memory back to the system (glibc keeps it otherwise): after the
    model is unloaded the process returns to about its idle size."""
    import gc

    gc.collect()
    try:
        import ctypes

        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except (OSError, AttributeError):  # not glibc: nothing to do
        pass


def _mel_filters(np, sr: int, n_fft: int, n_mels: int):
    """Slaney-style mel filter bank (the one Whisper was trained with), area-normalized."""

    def hz_to_mel(f):
        f = np.asarray(f, dtype=np.float64)
        lin = f / (200.0 / 3)
        logstep = np.log(6.4) / 27.0
        return np.where(f >= 1000.0, 15.0 + np.log(np.maximum(f, 1e-9) / 1000.0) / logstep, lin)

    def mel_to_hz(m):
        m = np.asarray(m, dtype=np.float64)
        logstep = np.log(6.4) / 27.0
        return np.where(m >= 15.0, 1000.0 * np.exp(logstep * (m - 15.0)), m * (200.0 / 3))

    fft_freqs = np.linspace(0, sr / 2, n_fft // 2 + 1)
    mel_f = mel_to_hz(np.linspace(hz_to_mel(0.0), hz_to_mel(sr / 2), n_mels + 2))
    fdiff = np.diff(mel_f)
    ramps = mel_f[:, None] - fft_freqs[None, :]
    lower = -ramps[:-2] / fdiff[:-1, None]
    upper = ramps[2:] / fdiff[1:, None]
    weights = np.maximum(0.0, np.minimum(lower, upper))
    weights *= (2.0 / (mel_f[2:] - mel_f[:-2]))[:, None]
    return weights.astype(np.float32)


def load_whisper(models_dir: Path) -> WhisperOnnxDetector:
    from mediamaster.media import tool
    from mediamaster.speech.model import model_files

    files = model_files(models_dir)
    return WhisperOnnxDetector(files["encoder"], files["decoder"], tool("ffmpeg") or "ffmpeg")
