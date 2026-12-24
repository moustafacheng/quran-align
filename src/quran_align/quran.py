"""The Quran's words, numbered as QUL's word-by-word list numbers them.

QUL (Tarteel's Quranic Universal Library) numbers each ayah's words from 1 in
``qpc-hafs-word-by-word.json``, and adds the ayah-number glyph (١, ٢, ...) as a last
"word". Timing files never point at the glyph.

We do not ship QUL's file. The King Fahd Complex text bundled with
``quran-word-align`` has the same words, letter for letter, in 6,234 of the 6,236
ayahs. The two others are split differently, so they are patched here:

* 15:7  QUL splits لَّوۡمَا into two words (لَّوۡ, مَا): 8 words, not 7.
* 37:130 QUL joins إِلۡ and يَاسِينَ into one word: 3 words, not 4.

``tests/test_quran.py`` checks the result against QUL's file when ``QUL_DATA``
points at a folder of QUL's files.
"""

from __future__ import annotations

import functools
import json
import re
from pathlib import Path

SURAH_COUNT = 114
AYAH_TOTAL = 6236

# Ayah counts per surah (Hafs, Kufan count).
AYAH_COUNTS = (
    7, 286, 200, 176, 120, 165, 206, 75, 129, 109, 123, 111, 43, 52, 99, 128, 111, 110, 98, 135,
    112, 78, 118, 64, 77, 227, 93, 88, 69, 60, 34, 30, 73, 54, 45, 83, 182, 88, 75, 85, 54, 53,
    89, 59, 37, 35, 38, 29, 18, 45, 60, 49, 62, 55, 78, 96, 29, 22, 24, 13, 14, 11, 11, 18, 12,
    12, 30, 52, 52, 44, 28, 28, 20, 56, 40, 31, 50, 40, 46, 42, 29, 19, 36, 25, 22, 17, 19, 26,
    30, 20, 15, 21, 11, 8, 8, 19, 5, 8, 8, 11, 11, 8, 3, 9, 5, 4, 7, 3, 6, 3, 5, 4, 5, 6,
)

# Where QUL's word split differs from the King Fahd text in quran-word-align.
QUL_PATCHES: dict[tuple[int, int], list[str]] = {
    (15, 7): ["لَّوۡ", "مَا", "تَأۡتِينَا", "بِٱلۡمَلَٰٓئِكَةِ", "إِن", "كُنتَ", "مِنَ", "ٱلصَّٰدِقِينَ"],
    (37, 130): ["سَلَٰمٌ", "عَلَىٰٓ", "إِلۡ يَاسِينَ"],
}

GLYPH = re.compile(r"^[٠-٩۰-۹]+$")

Words = dict[tuple[int, int], list[tuple[int, str]]]


@functools.lru_cache(maxsize=None)
def words() -> Words:
    """(surah, ayah) -> [(word number, text), ...] in QUL numbering, without the glyph."""
    from quran_word_align.align import mushaf_words

    out: Words = dict(mushaf_words("hafs"))
    for key, texts in QUL_PATCHES.items():
        out[key] = [(i + 1, t) for i, t in enumerate(texts)]
    return out


def load_word_list(path: Path) -> Words:
    """A QUL word-by-word JSON (``{"S:A:W": {"text": ...}}``), glyph entries dropped."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    out: dict[tuple[int, int], list[tuple[int, str]]] = {}
    for key, value in data.items():
        s, a, w = (int(x) for x in key.split(":"))
        text = value["text"] if isinstance(value, dict) else str(value)
        if GLYPH.match(text):
            continue
        out.setdefault((s, a), []).append((w, text))
    return {k: sorted(v) for k, v in out.items()}


def ayah_count(surah: int) -> int:
    return AYAH_COUNTS[surah - 1]


def word_count(surah: int, ayah: int, word_list: Words | None = None) -> int:
    """Real words in an ayah (the glyph not counted). The glyph's index is this + 1."""
    return len((word_list or words())[(surah, ayah)])


def is_ayah(surah: int, ayah: int) -> bool:
    return 1 <= surah <= SURAH_COUNT and 1 <= ayah <= ayah_count(surah)


def has_basmala_before(surah: int) -> bool:
    """Whether a recitation of this surah may open with a Basmala that is not an ayah.

    In al-Fatiha the Basmala is ayah 1 itself, and at-Tawbah has none."""
    return surah not in (1, 9)


def _surah_number(text: str, spec: str) -> int:
    try:
        return int(text)
    except ValueError:
        raise ValueError(f"cannot read surahs {spec!r}; write them as 1,2,78-114") from None


def parse_surahs(spec: str | None) -> list[int] | None:
    """``"1,2,78-114"`` -> [1, 2, 78, ..., 114]; None for all."""
    if not spec:
        return None
    out: list[int] = []
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, b = (_surah_number(x, spec) for x in part.split("-", 1))
            if a > b:
                raise ValueError(f"surahs {part!r} go backwards; write {b}-{a}")
            out.extend(range(a, b + 1))
        else:
            out.append(_surah_number(part, spec))
    bad = [s for s in out if not 1 <= s <= SURAH_COUNT]
    if bad:
        raise ValueError(f"not a surah number: {bad[0]}")
    return sorted(set(out))


def ranges(numbers) -> str:
    """``{1, 2, 3, 7}`` -> ``"1-3, 7"``."""
    out: list[list[int]] = []
    for n in sorted(numbers):
        if out and n == out[-1][1] + 1:
            out[-1][1] = n
        else:
            out.append([n, n])
    return ", ".join(str(a) if a == b else f"{a}-{b}" for a, b in out)


def location(surah: int, ayah: int, word: int) -> str:
    return f"{surah}:{ayah}:{word}"
