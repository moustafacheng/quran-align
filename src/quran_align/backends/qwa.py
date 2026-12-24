"""The default engine: quran-word-align (MIT) with Abdou/quran-asr-tiny (MIT, 19 MB ONNX).

CTC forced alignment on a small Quran-trained letter model. It runs on CPU, follows a
whole surah without ayah timings, and follows a reciter who goes back to re-read words.
We pass it the Quran's words already in QUL numbering (``quran.words``), so every word
number it gives back is the one QUL's word list uses.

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
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..progress import Scoped
from ..quran import words as qul_words
from ..result import Word
from . import Backend, OpeningHeard

MODEL_NAME = "quran-asr-tiny.int8.onnx"
OPENING_MAX_SECONDS = 120.0
# Mean confidence of the Basmala's words, heard before ayah 1, worth hearing again alone.
BASMALA_HINT = 0.3
# An Isti'adha with no Basmala after it is heard with the first words of the ayah instead.
ISTIADHA_CONTEXT_WORDS = 6
ISTIADHA_CONTEXT_MS = 12_000
# Mean confidence an Isti'adha heard on its own needs. Measured on real recitations: other
# ayahs scored 0.44 at most (549 stretches), Isti'adhas 0.79 and 0.94.
ISTIADHA_ALONE = 0.62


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


def _loud(db) -> float:
    """The level of clear voice in a recording: its 90th percentile, in dB."""
    return float(sorted(db)[int(len(db) * 0.9)]) if len(db) else 0.0


@dataclass
class _Heard:
    path: Path
    rec: Any            # quran_word_align.align.Recording
    offset_ms: int = 0  # subtracted from every time (the perturbed engine shifts audio)

    @property
    def seconds(self) -> float:
        return self.rec.seconds


_hook = threading.local()
_install_lock = threading.Lock()
_installed = False


def _install_counter() -> None:
    """Wraps quran_word_align.align.align once, for good, so each call can be counted for
    progress. The wrapper calls a per-thread hook, so engines running in different threads
    never see each other's counts, and nothing is swapped back and forth."""
    global _installed
    with _install_lock:
        if _installed:
            return
        qa = _qwa()
        original = qa.align

        def counted(*args, **kwargs):
            out = original(*args, **kwargs)
            hook = getattr(_hook, "on_call", None)
            if hook is not None:
                hook()
            return out

        qa.align = counted
        _installed = True


@contextlib.contextmanager
def _count_calls(on_call):
    """Calls ``on_call`` after each alignment call made in this thread, inside the block."""
    _install_counter()
    previous = getattr(_hook, "on_call", None)
    _hook.on_call = on_call
    try:
        yield
    finally:
        _hook.on_call = previous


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
            if self._threads and self._threads != 2:      # quran-word-align's own default is 2
                self._model.set_threads(self._threads)
        return self._model

    def prepare(self) -> None:
        self.model  # noqa: B018 (loads, downloading once if needed)

    def loudness(self, heard: _Heard):
        return heard.rec.db, _qwa().FRAME, heard.offset_ms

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

        with _count_calls(tick):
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

        with _count_calls(tick):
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
        # quran-word-align hears at most 25 s by default; a slow (mujawwad) Isti'adha and
        # Basmala can take longer, so hear everything up to ayah 1, within reason.
        o = qa.opening(path, self.model, until, seconds=min(until, OPENING_MAX_SECONDS))
        basmala = self._words(o.basmala, heard.offset_ms) if o.basmala else None
        istiadha = self._words(o.istiadha, heard.offset_ms) if o.istiadha else None
        return OpeningHeard(basmala, istiadha, float(o.basmala_score))

    def istiadha_before(self, path: Path, heard: _Heard, surah: int, ayah: int,
                        words: list[Word]) -> list[Word] | None:
        # quran-word-align's own opening() only knows an Isti'adha that a Basmala follows: it
        # tells one from the other by hearing both. Here the first words of the ayah take the
        # Basmala's place, with the same limits.
        qa = _qwa()
        if heard.offset_ms or not words:
            return None
        start_ms = words[0].start_ms
        if start_ms / 1000 > OPENING_MAX_SECONDS or not self._voice_before(heard, start_ms):
            return None
        texts = dict(qul_words().get((surah, ayah), []))
        context = []
        for w in words[:ISTIADHA_CONTEXT_WORDS]:        # up to where the reciter goes back, if early
            if w.word != len(context) + 1 or (context and w.end_ms - start_ms > ISTIADHA_CONTEXT_MS):
                break
            context.append(w)
        if not context:
            return None
        said = [qa.letters(t) for t in qa.ISTIADHA.split()]
        own = [qa.letters(texts.get(w.word, "")) for w in context]
        wave = qa.decode(path, context[-1].end_ms / 1000)
        lp, db = self.model.log_probs(wave), qa.loudness(wave)
        found = qa.align(lp, said + own)
        mine = [h for h in found if h.word < len(said)]
        after = [h for h in found if h.word >= len(said)]
        if (len(mine) != len(said) or not after or mine[0].confidence < 0.5
                or sum(h.confidence for h in mine) / len(mine) < 0.45
                or sum(h.confidence for h in after) / len(after) < qa.UNHEARD
                or any((h.end - h.start) * qa.FRAME > qa.LONGEST_WORD for h in mine[:-1])):
            # The model can lose an Isti'adha when it hears it together with what follows, and
            # know it at once when it hears it on its own.
            wave = wave[:int(start_ms * 16)]
            mine, after = qa.align(self.model.log_probs(wave), said), []
            if (len(mine) != len(said) or sum(h.confidence for h in mine) / len(mine) < ISTIADHA_ALONE
                    or min(h.confidence for h in mine) < ISTIADHA_ALONE / 2):
                return None
            db = qa.loudness(wave)
        loud = _loud(db)
        nexts = [h.start for h in mine[1:]] + [after[0].start if after else len(db)]
        rows = [[i, h.start, max(qa.voice_end(db, h.end + 1, nxt, loud), h.start + 1), h.confidence]
                for i, (h, nxt) in enumerate(zip(mine, nexts), 1)]
        said_ms = self._words([[i, round(s * qa.FRAME * 1000), round(e * qa.FRAME * 1000), c] for i, s, e, c in rows])
        # The first ayah stays where it was found, so the Isti'adha has to end before it.
        if said_ms[-1].start_ms >= start_ms:
            return None
        said_ms[-1].end_ms = min(said_ms[-1].end_ms, start_ms)
        return said_ms

    @staticmethod
    def _voice_before(heard: _Heard, start_ms: int, least_s: float = 0.8) -> bool:
        """Whether there is enough voice before ``start_ms`` to hold an Isti'adha. Most files
        have none, and this costs nothing, unlike hearing the opening again."""
        qa = _qwa()
        db = heard.rec.db
        before = db[: int(start_ms / 1000 / qa.FRAME)]
        return bool(len(before)) and float((before > _loud(db) - 20.0).sum()) * qa.FRAME >= least_s

    def ayah1_after_basmala(self, path: Path, heard: _Heard, surah: int, until_ms: int) -> int | None:
        qa = _qwa()
        if heard.offset_ms:
            return None
        ayah1 = qul_words().get((surah, 1))
        until = until_ms / 1000
        if not ayah1 or until < 0.8 or until > OPENING_MAX_SECONDS:
            return None
        # Heard on its own (the whole recording heard at once hears an opening less clearly),
        # and aligned from the Basmala's first word: the path may not begin at a later word
        # of it, as it may when the Basmala is only context, so a word ayah 1 shares with the
        # Basmala cannot be taken for ayah 1.
        wave = qa.decode(path, until)
        lp = self.model.log_probs(wave)
        basmala = [qa.letters(t) for _, t in qa.basmala_words()]
        own = [qa.letters(t) for _, t in ayah1]
        best = None
        for before in ([], [qa.letters(t) for t in qa.ISTIADHA.split()]):
            said = before + basmala
            heard_w = qa.align(lp, said + own, repeat_from=0, repeat_to=len(said) + len(own))
            b = [h for h in heard_w if len(before) <= h.word < len(said)]
            a = [h for h in heard_w if h.word >= len(said)]
            if len({h.word for h in b}) != len(basmala) or len({h.word for h in a}) != len(own):
                continue
            score = sum(h.confidence for h in b) / len(b)
            if best is None or score > best[0]:
                best = (score, a[0].start)
        # Heard with ayah 1 after it, a Basmala is heard less clearly than alone; the caller
        # hears the opening again up to the start found here, and keeps it only when a
        # Basmala is heard clearly there.
        if best is None or best[0] < BASMALA_HINT:
            return None
        return round(best[1] * qa.FRAME * 1000)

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
        found = qa.hear_basmala(lp, rec.db, f0, f1, qa.basmala_words(), _loud(rec.db[f0:f1]))
        basmala = self._words(found, heard.offset_ms) if found else None
        return OpeningHeard(basmala, None, 0.0)


class PerturbedQwaBackend(QwaBackend):
    """The same engine on altered audio: 1.02 s of silence in front, 2 dB quieter, noise
    at -55 dBFS.

    The model hears a recording in 6 s pieces every 2 s and averages them, and its letters
    change with where a piece starts. Shifting by 1.02 s puts every piece boundary halfway
    between the first run's, and off its 40 ms frame grid, so each moment is heard in
    different company. Timings that move when the audio barely changes are flagged. Still
    weaker than a different engine, and ``verify`` says so in its report."""

    name = "qwa-perturbed"
    description = "quran-word-align on altered audio, shifted off its frame grid (weak second opinion)"
    SHIFT_MS = 1020

    def _wave(self, path: Path):
        import numpy as np
        qa = _qwa()
        wave = super()._wave(path)
        # In 32-bit and in place, a piece at a time: a 2-hour surah is 460 MB as it is, and
        # each full-length copy adds that much again, for every file aligned at once.
        pad = int(qa.SAMPLE_RATE * self.SHIFT_MS / 1000)
        out = np.random.default_rng(1234).standard_normal(len(wave) + pad, dtype=np.float32)
        out *= np.float32(10 ** (-55 / 20))
        quieter, step = np.float32(10 ** (-2 / 20)), 1 << 20
        for i in range(0, len(wave), step):
            piece = wave[i:i + step]
            out[pad + i:pad + i + len(piece)] += piece * quieter
        return out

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
                if getattr(self, "session", None) is None:
                    return
                import onnxruntime as ort
                options = ort.SessionOptions()
                options.intra_op_num_threads = n
                self.session = ort.InferenceSession(str(qa.MODEL), options)

        return Model()
