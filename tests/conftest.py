"""Test helpers.

The real model is a 19 MB download, so the tests do not need it. ``synthetic_recording``
writes a WAV file plus the letter probabilities the model *would* give for it (each letter
of each word clearly heard for a few frames, silence between ayahs), and
``synthetic_model`` makes quran-word-align's Model return those probabilities. Everything
else, quran-word-align's real alignment code included, runs for real.
"""

from __future__ import annotations

import itertools
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pytest

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")

SR = 16_000
FRAME = 640                      # samples per 40 ms frame
_ids = itertools.count(1)


@dataclass
class Synth:
    path: Path
    lp: np.ndarray
    id: int = 0
    # (kind, surah, ayah, word, start_ms, end_ms) for every word laid down
    truth: list[tuple] = field(default_factory=list)

    def words_of(self, kind="ayah"):
        return [t for t in self.truth if t[0] == kind]


def _letters(text):
    from quran_word_align.align import letters
    return letters(text)


def synthetic_recording(path: Path, parts: list[tuple], letter_frames: int = 3, gap_frames: int = 2,
                        pause_frames: int = 20, lead_frames: int = 10) -> Synth:
    """``parts``: [(kind, surah, ayah, [(word, text), ...], repeat_from)] laid down in order.

    ``repeat_from`` (word number or None): after the ayah, re-read from that word to its
    end, then nothing more (the re-read is what continues). Ayahs are separated by
    ``pause_frames`` of silence."""
    from quran_word_align.align import BLANK, SPACE, VOCAB

    V = len(VOCAB)
    seq: list[int | None] = [None] * lead_frames      # None: silence (blank, quiet)
    truth = []

    def lay(kind, s, a, words):
        for i, (w, text) in enumerate(words):
            if i:
                seq.extend([SPACE] * 1 + [BLANK] * (gap_frames - 1))
            start = len(seq)
            for c in _letters(text):
                seq.extend([c] * (letter_frames - 1) + [BLANK])
            truth.append((kind, s, a, w, start * 40, len(seq) * 40))

    for kind, s, a, words, repeat_from in parts:
        lay(kind, s, a, words)
        if repeat_from:
            seq.extend([None] * 8)
            lay("repeat", s, a, [x for x in words if x[0] >= repeat_from])
        seq.extend([None] * pause_frames)

    T = len(seq)
    lp = np.full((T, V), np.log(0.02 / (V - 1)), dtype=np.float32)
    for t, tok in enumerate(seq):
        lp[t, BLANK if tok is None else tok] = np.log(0.98)
    wave = np.zeros(T * FRAME, dtype=np.float32)
    rec = next(_ids)
    rng = np.random.default_rng(0)
    for t, tok in enumerate(seq):
        amp = 1e-4 if tok is None else 0.3
        wave[t * FRAME:(t + 1) * FRAME] = amp * (0.5 + 0.5 * rng.random(FRAME, dtype=np.float32))
        wave[t * FRAME] = -(t + 1) * 1e-6        # frame index, read back by the fake model
        wave[t * FRAME + 1] = -rec * 1e-6        # and which recording this is
    write_wav(path, wave)
    return Synth(path, lp, rec, truth)


def write_wav(path: Path, wave: np.ndarray) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = path.with_suffix(".f32")
    raw.write_bytes(wave.astype("<f4").tobytes())
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "f32le", "-ar", str(SR), "-ac", "1", "-i", str(raw),
                    "-c:a", "pcm_f32le", str(path)], check=True)
    raw.unlink()


@pytest.fixture
def synthetic_model(monkeypatch):
    """Registers Synth recordings; quran-word-align's Model then returns their letter
    probabilities for any stretch of their audio (whole file, opening, or a part heard again)."""
    import quran_word_align.align as qa

    known: dict[int, np.ndarray] = {}

    def log_probs(self, wave):
        n = max(1, len(wave) // FRAME)
        first = int(round(-float(wave[0]) * 1e6)) - 1 if len(wave) else 0
        lp = known.get(int(round(-float(wave[1]) * 1e6)) if len(wave) > 1 else 0)
        if lp is None or not 0 <= first < len(lp):
            raise AssertionError("audio not registered with synthetic_model")
        out = lp[first:first + n]
        if len(out) < n:
            out = np.vstack([out, np.repeat(out[-1:], n - len(out), 0)])
        return out

    def init(self):
        self.session = None

    monkeypatch.setattr(qa.Model, "__init__", init)
    monkeypatch.setattr(qa.Model, "log_probs", log_probs)
    monkeypatch.setattr(qa, "model_path", lambda: Path("/dev/null"))

    class Registry:
        def add(self, synth: Synth) -> Synth:
            known[synth.id] = synth.lp
            return synth

    return Registry()


def quran_words(surah, ayah):
    from quran_align.quran import words
    return words()[(surah, ayah)]


def basmala_words():
    return quran_words(1, 1)


@pytest.fixture(autouse=True)
def _fresh_engines():
    """Engines are cached per process; each test starts without any."""
    from quran_align.runner import clear_engines
    clear_engines()
    yield
    clear_engines()
