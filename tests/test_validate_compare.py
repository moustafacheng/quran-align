import json
import os
from pathlib import Path

import pytest

from quran_align.compare import compare_data, summary
from quran_align.validate import validate_data

QUL_SEGMENTS = Path(os.environ.get("QUL_DATA", Path(__file__).parents[2] / "islamtaiwan-app" / "qul-data")) \
    / "quran" / "audio-url-and-segments"


def entry(s, a, segments, duration=10.0):
    return {"surah_number": s, "ayah_number": a, "audio_url": "x.mp3", "duration": duration, "segments": segments}


def codes(report, level="error"):
    return set(report.counts()[level])


def test_valid_entry():
    r = validate_data({"1:2": entry(1, 2, [[1, 0, 500], [2, 500, 900], [3, 900, 1300], [4, 1300, 2000]])}, strict=True)
    assert not r.errors and not r.warnings


def test_glyph_backward_and_bounds():
    r = validate_data({
        "1:2": entry(1, 2, [[1, 0, 500], [2, 500, 900], [3, 900, 1300], [5, 1300, 2000]]),     # 5 is the glyph
        "1:3": entry(1, 3, [[1, 0, 500], [2, 500, 900], [1, 900, 1300], [2, 1300, 2000]]),     # back to 1
        "1:4": entry(1, 4, [[1, 0, 500], [2, 500, 900], [3, 900, 12000]], duration=10.0),       # past the end
    })
    assert {"glyph", "backward", "past_end"} <= codes(r)
    assert r.bad_keys() == {"1:2", "1:3", "1:4"}


def test_grouped_is_a_warning_unless_strict():
    data = {"1:1": entry(1, 1, [["1", "380", "730"], ["4", "740", "3082"]], duration=3.0)}
    assert codes(validate_data(data), "warning") == {"grouped"}
    assert "grouped" in codes(validate_data(data, strict=True))


def test_stub_first_word_pattern():
    r = validate_data({"2:21": entry(2, 21, [[1, 0, 70], [2, 40, 2680], [3, 3240, 3760]], duration=None)})
    assert "stub_first" in codes(r, "warning")


def test_inline_repeats_allowed_as_warning():
    data = {"1:3": entry(1, 3, [[1, 0, 500], [2, 500, 900], [1, 900, 1300], [2, 1300, 2000]])}
    assert "backward" in codes(validate_data(data, allow_inline=True), "warning")


def test_bad_key():
    r = validate_data({"1:8": entry(1, 8, [[1, 0, 1]])})
    assert "bad_key" in codes(r)


def test_compare():
    ref = {"1:2": entry(1, 2, [[1, 0, 500], [2, 500, 900], [3, 900, 1300], [4, 1300, 2000]]),
           "1:5": entry(1, 5, [[1, 0, 500], [3, 500, 900]])}     # grouped: segment 3 covers words 2-3
    ours = {"1:2": entry(1, 2, [[1, 20, 520], [2, 480, 900], [3, 1000, 1300], [4, 1300, 2000]]),
            "1:5": entry(1, 5, [[1, 0, 400], [2, 400, 700], [3, 700, 900]])}
    r = compare_data(ours, ref)
    assert r["ayahs_compared"] == 2
    # the grouped segment's start (500) is word 2's, so only its end is compared with our word 3
    assert r["start"]["n"] == 5 and r["end"]["n"] == 6
    assert r["start"]["max"] == 100
    assert {a["key"] for a in r["worst_ayahs"]} == {"1:2", "1:5"}
    assert "median" in summary(r)


def test_compare_leaves_out_stub_pattern_and_counts_repeats():
    ref = {"2:21": entry(2, 21, [[1, 0, 70], [2, 40, 2680], [3, 3240, 3760]], duration=None),
           "1:2": entry(1, 2, [[1, 0, 500], [2, 500, 900], [1, 900, 1300], [2, 1300, 1600], [3, 1600, 1900],
                               [4, 1900, 2000]]),
           "1:4": entry(1, 4, [[1, 0, 500], [2, 500, 900], [3, 900, 1300]])}
    ours = {"2:21": entry(2, 21, [[1, 0, 2600], [2, 2600, 3200], [3, 3240, 3760]]),
            "1:2": {**entry(1, 2, [[1, 900, 1300], [2, 1300, 1600], [3, 1600, 1900], [4, 1900, 2000]]),
                    "repeats": [{"from": "1:2:1", "to": "1:2:2", "segments": [[1, 0, 500], [2, 500, 900]]}]},
            "1:4": {**entry(1, 4, [[1, 0, 500], [2, 500, 900], [3, 900, 1300]]),
                    "repeats": [{"from": "1:4:1", "to": "1:4:1", "segments": [[1, 0, 100]]}]}}
    r = compare_data(ours, ref)
    assert r["ayahs_skipped_stub_first"] == 1
    assert r["ayahs_compared"] == 1          # 1:2 fails validate (backward), 2:21 is a stub
    assert r["repeats"] == {"reference_ayahs": 1, "found": 1, "missed": [], "extra": ["1:4"]}


def test_compare_skips_invalid_reference():
    ref = {"1:2": entry(1, 2, [[1, 0, 500], [5, 500, 900]])}
    r = compare_data({"1:2": entry(1, 2, [[1, 0, 500]])}, ref)
    assert r["ayahs_compared"] == 0 and r["ayahs_skipped_invalid_reference"] == 1


@pytest.mark.skipif(not QUL_SEGMENTS.exists(), reason="QUL data (islamtaiwan-app) not next to this repo")
def test_qul_reference_files_as_documented():
    """The counts the design doc gives for the app's four QUL reciters."""
    expected_backward = {"mishari-rashid-al-afasy": 41, "maher-al-muaiqly": 106, "saud-al-shuraim": 55,
                         "abdur-rahman-as-sudais": 0}
    for reciter, n in expected_backward.items():
        data = json.loads((QUL_SEGMENTS / reciter / "data.json").read_text(encoding="utf-8"))
        r = validate_data(data)
        assert r.entries == 6236
        assert r.counts()["error"].get("backward", 0) == n, reciter
