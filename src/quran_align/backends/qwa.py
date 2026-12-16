"""The default engine: quran-word-align (MIT) with Abdou/quran-asr-tiny (MIT, 19 MB ONNX).

CTC forced alignment on a small Quran-trained letter model. It runs on CPU, follows a
whole surah without ayah timings, and follows a reciter who goes back to re-read words.
We pass it the Quran's words already in QUL numbering (``quran.words``), so every word
number it gives back is the one the app's word list uses.

Where the model file lives, first match wins:

1. ``QURAN_ALIGN_MODEL_FILE``: a path to ``quran-asr-tiny.int8.onnx`` (a GUI can bundle it)
2. ``QURAN_ALIGN_HOME``/models, or ``--models-dir``
3. the platform's app-data folder: ``~/Library/Application Support/quran-align/models``
   on macOS, ``$XDG_DATA_HOME/quran-align/models`` (``~/.local/share/...``) elsewhere

It is downloaded once from Hugging Face and checked against its SHA-256. After that the
tool needs no network.
"""

from __future__ import annotations

import contextlib
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..progress import Scoped
from ..quran import words as qul_words
from ..result import Word
from . import Backend, OpeningHeard

MODEL_NAME = "quran-asr-tiny.int8.onnx"


def models_dir(override: Path | None = None) -> Path:
    if override:
        return Path(override)
    home = os.environ.get("QURAN_ALIGN_HOME")
    if home:
        return Path(home) / "models"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "quran-align" / "models"
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "quran-align" / "models"


def model_file(override_dir: Path | None = None) -> Path:
    explicit = os.environ.get("QURAN_ALIGN_MODEL_FILE")
    return Path(explicit) if explicit else models_dir(override_dir) / MODEL_NAME


def _qwa():
    import quran_word_align.align as qa
    return qa


@dataclass
class _Heard:
    path: Path
    rec: Any            # quran_word_align.align.Recording
    offset_ms: int = 0  # subtracted from every time (the perturbed engine shifts audio)

    @property
    def seconds(self) -> float:
        return self.rec.seconds


@contextlib.contextmanager
def _count_calls(module, name: str, on_call):
    """Wraps ``module.name`` so each call is counted (for progress). Not thread-safe."""
    original = getattr(module, name)

    def wrapped(*args, **kwargs):
        out = original(*args, **kwargs)
        on_call()
        return out

    setattr(module, name, wrapped)
    try:
        yield
    finally:
        setattr(module, name, original)


class QwaBackend(Backend):
    name = "qwa"
    description = "quran-word-align + Abdou/quran-asr-tiny (CTC, MIT)"

    def __init__(self, models_dir: Path | None = None, threads: int | None = None):
        self._models_dir = models_dir
        self._threads = threads
        self._model = None

    # -- model -------------------------------------------------------------------
    @property
    def model(self):
        if self._model is None:
            qa = _qwa()
            path = model_file(self._models_dir)
            path.parent.mkdir(parents=True, exist_ok=True)
            qa.MODEL = path     # quran-word-align downloads to and loads from this path
            try:
                qa.model_path()
            except Exception as e:  # no network, blocked host, bad checksum
                raise RuntimeError(
                    f"the model is not at {path} and could not be downloaded ({e}). Download "
                    f"{qa.MODEL_URL} by hand and put it there, or set QURAN_ALIGN_MODEL_FILE.") from e
            self._model = _ProgressModel()
            if self._threads:
                self._model.set_threads(self._threads)
        return self._model

    def info(self) -> dict:
        from importlib.metadata import version
        qa = _qwa()
        return {**super().info(), "quran_word_align": version("quran-word-align"),
                "model": qa.MODEL_URL, "model_sha256": qa.MODEL_SHA256}

    # -- hearing -----------------------------------------------------------------
    def _wave(self, path: Path):
        return _qwa().decode(path)

    def hear(self, path: Path, progress: Scoped | None = None) -> _Heard:
        qa = _qwa()
        wave = self._wave(path)
        model = self.model
        model.on_piece = (lambda done, total: progress.fraction(done / total, stage="hear")) if progress else None
        try:
            keep = len(wave) < qa.KEEP_SECONDS * qa.SAMPLE_RATE
            rec = qa.Recording(model.log_probs(wave), qa.loudness(wave), wave if keep else None, model if keep else None)
        finally:
            model.on_piece = None
        return _Heard(Path(path), rec, self._offset_ms())

    def _offset_ms(self) -> int:
        return 0

    # -- placing -----------------------------------------------------------------
    def locate(self, heard: _Heard, top: int = 3) -> list[tuple[int, int, float]]:
        from quran_word_align.detect import locate
        out = []
        for score, surah, ayah in locate(heard.rec.lp):
            # Neighbouring ayahs of one place score alike; keep distinct places only.
            if any(s == surah and abs(a - ayah) <= 2 for s, a, _ in out):
                continue
            out.append((surah, ayah, float(score)))
            if len(out) >= top:
                break
        return out

    def follow(self, heard: _Heard, surah: int, first_ayah: int = 1,
               progress: Scoped | None = None) -> dict[int, list[tuple[int, float, float]]]:
        qa = _qwa()
        expected = max(1.0, heard.seconds / (qa.FOLLOW_WINDOW - 5.0))
        calls = [0]

        def tick():
            calls[0] += 1
            if progress:
                progress.fraction(min(0.99, calls[0] / expected), stage="follow")

        with _count_calls(qa, "align", tick):
            found = qa.follow(heard.rec, qul_words(), surah, first_ayah)
        return {s: [(a, max(0.0, st - heard.offset_ms / 1000), max(0.0, en - heard.offset_ms / 1000))
                    for a, st, en in ws] for s, ws in found.items()} if heard.offset_ms else found

    def align_windows(self, heard: _Heard, surah: int, windows: list[tuple[int, float, float]],
                      margin: float = 1.0, progress: Scoped | None = None) -> dict[int, list[Word]]:
        qa = _qwa()
        words = qul_words()
        shift = heard.offset_ms / 1000
        windows = [(a, st + shift, en + shift) for a, st, en in windows]
        ayah_of_call = [w[0] for w in windows]
        calls = [0]

        def tick():
            i = min(calls[0], len(ayah_of_call) - 1)
            calls[0] += 1
            if progress and ayah_of_call:
                progress.fraction(min(1.0, calls[0] / len(ayah_of_call)), stage="align",
                                  ayah=f"{surah}:{ayah_of_call[i]}")

        with _count_calls(qa, "align", tick):
            raw = qa.align_ayahs(surah, heard.rec, windows, words, margin=margin,
                                 then=qa.next_words(surah, words) if len(windows) > 1 else None)
        return {int(a): self._words(ws, heard.offset_ms) for a, ws in raw.items()}

    @staticmethod
    def _words(rows, offset_ms: int = 0) -> list[Word]:
        return [Word(int(w), max(0, int(s) - offset_ms), max(1, int(e) - offset_ms), float(c))
                for w, s, e, c in rows]

    def opening(self, path: Path, heard: _Heard, until_ms: int) -> OpeningHeard:
        qa = _qwa()
        until = (until_ms + heard.offset_ms) / 1000
        if until < 0.8:
            return OpeningHeard(None, None, 0.0)
        o = qa.opening(path, self.model, until)
        # A Basmala found must end before ayah 1 begins, or it is ayah 1's own opening
        # letters (الر, حم, ...) taken for one.
        basmala = self._words(o.basmala, heard.offset_ms) if o.basmala else None
        if basmala and basmala[-1].start_ms >= until_ms:
            basmala = None
        istiadha = self._words(o.istiadha, heard.offset_ms) if o.istiadha else None
        return OpeningHeard(basmala, istiadha, float(o.basmala_score))

    def opening_between(self, path: Path, heard: _Heard, from_ms: int, until_ms: int) -> OpeningHeard:
        """A Basmala between two surahs of one recording (from the end of one surah to
        the start of the next one's ayah 1), heard on its own where the audio was kept."""
        qa = _qwa()
        rec = heard.rec
        f0 = int((from_ms + heard.offset_ms) / 1000 / qa.FRAME)
        f1 = int((until_ms + heard.offset_ms) / 1000 / qa.FRAME)
        if f1 - f0 < int(0.8 / qa.FRAME):
            return OpeningHeard(None, None, 0.0)
        lp = rec.hear_again(f0, f1)
        if lp is None:
            lp = rec.lp[f0:f1]
        span = rec.db[f0:f1]
        loud = float(sorted(span)[int(len(span) * 0.9)]) if len(span) else 0.0
        found = qa.hear_basmala(lp, rec.db, f0, f1, qa.basmala_words(), loud)
        basmala = self._words(found, heard.offset_ms) if found else None
        return OpeningHeard(basmala, None, 0.0)


class PerturbedQwaBackend(QwaBackend):
    """The same engine on audio shifted by 20 ms, 2 dB quieter, with noise at -55 dBFS.

    Catches timings that are fragile (they move when the audio barely changes). It is a
    weaker check than a different engine, and ``verify`` says so in its report."""

    name = "qwa-perturbed"
    description = "quran-word-align on lightly altered audio (weak second opinion)"
    SHIFT_MS = 20

    def _wave(self, path: Path):
        import numpy as np
        qa = _qwa()
        wave = super()._wave(path)
        rng = np.random.default_rng(1234)
        pad = np.zeros(int(qa.SAMPLE_RATE * self.SHIFT_MS / 1000), dtype=np.float32)
        noise = rng.normal(0.0, 10 ** (-55 / 20), len(wave) + len(pad)).astype(np.float32)
        return (np.concatenate([pad, wave * 10 ** (-2 / 20)]) + noise).astype(np.float32)

    def _offset_ms(self) -> int:
        return self.SHIFT_MS

    def opening(self, path: Path, heard: _Heard, until_ms: int) -> OpeningHeard:
        # The opening is heard from the file itself; nothing to compare it with here.
        return OpeningHeard(None, None, 0.0)


class _ProgressModel:
    """quran_word_align's Model, reporting each piece of audio it hears."""

    def __new__(cls):
        qa = _qwa()

        class Model(qa.Model):
            on_piece = None

            def log_probs(self, wave):
                import numpy as np
                seconds = len(wave) / qa.SAMPLE_RATE
                self._total = 1 if seconds <= self.PIECE else len(np.arange(0.0, seconds - self.PIECE + self.HOP, self.HOP))
                self._done = 0
                return super().log_probs(wave)

            def _log_probs(self, wave):
                out = super()._log_probs(wave)
                self._done = getattr(self, "_done", 0) + 1
                if self.on_piece:
                    self.on_piece(min(self._done, self._total), max(self._total, 1))
                return out

            def set_threads(self, n: int):
                import onnxruntime as ort
                options = ort.SessionOptions()
                options.intra_op_num_threads = n
                self.session = ort.InferenceSession(str(qa.MODEL), options)

        return Model()
