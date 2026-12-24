"""Alignment engines behind one small interface.

The pipeline never talks to a model directly: it asks a Backend to hear a file, find
where it begins, place the ayahs, time their words and hear what comes before ayah 1.
A second Backend can then check the first (``verify``).

Built in:

``qwa``           quran-word-align + Abdou/quran-asr-tiny (MIT code and weights). Default.
``qwa-perturbed`` the same engine on lightly altered audio (shifted, quieter, faint
                  noise). A weak second opinion for ``verify`` when no other engine is
                  installed: the same model on the same audio gives the same answer.

Other packages can add engines through the ``quran_align.backends`` entry point group:
the entry point names a Backend subclass.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..progress import Scoped
from ..result import Word


@dataclass
class OpeningHeard:
    basmala: list[Word] | None
    istiadha: list[Word] | None
    basmala_score: float = 0.0


class Backend(ABC):
    name: str = ""
    description: str = ""

    @abstractmethod
    def hear(self, path: Path, progress: Scoped | None = None) -> Any:
        """Run the acoustic model over the file once. The result is opaque to callers and
        passed back into the other methods. Must have a ``seconds`` attribute."""

    @abstractmethod
    def locate(self, heard: Any, top: int = 3) -> list[tuple[int, int, float]]:
        """Where the recording may begin, best first: [(surah, ayah, score 0..1), ...]."""

    @abstractmethod
    def follow(self, heard: Any, surah: int, first_ayah: int = 1,
               progress: Scoped | None = None) -> dict[int, list[tuple[int, float, float]]]:
        """Each ayah's place in a recording that begins at surah:first_ayah and may run on
        into the next surahs: {surah: [(ayah, start s, end s), ...]}."""

    @abstractmethod
    def align_windows(self, heard: Any, surah: int, windows: list[tuple[int, float, float]],
                      margin: float = 1.0, progress: Scoped | None = None) -> dict[int, list[Word]]:
        """Each ayah's words in its window widened by ``margin`` seconds, *as heard* (a
        re-read word comes again). A file of one ayah is one window with margin 0."""

    @abstractmethod
    def opening(self, path: Path, heard: Any, until_ms: int) -> OpeningHeard:
        """A Basmala and/or Isti'adha before ``until_ms`` (where ayah 1 begins)."""

    def istiadha_before(self, path: Path, heard: Any, surah: int, ayah: int,
                        words: list[Word]) -> list[Word] | None:
        """An Isti'adha said right before the recording's first ayah (``words``, as heard),
        with no Basmala between them: before al-Fatiha or at-Tawbah, or a recording that
        begins inside a surah. Engines that cannot tell return None."""
        return None

    def ayah1_after_basmala(self, path: Path, heard: Any, surah: int, until_ms: int) -> int | None:
        """Where ayah 1 begins when the opening, up to ``until_ms`` (where ayah 1 ends), is
        heard as a Basmala (after an Isti'adha or not) and then ayah 1, in that order and
        nothing skipped; None when no Basmala is heard there. A hint only: the caller keeps
        it when a Basmala is then heard clearly up to it. Engines that cannot tell return None."""
        return None

    def prepare(self) -> None:
        """Load (and if needed download) the model now, so a missing model stops a run
        before its first file instead of failing every file in turn."""

    def loudness(self, heard: Any):
        """(per-frame loudness in dB, frame length in seconds, offset in ms of the file's
        start within it) of what ``hear`` decoded, so later checks need not decode the file
        again; None if the engine does not keep it."""
        return None

    def info(self) -> dict:
        return {"name": self.name, "description": self.description}


def _builtin() -> dict[str, type[Backend]]:
    from .qwa import PerturbedQwaBackend, QwaBackend
    return {QwaBackend.name: QwaBackend, PerturbedQwaBackend.name: PerturbedQwaBackend}


def available() -> dict[str, type[Backend]]:
    out = _builtin()
    try:
        from importlib.metadata import entry_points
        for ep in entry_points(group="quran_align.backends"):
            out.setdefault(ep.name, ep.load())
    except Exception:  # a broken plugin must not stop the built-in engines
        pass
    return out


def get_backend(name: str, **options) -> Backend:
    engines = available()
    if name not in engines:
        raise ValueError(f"unknown engine {name!r}; available: {', '.join(sorted(engines))}")
    return engines[name](**options)
