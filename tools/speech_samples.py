#!/usr/bin/env python3
"""Generated speech samples for the Phase 7 check (SPEC §15: "detection test on generated
speech samples"). Never real media.

English is spoken by ffmpeg's `flite` source filter (English voices only); German, French and
Italian by espeak-ng, loaded from the `espeakng-loader` wheel (library + voice data, no system
install; dependency group `speech-test`). Each sample becomes the audio track of a small
fixture video whose audio is untagged or tagged `und`.

Languages and lengths were measured before they were asserted (2026-11-28, Whisper tiny ONNX
int8, one 30 s window): flite English 0.99; espeak German 0.93, French 0.95, Italian 0.91
language probability on about 20 s passages. espeak's Spanish, Portuguese, Russian and Polish
voices were NOT recognised reliably (top guess wrong or under 0.4), so they are not used.

Usage: speech_samples.py OUT_DIR  → writes the videos and prints a JSON manifest.
"""

from __future__ import annotations

import ctypes
import json
import os
import shutil
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

TEXTS = {
    "eng": ("Good morning and welcome. Today is a beautiful day, and we are taking the train to "
            "London to visit our friends. In the afternoon we walk together in the park, drink a "
            "cup of coffee and eat a piece of cake. After that we visit the museum, because there "
            "is a new exhibition about the history of the city. In the evening we cook dinner "
            "together and talk about work, family and our plans for the summer."),
    "deu": ("Guten Morgen und herzlich willkommen. Heute ist ein schöner Tag, und wir fahren mit "
            "dem Zug nach Berlin, um unsere Freunde zu besuchen. Am Nachmittag gehen wir zusammen "
            "in den Park, trinken Kaffee und essen ein Stück Kuchen. Danach besuchen wir das "
            "Museum, weil dort eine neue Ausstellung über die Geschichte der Stadt gezeigt wird. "
            "Am Abend kochen wir gemeinsam und sprechen über die Arbeit, die Familie und die "
            "Pläne für den Sommer."),
    "fra": ("Bonjour et bienvenue à tous. Aujourd'hui il fait très beau, et nous prenons le train "
            "pour Paris afin de rendre visite à nos amis. L'après-midi, nous nous promenons "
            "ensemble dans le parc, nous buvons un café et nous mangeons un morceau de gâteau. "
            "Ensuite, nous visitons le musée, parce qu'il y a une nouvelle exposition sur "
            "l'histoire de la ville. Le soir, nous cuisinons ensemble et nous parlons du travail, "
            "de la famille et des projets pour l'été."),
    "ita": ("Buongiorno e benvenuti. Oggi è una bella giornata, e prendiamo il treno per Roma per "
            "andare a trovare i nostri amici. Nel pomeriggio facciamo una passeggiata nel parco, "
            "beviamo un caffè e mangiamo una fetta di torta. Poi visitiamo il museo, perché c'è "
            "una nuova mostra sulla storia della città. La sera cuciniamo insieme e parliamo del "
            "lavoro, della famiglia e dei progetti per l'estate."),
}
ESPEAK_VOICE = {"deu": "de", "fra": "fr", "ita": "it"}


class Espeak:
    """espeak-ng through ctypes, synthesising into memory (AUDIO_OUTPUT_RETRIEVAL)."""

    def __init__(self) -> None:
        import espeakng_loader as el

        self.lib = ctypes.CDLL(el.get_library_path())
        # espeak-ng keeps its data path in a fixed 160-byte buffer: a long venv path is cut
        # off and the voices are not found, so a short symlink is used.
        self._tmp = tempfile.mkdtemp(prefix="mmes")
        short = os.path.join(self._tmp, "d")
        os.symlink(el.get_data_path(), short)
        self.lib.espeak_Initialize.restype = ctypes.c_int
        self.lib.espeak_Initialize.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_char_p,
                                               ctypes.c_int]
        self.rate = self.lib.espeak_Initialize(1, 0, short.encode(), 0)
        if self.rate <= 0:
            raise RuntimeError("espeak-ng could not start")
        self._chunks: list[bytes] = []
        cb_type = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.POINTER(ctypes.c_short), ctypes.c_int,
                                   ctypes.c_void_p)

        def _cb(wav, n, _events):
            if wav and n > 0:
                self._chunks.append(ctypes.string_at(wav, n * 2))
            return 0

        self._cb = cb_type(_cb)  # keep a reference
        self.lib.espeak_SetSynthCallback(self._cb)

    def synth(self, voice: str, text: str, out: Path) -> float:
        self._chunks.clear()
        if self.lib.espeak_SetVoiceByName(voice.encode()) != 0:
            raise RuntimeError(f"espeak-ng has no voice {voice!r}")
        b = text.encode("utf-8")
        self.lib.espeak_Synth(ctypes.c_char_p(b), ctypes.c_size_t(len(b) + 1), 0, 1, 0, 1,
                              None, None)
        self.lib.espeak_Synchronize()
        pcm = b"".join(self._chunks)
        with wave.open(str(out), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(self.rate)
            w.writeframes(pcm)
        return len(pcm) / 2 / self.rate

    def close(self) -> None:
        shutil.rmtree(self._tmp, ignore_errors=True)


def flite(text: str, out: Path) -> None:
    tf = out.with_suffix(".txt")
    tf.write_text(text, encoding="utf-8")
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
                    f"flite=textfile={tf}:voice=slt", str(out)], check=True)
    tf.unlink()


def video(audio: list[Path], tags: list[str | None], out: Path) -> None:
    """A small video (black frames) with the given audio tracks; a tag of None leaves the
    track untagged, "und" writes the undetermined tag."""
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
           "color=c=black:s=160x90:r=5"]
    for a in audio:
        cmd += ["-i", str(a)]
    cmd += ["-map", "0:v"]
    for i in range(len(audio)):
        cmd += ["-map", f"{i + 1}:a"]
    cmd += ["-shortest", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-b:a", "64k"]
    for i, t in enumerate(tags):
        if t is not None:
            cmd += [f"-metadata:s:a:{i}", f"language={t}"]
    cmd.append(str(out))
    subprocess.run(cmd, check=True)


def build(out_dir: Path) -> list[dict]:
    """Writes the fixture videos into out_dir/New (a staging folder) and returns the manifest:
    one entry per file with the expected result for each audio track."""
    new = out_dir / "New"
    new.mkdir(parents=True, exist_ok=True)
    wavs = out_dir / "wav"
    wavs.mkdir(exist_ok=True)
    es = Espeak()
    try:
        flite(TEXTS["eng"], wavs / "eng.wav")
        for lang, voice in ESPEAK_VOICE.items():
            es.synth(voice, TEXTS[lang], wavs / f"{lang}.wav")
    finally:
        es.close()
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
                    "anoisesrc=d=20:a=0.3:seed=7", str(wavs / "noise.wav")], check=True)
    files = [
        ("Harbour Lights (2019).mkv", ["eng"], [None], [("detect", "eng")]),
        ("Der Zug nach Berlin (2018).mkv", ["deu"], ["und"], [("detect", "deu")]),
        ("Un Train pour Paris (2017).mkv", ["fra"], [None], [("detect", "fra")]),
        ("Un Treno per Roma (2016).mkv", ["ita"], ["und"], [("detect", "ita")]),
        # a real tag is never replaced: track 0 is tagged fra (skipped), track 1 untagged deu
        ("Two Tracks (2015).mkv", ["fra", "deu"], ["fra", None], [("tagged", "fra"), ("detect", "deu")]),
        # noise is not speech: no language is stored
        ("Static Noise (2014).mkv", ["noise"], [None], [("unsure", None)]),
    ]
    manifest = []
    for name, srcs, tags, expect in files:
        video([wavs / f"{s}.wav" for s in srcs], tags, new / name)
        manifest.append({"name": name, "path": str(new / name), "tags": tags,
                         "expect": [{"track": i, "kind": k, "language": lang}
                                    for i, (k, lang) in enumerate(expect)]})
    shutil.rmtree(wavs)
    return manifest


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    print(json.dumps(build(Path(sys.argv[1])), indent=2))
