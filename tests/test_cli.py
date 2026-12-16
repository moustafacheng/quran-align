import json

from conftest import basmala_words, needs_ffmpeg, quran_words, synthetic_recording

from quran_align.cli import main


def test_validate_and_compare(tmp_path, capsys):
    good = {"1:2": {"surah_number": 1, "ayah_number": 2, "audio_url": "a", "duration": 3.0,
                    "segments": [[1, 0, 500], [2, 500, 900], [3, 900, 1300], [4, 1300, 2000]]}}
    bad = {"1:2": {**good["1:2"], "segments": [[1, 0, 500], [5, 500, 900]]}}
    (tmp_path / "good.json").write_text(json.dumps(good))
    (tmp_path / "bad.json").write_text(json.dumps(bad))
    assert main(["validate", str(tmp_path / "good.json"), "--strict"]) == 0
    assert main(["validate", str(tmp_path / "bad.json")]) == 1
    assert "glyph" in capsys.readouterr().out
    assert main(["compare", str(tmp_path / "good.json"), str(tmp_path / "good.json"), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["start"]["median"] == 0


def test_lists(capsys):
    assert main(["formats"]) == 0 and "qul-surah" in capsys.readouterr().out
    assert main(["engines"]) == 0 and "qwa" in capsys.readouterr().out


def test_bad_format_fails_before_work(tmp_path, capsys):
    (tmp_path / "001.mp3").write_bytes(b"")
    assert main(["align", str(tmp_path / "001.mp3"), "--out", str(tmp_path / "o"), "--format", "nope"]) == 2


@needs_ffmpeg
def test_align_jsonl(tmp_path, synthetic_model, capsys):
    parts = [("basmala", 112, 0, basmala_words(), None)] + [("ayah", 112, a, quran_words(112, a), None) for a in range(1, 5)]
    syn = synthetic_model.add(synthetic_recording(tmp_path / "112.wav", parts))
    code = main(["align", str(syn.path), "--out", str(tmp_path / "out"), "--progress", "jsonl", "--output", "both",
                 "--format", "qul,qul-surah,vtt"])
    assert code == 0
    lines = [json.loads(x) for x in capsys.readouterr().out.splitlines()]
    assert lines[0]["event"] == "run_start" and lines[-1]["event"] == "run_done"
    assert all("t" in e for e in lines)
    assert main(["validate", str(tmp_path / "out" / "data.json"), "--strict"]) == 0
