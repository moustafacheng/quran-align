"""SRT and WebVTT subtitles, one file per surah recording (``subtitles/SSS.srt``).

Cues are one per ayah (default) or one per word (``--cues word``). The Basmala and
Isti'adha get cues of their own. WebVTT ayah cues also carry a timestamp before each
word, for karaoke-style highlighting in players that support it.

A surah recording gives one subtitle file. An ayah that has its own audio file, and is not in
one of those timelines, gets its own (``subtitles/SSSAAA.srt``).
"""

from __future__ import annotations

from pathlib import Path

from ..collection import Collection
from ..quran import words as quran_words
from ..result import Opening, Word
from . import Format, WriteOptions

ISTIADHA_TEXT = "أَعُوذُ بِٱللَّهِ مِنَ ٱلشَّيۡطَٰنِ ٱلرَّجِيمِ"


def _ts(ms: int, sep: str) -> str:
    ms = max(0, int(ms))
    h, rem = divmod(ms, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    return f"{h:02}:{m:02}:{s:02}{sep}{ms:03}"


def _word_texts(surah: int, ayah: int) -> dict[int, str]:
    return dict(quran_words().get((surah, ayah), []))


Cue = tuple[int, int, str, list[tuple[int, str]]]   # start, end, text, [(word start, word text)]


def _cues_for(label_words: list[Word], texts: dict[int, str], per_word: bool,
              heard: list[Word] | None = None) -> list[Cue]:
    """One cue per word, or one for all. That one starts with the first sound (``heard``): a
    reciter who goes back to word 1 is already reading the ayah the first time."""
    if not label_words:
        return []
    if per_word:
        return [(w.start_ms, w.end_ms, texts.get(w.word, ""), []) for w in label_words]
    text = " ".join(texts.get(w.word, "") for w in label_words)
    return [(min(w.start_ms for w in heard or label_words), max(w.end_ms for w in label_words), text,
             [(w.start_ms, texts.get(w.word, "")) for w in label_words])]


def _opening_cues(o: Opening | None, per_word: bool) -> list[Cue]:
    if o is None:
        return []
    if o.kind == "basmala":
        texts = _word_texts(1, 1)
    else:
        texts = dict(enumerate(ISTIADHA_TEXT.split(), 1))
    return _cues_for(o.words, texts, per_word)


class _Subtitles(Format):
    scope = "both"
    ext = ""

    def render(self, cues: list[Cue]) -> str:
        raise NotImplementedError

    def write(self, col: Collection, out_dir: Path, opts: WriteOptions) -> list[Path]:
        per_word = opts.cues == "word"
        folder = out_dir / "subtitles"
        out = []
        shown = set()
        for s, e in sorted(col.surahs.items()):
            cues = _opening_cues(e.istiadha, per_word) + _opening_cues(e.basmala, per_word)
            for a in e.ayahs:
                words = a.heard if opts.repeats == "inline" and a.heard else a.words
                cues += _cues_for(words, _word_texts(s, a.ayah), per_word, a.heard)
                shown.add(a.key)
            out.append(self._save(folder / f"{s:03}.{self.ext}", cues))
        for e in col.sorted_ayahs():
            if e.key in shown:
                continue
            cues = _opening_cues(e.istiadha, per_word) + _opening_cues(e.basmala if not e.basmala_audio else None, per_word)
            words = e.heard if opts.repeats == "inline" and e.heard else e.words
            cues += _cues_for(words, _word_texts(e.surah, e.ayah), per_word, e.heard)
            out.append(self._save(folder / f"{e.surah:03}{e.ayah:03}.{self.ext}", cues))
        return out

    def _save(self, path: Path, cues: list[Cue]) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.render(sorted(cues, key=lambda c: c[0])), encoding="utf-8")
        return path


class Srt(_Subtitles):
    name = "srt"
    description = "SubRip subtitles, one cue per ayah (or per word)"
    ext = "srt"

    def render(self, cues: list[Cue]) -> str:
        blocks = [f"{i}\n{_ts(a, ',')} --> {_ts(b, ',')}\n{text}\n" for i, (a, b, text, _) in enumerate(cues, 1)]
        return "\n".join(blocks)


class Vtt(_Subtitles):
    name = "vtt"
    description = "WebVTT subtitles, with word timestamps inside each ayah cue"
    ext = "vtt"

    def render(self, cues: list[Cue]) -> str:
        out = ["WEBVTT", ""]
        for a, b, text, words in cues:
            out.append(f"{_ts(a, '.')} --> {_ts(b, '.')}")
            if len(words) > 1:
                parts = [words[0][1]] + [f"<{_ts(t, '.')}>{w}" for t, w in words[1:]]
                out.append(" ".join(parts))
            else:
                out.append(text)
            out.append("")
        return "\n".join(out)
