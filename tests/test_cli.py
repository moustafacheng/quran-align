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
    code = main(["align", str(syn.path), "--out", str(tmp_path / "out"), "--progress", "jsonl", "--cut",
                 "--format", "qul,qul-surah,vtt"])
    assert code == 0
    lines = [json.loads(x) for x in capsys.readouterr().out.splitlines()]
    assert lines[0]["event"] == "run_start" and lines[-1]["event"] == "run_done"
    assert all("t" in e for e in lines)
    assert main(["validate", str(tmp_path / "out" / "data.json"), "--strict"]) == 0


@needs_ffmpeg
def test_json_only_by_default(tmp_path, synthetic_model, capsys):
    parts = [("ayah", 113, a, quran_words(113, a), None) for a in range(1, 6)]
    syn = synthetic_model.add(synthetic_recording(tmp_path / "113.wav", parts))
    out = tmp_path / "out"
    assert main(["align", str(syn.path), "--out", str(out), "--progress", "none"]) == 0
    assert (out / "surah-data.json").exists()
    assert not (out / "data.json").exists() and not (out / "audio").exists()
    # asking for the per-ayah format without --cut says why it is empty
    assert main(["align", str(syn.path), "--out", str(out), "--format", "qul", "--progress", "jsonl"]) == 0
    events = [json.loads(x) for x in capsys.readouterr().out.splitlines() if x.startswith("{")]
    assert any(e["event"] == "warning" and e["code"] == "uncut" for e in events)


@needs_ffmpeg
def test_verify_and_export_commands(tmp_path, synthetic_model, capsys):
    parts = [("ayah", 113, a, quran_words(113, a), None) for a in range(1, 6)]
    syn = synthetic_model.add(synthetic_recording(tmp_path / "113.wav", parts))
    out = tmp_path / "out"
    assert main(["align", str(syn.path), "--out", str(out), "--progress", "none"]) == 0
    assert main(["verify", str(out), "--second-engine", "qwa", "--progress", "none"]) == 0
    v = json.loads((out / "verify.json").read_text())["files"][0]
    assert v["second_opinion"]["placement"]["ayahs_found"] == 5
    report = json.loads((out / "report.json").read_text())
    assert report["files"][0]["verdict"] in ("verified", "review")
    assert main(["export", str(out), "--format", "srt,json"]) == 0
    assert (out / "subtitles" / "113.srt").exists() and (out / "timings.json").exists()
