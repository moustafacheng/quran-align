"""``json``: everything the run knows, per ayah, confidence and words as heard included.

``timings.json``::

    {"ayahs": {"2:61": {"audio": ..., "duration_ms": ..., "words": [[1, 0, 410, 0.93], ...],
                        "heard": [...], "repeats": [...], "basmala": ..., "istiadha": ...}},
     "surahs": {"2": {"audio": ..., "duration_ms": ..., "ayahs": {...}}}}

Word rows are ``[word, start_ms, end_ms, confidence]``.
"""

from __future__ import annotations

from pathlib import Path

from ..collection import Collection
from ..result import Opening, Repeat, Word
from . import Format, WriteOptions, write_json


def _rows(words: list[Word]) -> list[list]:
    return [[w.word, w.start_ms, w.end_ms, round(w.confidence, 3)] for w in words]


def _opening(o: Opening | None):
    return None if o is None else {"start_ms": o.start_ms, "end_ms": o.end_ms, "confidence": o.confidence,
                                   "words": _rows(o.words)}


def _repeats(reps: list[Repeat]) -> list[dict]:
    return [{"from": f"{r.surah}:{r.ayah}:{r.from_word}", "to": f"{r.surah}:{r.ayah}:{r.to_word}",
             "start_ms": r.start_ms, "end_ms": r.end_ms, "confidence": r.confidence, "words": _rows(r.words)}
            for r in reps]


class FullJson(Format):
    name = "json"
    description = "Everything known per ayah and surah, with per-word confidence"
    scope = "both"

    def write(self, col: Collection, out_dir: Path, opts: WriteOptions) -> list[Path]:
        ayahs = {e.key: {"audio": e.audio, "duration_ms": e.duration_ms, "words": _rows(e.words),
                         "heard": _rows(e.heard), "repeats": _repeats(e.repeats),
                         "basmala": _opening(e.basmala), "istiadha": _opening(e.istiadha)}
                 for e in col.sorted_ayahs()}
        surahs = {str(s): {"audio": e.audio, "duration_ms": e.duration_ms, "basmala": _opening(e.basmala),
                           "istiadha": _opening(e.istiadha),
                           "ayahs": {str(a.ayah): {"words": _rows(a.words), "heard": _rows(a.heard),
                                                   "repeats": _repeats(a.repeats)} for a in e.ayahs}}
                  for s, e in sorted(col.surahs.items())}
        return [write_json(out_dir / "timings.json", {"ayahs": ayahs, "surahs": surahs}, indent=None)]
