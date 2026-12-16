"""What an alignment produces, before it is written in any format.

Every format is a writer over these classes, so adding a format never touches alignment.
Times are integer milliseconds. Word numbers follow QUL's word list (``quran.words``).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
from typing import Literal


@dataclass
class Word:
    word: int              # 1-based word number within its ayah (QUL numbering)
    start_ms: int
    end_ms: int
    confidence: float = 1.0

    def segment(self, offset_ms: int = 0) -> list[int]:
        return [self.word, self.start_ms - offset_ms, self.end_ms - offset_ms]


@dataclass
class Repeat:
    """A stretch the reciter read, then went back over. ``from_word``/``to_word`` are
    word numbers in the same ayah; the reading that went on into new words is the one
    kept in the ayah's segments."""

    surah: int
    ayah: int
    from_word: int
    to_word: int
    words: list[Word]

    @property
    def start_ms(self) -> int:
        return min(w.start_ms for w in self.words)

    @property
    def end_ms(self) -> int:
        return max(w.end_ms for w in self.words)

    @property
    def confidence(self) -> float:
        return round(sum(w.confidence for w in self.words) / len(self.words), 3)


@dataclass
class Opening:
    """A Basmala or Isti'adha heard before ayah 1. Never an ayah."""

    kind: Literal["basmala", "istiadha"]
    words: list[Word]

    @property
    def start_ms(self) -> int:
        return self.words[0].start_ms

    @property
    def end_ms(self) -> int:
        return self.words[-1].end_ms

    @property
    def confidence(self) -> float:
        return round(sum(w.confidence for w in self.words) / len(self.words), 3)


@dataclass
class AyahResult:
    surah: int
    ayah: int
    words: list[Word]                          # one per word, word numbers only go up
    heard: list[Word] = field(default_factory=list)   # as heard, repeats included
    repeats: list[Repeat] = field(default_factory=list)

    @property
    def key(self) -> str:
        return f"{self.surah}:{self.ayah}"

    @property
    def start_ms(self) -> int:
        """Where the ayah's first sound is: an earlier reading kept in ``repeats`` (the
        reciter read word 1 and went back to it) starts before ``words`` does."""
        return min(w.start_ms for w in (self.heard or self.words))

    @property
    def end_ms(self) -> int:
        return max(w.end_ms for w in (self.heard or self.words))


Layout = Literal["ayah", "surah", "basmala"]


@dataclass
class FileResult:
    """One input audio file, aligned. Times are from the start of this file.

    ``layout`` is ``ayah`` for one file per ayah (``002255.mp3``), ``surah`` for a whole
    surah (or part of one, or several surahs in a row), ``basmala`` for a Basmala on its
    own (``002000.mp3``)."""

    path: str
    layout: Layout
    duration_ms: int
    ayahs: list[AyahResult] = field(default_factory=list)
    basmala: dict[int, Opening] = field(default_factory=dict)    # surah -> its Basmala
    istiadha: Opening | None = None
    engine: str = ""
    detection: dict = field(default_factory=dict)                # how surah/layout were found
    # (dB per frame, frame s, offset ms) kept from hearing, for verify; never saved.
    loudness: object = field(default=None, repr=False, compare=False)

    @property
    def surahs(self) -> list[int]:
        return sorted({a.surah for a in self.ayahs} | set(self.basmala))

    def ayahs_of(self, surah: int) -> list[AyahResult]:
        return [a for a in self.ayahs if a.surah == surah]

    def to_dict(self) -> dict:
        d = asdict(replace(self, loudness=None))
        d.pop("loudness", None)
        return d


def words_from_dict(items) -> list[Word]:
    return [Word(**w) for w in items]


def file_result_from_dict(d: dict) -> FileResult:
    def opening(o):
        return None if o is None else Opening(o["kind"], words_from_dict(o["words"]))

    ayahs = []
    for a in d.get("ayahs", []):
        reps = [Repeat(r["surah"], r["ayah"], r["from_word"], r["to_word"], words_from_dict(r["words"]))
                for r in a.get("repeats", [])]
        ayahs.append(AyahResult(a["surah"], a["ayah"], words_from_dict(a["words"]),
                                words_from_dict(a.get("heard", [])), reps))
    return FileResult(
        path=d["path"], layout=d["layout"], duration_ms=d["duration_ms"], ayahs=ayahs,
        basmala={int(k): opening(v) for k, v in d.get("basmala", {}).items()},
        istiadha=opening(d.get("istiadha")), engine=d.get("engine", ""), detection=d.get("detection", {}),
    )
