"""A whole batch: align, cut, write, resume, export, verify, progress events."""

import json

from conftest import basmala_words, needs_ffmpeg, quran_words, synthetic_recording

from quran_align.audio import duration_ms
from quran_align.backends.qwa import QwaBackend
from quran_align.runner import RunOptions, export, run
from quran_align.formats import WriteOptions
from quran_align.validate import validate_file


def surah_112(tmp_path, synthetic_model, name="112.wav"):
    parts = [("basmala", 112, 0, basmala_words(), None)] + \
        [("ayah", 112, a, quran_words(112, a), 2 if a == 3 else None) for a in range(1, 5)]
    return synthetic_model.add(synthetic_recording(tmp_path / "in" / name, parts))


@needs_ffmpeg
def test_surah_recording_to_qul_per_ayah(tmp_path, synthetic_model):
    syn = surah_112(tmp_path, synthetic_model)
    out = tmp_path / "out"
    events = []
    summary = run([syn.path], RunOptions(out_dir=out, output="both", audio_url="https://cdn.example/{file}"),
                  listener=events.append)
    assert summary["failed"] == 0

    data = json.loads((out / "data.json").read_text())
    assert list(data) == ["112:1", "112:2", "112:3", "112:4"]
    assert not validate_file(out / "data.json", strict=True).errors
    e1 = data["112:1"]
    assert e1["audio_url"] == "https://cdn.example/112001.mp3"
    assert "basmala" in e1 and e1["basmala"]["segments"][0][0] == 1
    assert e1["basmala"]["end_ms"] <= e1["segments"][0][1]
    assert "repeats" in data["112:3"] and data["112:3"]["repeats"][0]["from"] == "112:3:2"
    for key, e in data.items():
        cut = out / "audio" / f"112{int(key.split(':')[1]):03}.mp3"
        assert cut.exists()
        assert abs(duration_ms(cut) - e["duration"] * 1000) < 60
        assert e["segments"][0][1] >= 0 and e["segments"][-1][2] <= e["duration"] * 1000 + 50
    # later ayahs start near the start of their own file, not of the surah
    assert data["112:4"]["segments"][0][1] < 1500

    surah = json.loads((out / "surah-data.json").read_text())["112"]
    assert surah["audio_url"] == "https://cdn.example/112.wav"
    assert set(surah["ayahs"]) == {"1", "2", "3", "4"} and "basmala" in surah
    assert surah["ayahs"]["4"]["segments"][0][1] > 10_000

    kinds = [e["event"] for e in events]
    assert kinds[0] == "run_start" and kinds[-1] == "run_done"
    assert "detected" in kinds and "file_done" in kinds
    prog = [e["fraction"] for e in events if e["event"] == "progress" and e.get("phase") == "align"]
    assert prog == sorted(prog) and prog[-1] == 1.0


@needs_ffmpeg
def test_inline_repeats_and_export(tmp_path, synthetic_model):
    syn = surah_112(tmp_path, synthetic_model)
    out = tmp_path / "out"
    run([syn.path], RunOptions(out_dir=out, output="surah"), listener=None)
    assert not (out / "audio").exists()       # surah output only: nothing cut
    paths = export(out, out / "inline", ["qul-surah", "srt", "vtt", "json"], WriteOptions(repeats="inline"))
    names = sorted(p.name for p in paths)
    assert names == ["112.srt", "112.vtt", "surah-data.json", "timings.json"]
    surah = json.loads((out / "inline" / "surah-data.json").read_text())["112"]
    idx = [s[0] for s in surah["ayahs"]["3"]["segments"]]
    assert idx == [1, 2, 3, 4, 2, 3, 4] and "repeats" not in surah["ayahs"]["3"]
    srt = (out / "inline" / "subtitles" / "112.srt").read_text()
    assert srt.startswith("1\n00:00:") and "بِسۡمِ" in srt
    vtt = (out / "inline" / "subtitles" / "112.vtt").read_text()
    assert vtt.startswith("WEBVTT") and "<00:00:" in vtt


@needs_ffmpeg
def test_resume_skips_done_files(tmp_path, synthetic_model):
    syn = surah_112(tmp_path, synthetic_model)
    out = tmp_path / "out"
    run([syn.path], RunOptions(out_dir=out))
    events = []
    summary = run([syn.path], RunOptions(out_dir=out, resume=True), listener=events.append)
    assert summary["skipped"] == 1
    assert json.loads((out / "data.json").read_text())["112:2"]


@needs_ffmpeg
def test_bad_file_does_not_stop_the_batch(tmp_path, synthetic_model):
    syn = surah_112(tmp_path, synthetic_model)
    bad = tmp_path / "in" / "002999.mp3"
    bad.write_bytes(b"not audio")
    summary = run([bad, syn.path], RunOptions(out_dir=tmp_path / "out"))
    assert summary["failed"] == 1 and summary["ok"] == 1
    report = json.loads((tmp_path / "out" / "report.json").read_text())
    assert any(f["status"] == "failed" and "error" in f for f in report["files"])


class ShiftedBackend(QwaBackend):
    """A 'second engine' that places every word 200 ms late."""
    name = "shifted"

    def align_windows(self, *a, **k):
        out = super().align_windows(*a, **k)
        for words in out.values():
            for w in words:
                w.start_ms += 200
                w.end_ms += 200
        return out


@needs_ffmpeg
def test_verify(tmp_path, synthetic_model, monkeypatch):
    syn = surah_112(tmp_path, synthetic_model)
    out = tmp_path / "out"
    import quran_align.runner as runner
    monkeypatch.setattr(runner, "get_backend", lambda name, **k: ShiftedBackend() if name == "shifted" else QwaBackend())
    events = []
    run([syn.path], RunOptions(out_dir=out, verify=True, second_engine="qwa", clips=True), listener=events.append)
    v = json.loads((out / "verify.json").read_text())["files"][0]
    assert v["verdict"] in ("verified", "review") and not v["failures"]
    assert v["second_opinion"]["ayahs_agreeing"] == 4
    assert [e["fraction"] for e in events if e.get("phase") == "verify"][-1] == 1.0

    run([syn.path], RunOptions(out_dir=tmp_path / "out2", verify=True, second_engine="shifted", clips=True))
    v = json.loads((tmp_path / "out2" / "verify.json").read_text())["files"][0]
    assert v["verdict"] == "review"
    assert any(f["kind"] == "second_opinion" for f in v["flags"])
    assert v["clips"] and (tmp_path / "out2" / "review" / v["clips"][0]).exists()
