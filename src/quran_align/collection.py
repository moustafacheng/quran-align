"""The results of a batch, arranged for the writers: per-ayah entries (one audio file per
ayah, times from the start of that file) and per-surah entries (one timeline per surah).

Per-ayah entries come from ayah files directly, or from surah files cut into ayahs
(``cutting.py``). Surah entries come from surah files only.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from .result import AyahResult, FileResult, Opening, Repeat, Word


@dataclass
class AyahEntry:
    surah: int
    ayah: int
    audio: str                 # path relative to the output folder, or as given
    duration_ms: int
    words: list[Word]
    heard: list[Word]
    repeats: list[Repeat]
    basmala: Opening | None = None
    istiadha: Opening | None = None
    basmala_audio: str | None = None   # a Basmala in its own file (SSS000.mp3)
    source: str = ""                   # the input file it came from

    @property
    def key(self) -> str:
        return f"{self.surah}:{self.ayah}"


@dataclass
class SurahEntry:
    surah: int
    audio: str
    duration_ms: int
    ayahs: list[AyahResult]
    basmala: Opening | None = None
    istiadha: Opening | None = None
    source: str = ""


@dataclass
class Collection:
    ayahs: dict[str, AyahEntry] = field(default_factory=dict)
    surahs: dict[int, SurahEntry] = field(default_factory=dict)
    reciter: str = ""

    def sorted_ayahs(self) -> list[AyahEntry]:
        return sorted(self.ayahs.values(), key=lambda e: (e.surah, e.ayah))


def _shift_words(words: list[Word], offset: int) -> list[Word]:
    return [Word(w.word, w.start_ms - offset, w.end_ms - offset, w.confidence) for w in words]


def _shift_opening(o: Opening | None, offset: int) -> Opening | None:
    return None if o is None else Opening(o.kind, _shift_words(o.words, offset))


def _shift_repeats(reps: list[Repeat], offset: int) -> list[Repeat]:
    return [Repeat(r.surah, r.ayah, r.from_word, r.to_word, _shift_words(r.words, offset)) for r in reps]


def build(files: list[dict], out_dir: Path) -> Collection:
    """``files``: the report's file records ({"result": FileResult, "audio": str, "cuts": {...}})."""
    col = Collection()
    basmala_files: dict[int, tuple[str, Opening]] = {}
    for rec in files:
        fr: FileResult = rec["result"]
        audio = rec["audio"]
        if fr.layout == "basmala":
            for s, o in fr.basmala.items():
                basmala_files[s] = (audio, o)
            continue
        if fr.layout == "ayah":
            for a in fr.ayahs:
                col.ayahs[a.key] = AyahEntry(
                    a.surah, a.ayah, audio, fr.duration_ms, a.words, a.heard, a.repeats,
                    fr.basmala.get(a.surah) if a.ayah == 1 else None,
                    fr.istiadha if a.ayah == 1 else None, source=fr.path)
            continue
        # surah layout
        first_surah = fr.surahs[0] if fr.surahs else None
        for s in fr.surahs:
            ayahs = fr.ayahs_of(s)
            col.surahs[s] = SurahEntry(s, audio, fr.duration_ms, ayahs, fr.basmala.get(s),
                                       fr.istiadha if s == first_surah else None, source=fr.path)
        for key, cut in (rec.get("cuts") or {}).items():
            s, n = (int(x) for x in key.split(":"))
            a = next((x for x in fr.ayahs if x.surah == s and x.ayah == n), None)
            if a is None:
                continue
            off = cut["start_ms"]
            basmala = fr.basmala.get(s) if n == 1 else None
            istiadha = fr.istiadha if n == 1 and s == first_surah else None
            # Only what lies inside the cut belongs to this ayah's file.
            if basmala and basmala.start_ms < off:
                basmala = None
            if istiadha and istiadha.start_ms < off:
                istiadha = None
            col.ayahs[key] = AyahEntry(
                s, n, cut["audio"], cut["duration_ms"], _shift_words(a.words, off), _shift_words(a.heard, off),
                _shift_repeats(a.repeats, off), _shift_opening(basmala, off), _shift_opening(istiadha, off),
                source=fr.path)
    for s, (audio, o) in basmala_files.items():
        e = col.ayahs.get(f"{s}:1")
        if e is not None and e.basmala is None:
            e.basmala, e.basmala_audio = o, audio
    return col
