import json
import os
import re
from pathlib import Path

import pytest

from quran_align import quran

_QUL_DATA = os.environ.get("QUL_DATA")
QUL_TEXT = Path(_QUL_DATA) / "quran/text/qpc-hafs-word-by-word.json" if _QUL_DATA else None


def test_counts():
    assert sum(quran.AYAH_COUNTS) == quran.AYAH_TOTAL == 6236
    assert len(quran.words()) == 6236
    for s in range(1, 115):
        assert all((s, a) in quran.words() for a in range(1, quran.ayah_count(s) + 1))


def test_patched_ayahs_follow_qul():
    assert quran.word_count(15, 7) == 8
    assert quran.word_count(37, 130) == 3
    assert quran.word_count(1, 1) == 4
    assert quran.word_count(2, 255) == 50


def test_parse_surahs():
    assert quran.parse_surahs("1,2,112-114") == [1, 2, 112, 113, 114]
    assert quran.parse_surahs(None) is None
    with pytest.raises(ValueError):
        quran.parse_surahs("0")


def test_basmala_rule():
    assert not quran.has_basmala_before(1)
    assert not quran.has_basmala_before(9)
    assert quran.has_basmala_before(2)


@pytest.mark.skipif(not (QUL_TEXT and QUL_TEXT.exists()), reason="QUL_DATA not set (folder of QUL's files)")
def test_numbering_matches_qul_word_list():
    """Every ayah has QUL's word count, and every word the same letters."""
    from quran_word_align.align import letters

    qul = quran.load_word_list(QUL_TEXT)
    assert len(qul) == 6236
    ours = quran.words()
    for key, words in qul.items():
        assert [w for w, _ in ours[key]] == [w for w, _ in words], key
        assert [letters(t) for _, t in ours[key]] == [letters(t) for _, t in words], key
    raw = json.loads(QUL_TEXT.read_text(encoding="utf-8"))
    glyphs = [k for k, v in raw.items() if re.match(r"^[٠-٩]+$", v["text"])]
    assert len(glyphs) == 6236     # one ayah-number glyph per ayah, always the last entry


def test_surahs_that_cannot_be_read_are_refused():
    import pytest

    from quran_align.quran import parse_surahs
    assert parse_surahs("112-114, 1") == [1, 112, 113, 114]
    for bad in ("5-2", "x", "1-", "115"):       # "5-2" used to mean every surah
        with pytest.raises(ValueError):
            parse_surahs(bad)


def test_ranges():
    from quran_align.quran import ranges
    assert ranges({3, 1, 2, 7}) == "1-3, 7" and ranges(set()) == ""
