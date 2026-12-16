import json
from pathlib import Path

import pytest

from quran_align.collection import AyahEntry, Collection, SurahEntry
from quran_align.formats import WriteOptions, get_format
from quran_align.formats.custom import CustomFormat, SpecError
from quran_align.result import AyahResult, Opening, Repeat, Word

EXAMPLES = Path(__file__).parents[1] / "examples"


def w(n, s, e, c=0.9):
    return Word(n, s, e, c)


@pytest.fixture
def col():
    words = [w(1, 5000, 5400), w(2, 5400, 5900), w(3, 5900, 6500), w(4, 6500, 7200)]
    basmala = Opening("basmala", [w(1, 100, 500), w(2, 500, 900), w(3, 900, 1500), w(4, 1500, 2400)])
    c = Collection()
    c.ayahs["112:1"] = AyahEntry(112, 1, "audio/112001.mp3", 7600, words, words, [], basmala, None)
    rep = Repeat(112, 2, 1, 2, [w(1, 100, 600), w(2, 600, 900)])
    w2 = [w(1, 1200, 1700), w(2, 1700, 2200)]
    c.ayahs["112:2"] = AyahEntry(112, 2, "audio/112002.mp3", 2500, w2, rep.words + w2, [rep])
    c.surahs[112] = SurahEntry(112, "112.mp3", 20_000, [AyahResult(112, 1, words, words, [])], basmala)
    return c


def test_qul(tmp_path, col):
    (path,) = get_format("qul").write(col, tmp_path, WriteOptions())
    data = json.loads(path.read_text())
    assert data["112:1"] == {
        "surah_number": 112, "ayah_number": 1, "audio_url": "audio/112001.mp3", "duration": 7.6,
        "segments": [[1, 5000, 5400], [2, 5400, 5900], [3, 5900, 6500], [4, 6500, 7200]],
        "basmala": {"start_ms": 100, "end_ms": 2400,
                    "segments": [[1, 100, 500], [2, 500, 900], [3, 900, 1500], [4, 1500, 2400]]}}
    assert data["112:2"]["repeats"] == [{"from": "112:2:1", "to": "112:2:2", "start_ms": 100, "end_ms": 900,
                                         "segments": [[1, 100, 600], [2, 600, 900]]}]


def test_qul_updates_existing_file(tmp_path, col):
    (tmp_path / "data.json").write_text(json.dumps({"1:1": {"surah_number": 1}, "112:1": {"old": True}}))
    get_format("qul").write(col, tmp_path, WriteOptions())
    data = json.loads((tmp_path / "data.json").read_text())
    assert list(data) == ["1:1", "112:1", "112:2"] and "old" not in data["112:1"]


def test_qul_inline(tmp_path, col):
    (path,) = get_format("qul").write(col, tmp_path, WriteOptions(repeats="inline"))
    e = json.loads(path.read_text())["112:2"]
    assert [s[0] for s in e["segments"]] == [1, 2, 1, 2] and "repeats" not in e


def test_audio_url_template(tmp_path, col):
    (path,) = get_format("qul").write(col, tmp_path, WriteOptions(audio_url="https://cdn/r/{file}"))
    assert json.loads(path.read_text())["112:2"]["audio_url"] == "https://cdn/r/112002.mp3"


def test_custom_example_spec(tmp_path, col):
    fmt = get_format(str(EXAMPLES / "compact.yaml"))
    (path,) = fmt.write(col, tmp_path, WriteOptions())
    data = json.loads(path.read_text())
    assert data["112:1"] == {"s": 112, "a": 1, "url": "audio/112001.mp3", "ms": 7600,
                             "w": [[1, 5000, 5400], [2, 5400, 5900], [3, 5900, 6500], [4, 6500, 7200]]}


def test_custom_surah_list_spec(tmp_path, col):
    fmt = get_format(str(EXAMPLES / "video-timeline.yaml"))
    paths = fmt.write(col, tmp_path, WriteOptions())
    assert [p.name for p in paths] == ["112.json"]
    data = json.loads(paths[0].read_text())
    assert data["surah"] == 112 and data["ayahs"][0]["words"][0] == {"word": "قُلۡ", "start": 5.0, "end": 5.4}


def test_custom_spec_errors():
    with pytest.raises(SpecError):
        CustomFormat({"name": "x"})
    with pytest.raises(SpecError):
        CustomFormat({"item": {}, "scope": "page"})
    fmt = CustomFormat({"item": {"x": "$nope"}})
    with pytest.raises(SpecError):
        fmt.write(Collection(ayahs={"1:1": AyahEntry(1, 1, "a", 1, [w(1, 0, 1)], [], [])}), Path("/tmp"), WriteOptions())


def test_unknown_format():
    with pytest.raises(ValueError):
        get_format("nope")


def test_spec_strings_only_read_plain_fields():
    from quran_align.formats.custom import render
    assert render("{surah:03}.json", {"surah": 2}) == "002.json"
    with pytest.raises(SpecError):
        render("{surah.__class__}", {"surah": 2})
    with pytest.raises(SpecError):
        render("{surah[0]}", {"surah": "x"})
