"""What a batch keeps when something goes wrong part way: a stop, a crash, a bad file, a bad
format, and what --resume then still has to do."""

import json
import os
import signal
import threading
import time

import multiprocessing as mp
import pytest
from conftest import needs_ffmpeg, quran_words, synthetic_recording

import quran_align.runner as runner
from quran_align.cli import main
from quran_align.runner import RunOptions, run

needs_fork = pytest.mark.skipif("fork" not in mp.get_all_start_methods(), reason="workers must see the synthetic model")
FORK = {"mp_context": "fork"}


def surah(tmp_path, model, number, count, name=None):
    parts = [("ayah", number, a, quran_words(number, a), None) for a in range(1, count + 1)]
    return model.add(synthetic_recording(tmp_path / "in" / (name or f"{number}.wav"), parts)).path


def three(tmp_path, model):
    return [surah(tmp_path, model, 112, 4), surah(tmp_path, model, 113, 5), surah(tmp_path, model, 114, 6)]


def surahs_in(out):
    return list(json.loads((out / "surah-data.json").read_text()))


def report_of(out):
    return {os.path.basename(f["input"]): f for f in json.loads((out / "report.json").read_text())["files"]}


# -- stopping -----------------------------------------------------------------------

def slow_after_the_first(monkeypatch, tmp_path):
    """The first file is aligned; the others take a minute each, in an ffmpeg-like child."""
    real = runner.process_file
    pids = tmp_path / "pids"
    pids.mkdir()

    def process(path, options, index, *a, **k):
        if index == 0:
            return real(path, options, index, *a, **k)
        options.cut_dir.mkdir(parents=True, exist_ok=True)
        (options.cut_dir / f"11300{index}.mp3.part").touch()      # what ffmpeg was writing
        import subprocess
        child = subprocess.Popen(["sleep", "60"])
        (pids / f"{os.getpid()}").touch()
        (pids / f"{child.pid}").touch()
        child.wait()
        return {"status": "ok"}

    monkeypatch.setattr(runner, "process_file", process)
    return pids


def alive(pid):
    try:
        with open(f"/proc/{pid}/stat") as f:
            return f.read().rsplit(")", 1)[1].split()[0] != "Z"
    except FileNotFoundError:
        return False
    except OSError:
        return True


@needs_ffmpeg
@needs_fork
@pytest.mark.parametrize("sig", [signal.SIGINT, signal.SIGTERM])
def test_stop_writes_what_is_done_and_ends_the_workers(tmp_path, synthetic_model, monkeypatch, sig, capsys):
    files = three(tmp_path, synthetic_model)
    pids = slow_after_the_first(monkeypatch, tmp_path)
    real = runner.RunOptions
    monkeypatch.setattr(runner, "RunOptions", lambda **k: real(**k, extra=FORK))
    out = tmp_path / "out"

    def stop_when_busy():
        for _ in range(200):
            if (out / ".quran-align" / "files").exists() and len(list(pids.iterdir())) >= 4:
                break
            time.sleep(0.05)
        os.kill(os.getpid(), sig)       # what a GUI's Stop does: to this process only

    threading.Thread(target=stop_when_busy).start()
    t0 = time.monotonic()
    code = main(["align", *map(str, files), "--out", str(out), "--jobs", "2", "--cut", "--progress", "jsonl"])
    assert code == 130 and time.monotonic() - t0 < 20
    assert surahs_in(out) == ["112"] and list(report_of(out)) == ["112.wav"]
    assert sorted(p.name for p in (out / "audio").iterdir()) == [f"11200{a}.mp3" for a in range(1, 5)]
    last = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert last["event"] == "run_done" and last["interrupted"] and last["ok"] == 1
    if os.path.exists("/proc/self/stat"):
        assert not [p for p in (int(x.name) for x in pids.iterdir()) if alive(p)]


# -- crashes and lost files -----------------------------------------------------------

@needs_ffmpeg
@needs_fork
def test_a_worker_that_dies_costs_only_its_file(tmp_path, synthetic_model, monkeypatch):
    files = three(tmp_path, synthetic_model)
    real = runner.process_file

    def process(path, options, index, *a, **k):
        if index == 1:
            os.kill(os.getpid(), signal.SIGKILL)        # what running out of memory looks like
        return real(path, options, index, *a, **k)

    monkeypatch.setattr(runner, "process_file", process)
    events = []
    summary = run(files, RunOptions(out_dir=tmp_path / "out", jobs=2, extra=FORK), listener=events.append)
    assert (summary["ok"], summary["failed"]) == (2, 1)
    assert surahs_in(tmp_path / "out") == ["112", "114"]
    assert "signal 9" in report_of(tmp_path / "out")["113.wav"]["error"]
    assert [e["status"] for e in events if e["event"] == "file_done" and e["index"] == 1] == ["failed"]


@needs_ffmpeg
def test_a_file_gone_before_its_turn(tmp_path, synthetic_model, monkeypatch):
    files = three(tmp_path, synthetic_model)
    real = runner.process_file

    def process(path, options, index, *a, **k):
        if index == 0:
            files[1].unlink()
        return real(path, options, index, *a, **k)

    monkeypatch.setattr(runner, "process_file", process)
    summary = run(files, RunOptions(out_dir=tmp_path / "out"))
    assert (summary["ok"], summary["failed"]) == (2, 1)
    assert surahs_in(tmp_path / "out") == ["112", "114"]


@needs_ffmpeg
def test_a_failed_run_keeps_the_timings_there_were(tmp_path, synthetic_model, monkeypatch):
    path, out = surah(tmp_path, synthetic_model, 112, 4), tmp_path / "out"
    run([path], RunOptions(out_dir=out))
    real = runner.align_file

    def broken(*a, **k):
        raise OSError("disk trouble")
    monkeypatch.setattr(runner, "align_file", broken)
    assert run([path], RunOptions(out_dir=out))["failed"] == 1
    assert surahs_in(out) == ["112"]
    f = report_of(out)["112.wav"]
    assert f["status"] == "ok" and "disk trouble" in f["last_error"]
    monkeypatch.setattr(runner, "align_file", real)
    run([path], RunOptions(out_dir=out))
    assert "last_error" not in report_of(out)["112.wav"]


@needs_ffmpeg
def test_a_check_or_cut_that_fails_keeps_the_timings(tmp_path, synthetic_model, monkeypatch):
    import quran_align.verify as verify
    path, out = surah(tmp_path, synthetic_model, 112, 4), tmp_path / "out"
    options = RunOptions(out_dir=out, verify=True, second_engine="none", cut=True)

    def broken(*a, **k):
        raise RuntimeError("no")
    with monkeypatch.context() as m:
        m.setattr(verify, "verify_file", broken)
        m.setattr(runner, "cut_file", broken)
        events = []
        summary = run([path], options, listener=events.append)
    assert (summary["ok"], summary["failed"], summary["problems"]) == (1, 0, 1)
    assert len(next(e for e in events if e["event"] == "file_done")["problems"]) == 2
    assert surahs_in(out) == ["112"]
    # --resume does what is missing, without aligning again
    monkeypatch.setattr(runner, "align_file", broken)
    options.resume = True
    summary = run([path], options)
    assert summary["ok"] == 1 and "problems" not in summary and summary["verdicts"]
    assert len(list((out / "audio").glob("*.mp3"))) == 4 and len(json.loads((out / "data.json").read_text())) == 4


# -- resuming ------------------------------------------------------------------------

@needs_ffmpeg
def test_resume_does_only_what_is_missing(tmp_path, synthetic_model, monkeypatch):
    path, out = surah(tmp_path, synthetic_model, 112, 4), tmp_path / "out"
    aligned = []
    real = runner.align_file
    monkeypatch.setattr(runner, "align_file", lambda *a, **k: aligned.append(1) or real(*a, **k))

    def again(**k):
        aligned.clear()
        s = run([path], RunOptions(out_dir=out, resume=True, second_engine="none", **k))
        return len(aligned), s["ok"], s["skipped"]

    assert again() == (1, 1, 0)
    assert again() == (0, 0, 1)
    assert again(verify=True) == (0, 1, 0)              # only the check
    assert again(verify=True) == (0, 0, 1)
    assert again(verify=True, clips=True) == (0, 1, 0)
    assert again(cut=True) == (0, 1, 0)                 # only the cut
    (out / "audio" / "112002.mp3").unlink()
    assert again(cut=True) == (0, 1, 0) and (out / "audio" / "112002.mp3").exists()
    assert again(first_ayah=1) == (1, 1, 0)             # other timings: aligned again
    # a file done by a version that timed things otherwise
    record = next((out / ".quran-align" / "files").glob("*.json"))
    r = json.loads(record.read_text())
    r["settings"].pop("results")
    record.write_text(json.dumps(r))
    assert again(first_ayah=1) == (1, 1, 0)


@needs_ffmpeg
def test_a_skipped_file_says_what_an_earlier_run_found(tmp_path, synthetic_model):
    path, out = surah(tmp_path, synthetic_model, 112, 4), tmp_path / "out"
    options = RunOptions(out_dir=out, verify=True, second_engine="none", resume=True)
    first, second = [], []
    run([path], options, listener=first.append)
    run([path], options, listener=second.append)
    done, skipped = ([e for e in es if e["event"] == "file_done"][0] for es in (first, second))
    assert skipped.pop("status") == "skipped" and done.pop("status") == "ok"
    assert skipped.pop("reason") and skipped.pop("t") >= 0 and done.pop("t") >= 0
    assert skipped == done and done["verdict"] and done["surahs"] == [112] and done["layout"] == "surah"


# -- writing --------------------------------------------------------------------------

@needs_ffmpeg
def test_a_bad_template_or_spec_stops_before_the_first_file(tmp_path, synthetic_model, capsys):
    path = surah(tmp_path, synthetic_model, 112, 4)
    spec = tmp_path / "bad.json"
    spec.write_text(json.dumps({"item": {"x": "$nope"}}))
    for extra in (["--audio-url", "https://x/{reciter}/{file}"], ["--format", str(spec)]):
        assert main(["align", str(path), "--out", str(tmp_path / "out"), "--progress", "jsonl", *extra]) == 2
        said = capsys.readouterr()
        assert said.out == "" and ("reciter" in said.err or "nope" in said.err)


@needs_ffmpeg
def test_a_format_that_fails_on_the_data_does_not_lose_the_others(tmp_path, synthetic_model, capsys):
    files = three(tmp_path, synthetic_model)[:2]
    spec = tmp_path / "one.json"        # fine for one surah, not for two
    spec.write_text(json.dumps({"scope": "surah", "container": "single", "file": "one.json", "item": {"s": "$surah"}}))
    out = tmp_path / "out"
    code = main(["align", *map(str, files), "--out", str(out), "--format", f"{spec},qul-surah", "--progress", "jsonl"])
    events = [json.loads(x) for x in capsys.readouterr().out.splitlines()]
    assert code == 1 and surahs_in(out) == ["112", "113"] and len(report_of(out)) == 2
    assert [e["code"] for e in events if e["event"] == "warning"] == ["format"]
    assert events[-1]["event"] == "run_done" and events[-1]["not_written"] == [str(spec)]


# -- the command line --------------------------------------------------------------------

@needs_ffmpeg
def test_files_from_a_list(tmp_path, synthetic_model, monkeypatch, capsys):
    import io
    files = three(tmp_path, synthetic_model)
    listed = tmp_path / "list.txt"
    listed.write_text("\n".join(map(str, files[:2])) + "\n")
    assert main(["align", "--files-from", str(listed), "--out", str(tmp_path / "a"), "--progress", "none"]) == 0
    assert surahs_in(tmp_path / "a") == ["112", "113"]
    monkeypatch.setattr("sys.stdin", io.StringIO(str(files[2])))
    assert main(["align", "--files-from", "-", "--out", str(tmp_path / "b"), "--progress", "none"]) == 0
    assert surahs_in(tmp_path / "b") == ["114"]
    assert main(["align", "--out", str(tmp_path / "c")]) == 2
    (tmp_path / "empty").mkdir()
    assert main(["align", str(tmp_path / "empty"), "--out", str(tmp_path / "c")]) == 2
    assert "no audio files in" in capsys.readouterr().err


@needs_ffmpeg
def test_verify_goes_on_past_a_file_that_moved(tmp_path, synthetic_model, capsys):
    files, out = three(tmp_path, synthetic_model)[:2], tmp_path / "out"
    assert main(["align", *map(str, files), "--out", str(out), "--progress", "none"]) == 0
    files[0].unlink()
    assert main(["verify", str(out), "--second-engine", "none", "--progress", "jsonl"]) == 1
    done = [e for e in map(json.loads, capsys.readouterr().out.splitlines()[2:]) if e["event"] == "file_done"]
    assert [e["status"] for e in done] == ["failed", "ok"] or [e["status"] for e in done] == ["ok", "failed"]


@needs_ffmpeg
def test_align_says_when_the_check_failed(tmp_path, synthetic_model, monkeypatch):
    import quran_align.verify as verify
    path = surah(tmp_path, synthetic_model, 112, 4)
    monkeypatch.setattr(verify, "hard_checks", lambda fr, check: check.failures.append(verify.Spot("order", 0)))
    args = ["align", str(path), "--out", str(tmp_path / "out"), "--second-engine", "none", "--progress", "none"]
    assert main(args) == 0 and main([*args, "--verify"]) == 1
