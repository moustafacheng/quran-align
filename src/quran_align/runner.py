"""A batch: many audio files in, one output folder out.

The output folder holds:

``data.json`` ...   the chosen formats. By default ``data.json`` (QUL, per ayah) when the
                    batch has per-ayah files, ``surah-data.json`` (one timeline per surah)
                    when it has surah recordings: JSON only.
``report.json``     a short summary per input file: status, layout, surahs, ayahs, verdict,
                    error, plus any ayahs that more than one input gave. Written when the
                    run ends (also when stopped part way).
``.quran-align/``   one record per input file with everything found (words with
                    confidence, Basmala/Isti'adha, repeats, cuts, verify results), written
                    as soon as the file is done. Every format is written from these, so
                    ``quran-align export`` can write another format later without aligning
                    again, and ``--resume`` skips files already done with the same settings.
``audio/``          only with ``--cut``: per-ayah mp3s cut from surah recordings, for the
                    per-ayah ``data.json``
``verify.json``     with ``--verify``: each file's verdict and the spots to review
``review/``         with ``--clips``: a 3-second clip per spot

With ``--jobs N`` files are aligned N at a time in separate processes (``workers.py``).

Whatever happens to one file, or to one format at the end, the rest is kept: the records are
on disk before any format is written, and ``report.json`` is written last in every case.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import time
import traceback
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path

from . import __version__
from .audio import AudioError, find_audio, name_hint, require_ffmpeg
from .backends import Backend, get_backend
from .collection import Collection, build
from .cutting import cut_file
from .formats import WriteOptions, get_format, write_json
from .pipeline import RESULTS_VERSION, FileOptions, align_file
from .progress import Progress
from .result import FileResult, file_result_from_dict

REPORT = "report.json"
STATE = ".quran-align"
OUTPUTS = ("auto", "ayah", "surah", "both")
DEFAULT_FORMATS = {"ayah": ["qul"], "surah": ["qul-surah"], "both": ["qul", "qul-surah"]}


class NothingHeard(RuntimeError):
    """A file the engine could not place a single ayah (or Basmala) in."""


@dataclass
class RunOptions:
    out_dir: Path
    formats: list[str] | None = None          # None: from `output`
    output: str = "auto"                      # auto | ayah | surah | both (which formats by default)
    engine: str = "qwa"
    layout: str = "auto"
    surah: int | None = None
    first_ayah: int | None = None
    surahs: list[int] | None = None
    repeats: str = "separate"
    audio_url: str | None = None
    cues: str = "ayah"
    cut: bool = False                         # cut surah recordings into per-ayah mp3s
    cut_to: Path | None = None                # default: out_dir / "audio"
    resume: bool = False
    verify: bool = False
    second_engine: str = "qwa-perturbed"
    clips: bool = False
    models_dir: Path | None = None
    threads: int | None = None                # model threads per file; default from cores and jobs
    jobs: int = 1                             # files aligned at once, in separate processes
    reciter: str = ""
    extra: dict = field(default_factory=dict)

    def format_names(self, col: Collection | None = None) -> list[str]:
        if self.formats:
            return self.formats
        if self.output != "auto":
            return DEFAULT_FORMATS[self.output]
        if col is None:
            return []
        names = []
        if col.ayahs:
            names.append("qul")
        if col.surahs:
            names.append("qul-surah")
        return names or ["qul"]

    def align_settings(self) -> dict:
        """What decides a file's timings: with any of these changed, --resume aligns it again."""
        return {"results": RESULTS_VERSION, "engine": self.engine, "layout": self.layout, "surah": self.surah,
                "first_ayah": self.first_ayah, "surahs": self.surahs}

    def verify_settings(self) -> dict:
        return {"second_engine": self.second_engine, "clips": self.clips}

    @property
    def cut_dir(self) -> Path:
        return Path(self.cut_to) if self.cut_to else Path(self.out_dir) / "audio"

    def write_options(self) -> WriteOptions:
        return WriteOptions(self.repeats, self.audio_url, self.cues)


# -- state: report.json and one record per file ---------------------------------------

def _record_id(input_path: str) -> str:
    return hashlib.sha1(input_path.encode("utf-8")).hexdigest()[:16]


def _record_path(out_dir: Path, input_path: str) -> Path:
    return Path(out_dir) / STATE / "files" / f"{_record_id(input_path)}.json"


def load_report(out_dir: Path) -> dict:
    path = Path(out_dir) / REPORT
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            pass
    return {"files": []}


def save_report(out_dir: Path, report: dict) -> Path:
    report["tool"] = {"name": "quran-align", "version": __version__}
    report["updated"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    return write_json(Path(out_dir) / REPORT, report, indent=1)


def load_record(out_dir: Path, entry: dict) -> dict | None:
    """A file's full record. Reports written by 0.1 kept the result inline."""
    if entry.get("result"):
        return entry
    path = _record_path(out_dir, entry["input"])
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return None
    return None


def save_record(out_dir: Path, record: dict) -> Path:
    return write_json(_record_path(out_dir, record["input"]), record)


def all_records(out_dir: Path) -> list[dict]:
    """Every file record in an output folder (and those a 0.1 report.json kept inline)."""
    out_dir = Path(out_dir)
    found: dict[str, dict] = {}
    for entry in load_report(out_dir).get("files", []):
        if entry.get("result"):
            found[entry["input"]] = entry
    folder = out_dir / STATE / "files"
    if folder.exists():
        for path in sorted(folder.glob("*.json")):
            try:
                rec = json.loads(path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                continue
            found[rec["input"]] = rec
    return list(found.values())


def records(out_dir: Path) -> list[dict]:
    """The aligned files' records with their results as objects, for the writers."""
    return [{**rec, "result": file_result_from_dict(rec["result"])}
            for rec in all_records(out_dir) if rec.get("status") == "ok" and rec.get("result")]


def _summary(record: dict) -> dict:
    """The short report.json line for a record."""
    keep = ("input", "size", "mtime", "settings", "aligned_at", "audio", "status", "error", "problems", "last_error")
    out = {k: record[k] for k in keep if k in record}
    r = record.get("result")
    if r:
        out.update(layout=r["layout"], surahs=sorted({a["surah"] for a in r["ayahs"]} | {int(s) for s in r["basmala"]}),
                   ayahs=len(r["ayahs"]), basmala=bool(r["basmala"]), istiadha=r.get("istiadha") is not None)
    if record.get("verify"):
        out.update(verdict=record["verify"]["verdict"], flags=len(record["verify"]["flags"]))
    return out


def _fingerprint(path: Path) -> dict:
    st = path.stat()
    return {"input": str(path.resolve()), "size": st.st_size, "mtime": int(st.st_mtime)}


def _audio_ref(path: Path, out_dir: Path) -> str:
    try:
        return Path(os.path.relpath(path.resolve(), out_dir.resolve())).as_posix()
    except ValueError:      # another drive on Windows
        return str(path.resolve())


# -- writing ------------------------------------------------------------------------

def write_formats(col: Collection, out_dir: Path, names: list[str], opts: WriteOptions,
                  errors: dict[str, str] | None = None) -> list[Path]:
    """Write each format. With ``errors``, one that cannot be written is noted there (name ->
    message) and the others are still written; without, it raises."""
    paths = []
    for name in names:
        try:
            paths += get_format(name).write(col, out_dir, opts)
        except Exception as e:
            if errors is None:
                raise
            errors[name] = f"{type(e).__name__}: {e}"
    return paths


def export(report_dir: Path, out_dir: Path | None, names: list[str], opts: WriteOptions) -> list[Path]:
    """Write formats from an output folder's records, without aligning again."""
    report_dir = Path(report_dir)
    out_dir = Path(out_dir or report_dir)
    if out_dir.resolve() != report_dir.resolve():
        opts = replace(opts, source=str(report_dir.resolve()))
    col = build(records(report_dir), out_dir)
    return write_formats(col, out_dir, names, opts)


# -- one file ---------------------------------------------------------------------------

_engines: dict[tuple, Backend] = {}


def _engine(name: str, models_dir, threads) -> Backend:
    """One engine per process and settings: the model is loaded once, not per file."""
    key = (name, str(models_dir), threads)
    if key not in _engines:
        _engines[key] = get_backend(name, models_dir=models_dir, threads=threads)
    return _engines[key]


def stages_left(old: dict | None, fp: dict, options: RunOptions) -> frozenset[str]:
    """What is still to do for a file, given its record from an earlier run: with --verify
    added, only the check; with --cut added, the cut (and the check of where it cuts)."""
    wanted = {"align"} | ({"cut"} if options.cut else set()) | ({"verify"} if options.verify else set())
    if not old or old.get("status") != "ok" or not old.get("result") \
            or any(old.get(k) != fp[k] for k in ("size", "mtime")):
        return frozenset(wanted)
    done = old.get("settings") or {}
    if any(done.get(k) != v for k, v in options.align_settings().items()):
        return frozenset(wanted)
    left = set()
    if options.cut and old["result"]["layout"] == "surah" and not _cuts_there(old, options):
        left |= {"cut", "verify"}
    if not old.get("verify") or any(done.get(k) != v for k, v in options.verify_settings().items()):
        left.add("verify")
    return frozenset(left & wanted)


def _cuts_there(record: dict, options: RunOptions) -> bool:
    cuts = [Path(options.out_dir) / c["audio"] for c in (record.get("cuts") or {}).values()]
    folder = options.cut_dir.resolve()
    return bool(cuts) and all(p.exists() and p.resolve().parent == folder for p in cuts)


def _found(fr: FileResult) -> dict:
    """What was found in a file, for a GUI's chips."""
    return {"layout": fr.layout, "surahs": fr.surahs, "first_ayah": fr.ayahs[0].ayah if fr.ayahs else None,
            "basmala": bool(fr.basmala), "istiadha": fr.istiadha is not None}


def _done_fields(record: dict, out_dir: Path) -> dict:
    """``file_done``'s fields for a file with a result, aligned now or in an earlier run."""
    fr = file_result_from_dict(record["result"])
    out = {"ayahs": len(fr.ayahs), **_found(fr)}
    check = record.get("verify")
    if check:
        out.update(verdict=check["verdict"], flags=len(check["flags"]), failures=len(check["failures"]))
    if record.get("problems"):
        out["problems"] = record["problems"]
    out["outputs"] = [str(_record_path(out_dir, record["input"]))] \
        + [str(Path(out_dir) / c["audio"]) for c in (record.get("cuts") or {}).values()] \
        + [str(Path(out_dir) / "review" / c) for c in (check or {}).get("clips", [])]
    return out


def _now() -> str:
    return datetime.now().isoformat(timespec="milliseconds")


def _fail(record: dict, out_dir: Path, message: str) -> dict:
    """Records a failure. Timings an earlier run got from the same audio are kept, with the
    error noted beside them: a run that fails must not leave less than there was."""
    record = {**record, "status": "failed", "error": message}
    old = load_record(out_dir, {"input": record["input"]})
    same = old and all(record.get(k) in (None, old.get(k)) for k in ("size", "mtime"))
    try:
        if same and old.get("status") == "ok" and old.get("result"):
            save_record(out_dir, {**old, "last_error": message})
        else:
            save_record(out_dir, record)
    except OSError as e:        # a full disk: the run goes on, and says so in the event
        record["error"] = f"{message} (and its record could not be saved: {e})"
    return record


def process_file(path: Path, options: RunOptions, index: int, total: int, listener,
                 engine: Backend | None = None) -> dict:
    """Align (cut, verify) one file, or with ``resume`` what an earlier run left to do.
    Returns its record; never raises for a bad file."""
    out_dir = Path(options.out_dir)
    progress = Progress(listener)
    scope = progress.scoped(file=str(path), index=index, total=total)
    record = {"input": str(path.resolve()), "status": "failed"}
    scope.emit("file_start")
    try:
        fp = _fingerprint(path)
        old = load_record(out_dir, record) if options.resume else None
        left = stages_left(old, fp, options)
        align_p = scope.part(0.0, 1.0, phase="align")
        if "align" in left:
            record.update(fp, settings=options.align_settings(), audio=_audio_ref(path, out_dir))
            engine = engine or _engine(options.engine, options.models_dir, options.threads)
            file_opts = FileOptions(options.layout, options.surah, options.first_ayah, options.surahs)
            fr = align_file(path, engine, file_opts, align_p.part(0.0, 0.9 if options.cut else 1.0))
            if fr.layout == "basmala" and not fr.basmala:
                raise NothingHeard(f"{path.name}: no Basmala heard in this file")
            if fr.layout != "basmala" and not fr.ayahs:
                raise NothingHeard(f"{path.name}: no ayah could be placed in this file "
                                   "(too short, silent, or not the surah its name or --surah says)")
            record.update(status="ok", result=fr.to_dict(), aligned_at=_now())
        else:
            record = {k: v for k, v in old.items() if k not in ("problems", "last_error")}
            fr = file_result_from_dict(old["result"])
            scope.emit("detected", **_found(fr), preliminary=False)
        # The timings are saved before the cut and the check: neither can lose them, and
        # --resume picks up from here.
        save_record(out_dir, record)
        problems = []
        if "cut" in left and fr.layout == "surah":
            record.pop("cuts", None)
            try:
                record["cuts"] = cut_file(fr, options.cut_dir, out_dir, align_p.part(0.9, 1.0))
            except Exception as e:
                problems.append(f"cutting into ayahs failed: {e}")
        align_p.fraction(1.0, stage="write")
        if "verify" in left:
            record.pop("verify", None)
            try:
                record["verify"] = _verify(fr, record, options, scope.part(0.0, 1.0, phase="verify"))
                record["settings"] = {**record["settings"], **options.verify_settings()}
            except Exception as e:
                problems.append(f"the self-check could not run: {type(e).__name__}: {e}")
        if problems:
            record["problems"] = problems
        save_record(out_dir, record)
        scope.emit("file_done", status="ok", **_done_fields(record, out_dir))
    except Exception as e:  # one bad file must not stop a batch
        if os.environ.get("QURAN_ALIGN_DEBUG"):
            record["traceback"] = traceback.format_exc()
        record = _fail(record, out_dir, f"{type(e).__name__}: {e}")
        scope.emit("error", message=record["error"])
        scope.emit("file_done", status="failed", ayahs=0, outputs=[])
    return record


def _verify(fr: FileResult, record: dict, options: RunOptions, progress) -> dict:
    from .verify import verify_file
    second = _engine(options.second_engine, options.models_dir, options.threads) \
        if options.second_engine and options.second_engine != "none" else None
    cut_points = [c["start_ms"] for c in (record.get("cuts") or {}).values() if c["start_ms"] > 0]
    clips_dir = Path(options.out_dir) / "review" if options.clips else None
    return verify_file(fr, second, cut_points, clips_dir, progress).to_dict()


def _outcome(record: dict) -> dict:
    """What the run counts of a file (a worker sends this back, not every word)."""
    return {"status": record["status"], "problems": bool(record.get("problems")),
            "verdict": (record.get("verify") or {}).get("verdict")}


def _work(item: tuple[int, str], listener, options: RunOptions, total: int) -> dict:
    """One file, in a worker process."""
    index, path = item
    return _outcome(process_file(Path(path), options, index, total, listener))


# -- the run ------------------------------------------------------------------------

def _default_threads(jobs: int) -> int:
    cores = os.cpu_count() or 2
    return max(1, min(4, cores // max(1, jobs)))


def check_formats(options: RunOptions) -> None:
    """Raises ValueError for a format, spec or --audio-url that cannot work: before the first
    file, not after hours of aligning."""
    from .formats import sample_audio_url
    sample_audio_url(options.write_options())
    for name in options.formats or []:
        get_format(name).check(options.write_options())


def run(inputs: list[Path], options: RunOptions, listener=None, backend: Backend | None = None) -> dict:
    """Align every input file, cut (with ``cut``), verify (with ``verify``) and write the
    formats. Returns the run summary (also the ``run_done`` event)."""
    require_ffmpeg()
    check_formats(options)
    files = find_audio([Path(p) for p in inputs])
    if not files:
        raise AudioError("no audio files in " + ", ".join(str(p) for p in inputs) if inputs else "no audio files given")
    out_dir = Path(options.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    if backend is not None and options.jobs > 1:
        options = replace(options, jobs=1)      # an engine object cannot be sent to other processes
    if options.threads is None:
        options = replace(options, threads=_default_threads(options.jobs))
    progress = Progress(listener)
    phases = ["align", "verify"] if options.verify else ["align"]
    progress.emit("run_start", total=len(files), phases=phases, out=str(out_dir))

    # Load the models once, up front: a model that cannot be found or downloaded stops the
    # run here instead of failing every file in turn.
    engine = backend or _engine(options.engine, options.models_dir, options.threads)
    engine.prepare()
    if options.verify and options.second_engine and options.second_engine != "none":
        _engine(options.second_engine, options.models_dir, options.threads).prepare()

    counts = {"ok": 0, "failed": 0, "skipped": 0}
    verdicts: dict[str, int] = {}
    problems = 0
    todo: list[tuple[int, Path]] = []
    for index, path in enumerate(files):
        hint = name_hint(path)
        scope = progress.scoped(file=str(path), index=index, total=len(files))
        if options.surahs and hint.surah and hint.surah not in options.surahs:
            counts["skipped"] += 1
            scope.emit("file_done", status="skipped", reason="surah not in --surahs", ayahs=0, outputs=[])
            continue
        if options.resume:
            try:
                fp = _fingerprint(path)
            except OSError:         # gone since it was listed: process_file says so
                fp = None
            old = load_record(out_dir, {"input": fp["input"]}) if fp else None
            if old and not stages_left(old, fp, options):
                counts["skipped"] += 1
                scope.emit("file_done", status="skipped", reason="done before (--resume)", **_done_fields(old, out_dir))
                continue
        todo.append((index, path))

    def finish(outcome: dict) -> None:
        # The record itself was saved as soon as its file was done; report.json is
        # written once at the end, so a long batch does not rewrite it after every file.
        nonlocal problems
        counts["ok" if outcome["status"] == "ok" else "failed"] += 1
        problems += outcome["problems"]
        if outcome["verdict"]:
            verdicts[outcome["verdict"]] = verdicts.get(outcome["verdict"], 0) + 1

    stopped: BaseException | None = None
    try:
        if options.jobs <= 1 or len(todo) <= 1:
            for index, path in todo:
                finish(_outcome(process_file(path, options, index, len(files), progress.relay, engine)))
        else:
            _run_parallel(todo, len(files), options, progress, finish)
    except (KeyboardInterrupt, Exception) as e:
        stopped = e

    _remove_partial(options)
    # Write the formats and report.json from every file done so far, even when stopped part way.
    outputs, warnings, unwritten = _write_outputs(options, engine)
    for w in warnings:
        progress.emit("warning", code=w["code"], message=w["message"])
    summary = {**counts, "outputs": outputs}
    if options.verify:
        summary["verdicts"] = verdicts
    if problems:
        summary["problems"] = problems
    if unwritten:
        summary["not_written"] = unwritten
    progress.emit("run_done", **summary, **({"interrupted": True} if stopped else {}))
    if stopped:
        raise stopped
    return summary


def _remove_partial(options: RunOptions) -> None:
    """Removes the mp3s a stopped or crashed worker was in the middle of writing."""
    found = list(options.cut_dir.glob("[0-9]*.mp3.part")) if options.cut else []
    if options.clips:
        found += (Path(options.out_dir) / "review").glob("*/*.mp3.part")
    for p in found:
        with contextlib.suppress(OSError):
            p.unlink()


def _write_outputs(options: RunOptions, engine: Backend) -> tuple[list[str], list[dict], list[str]]:
    """The formats, verify.json and report.json, from the records on disk. Returns the files
    written, the warnings, and the names of the formats that could not be written."""
    out_dir = Path(options.out_dir)
    every = all_records(out_dir)
    warnings: list[dict] = []
    errors: dict[str, str] = {}
    outputs: list[str] = []
    try:
        col = build([{**r, "result": file_result_from_dict(r["result"])} for r in every
                     if r.get("status") == "ok" and r.get("result")], out_dir)
        col.reciter = options.reciter
        names = options.format_names(col)
        outputs = [str(p) for p in write_formats(col, out_dir, names, options.write_options(), errors)]
        warnings = _warnings(col, options, names)
    except Exception as e:
        errors["output"] = f"{type(e).__name__}: {e}"
    warnings += [{"code": "format", "message": f"{name} could not be written: {e}. The timings are saved; "
                  "write it again with `quran-align export`", "items": [name]} for name, e in errors.items()]
    report = {"engine": engine.info(), "files": [_summary(r) for r in every], "warnings": warnings}
    if options.verify:
        checks = [r["verify"] for r in every if r.get("status") == "ok" and r.get("verify")]
        outputs.append(str(write_json(out_dir / "verify.json", {"files": checks}, indent=1)))
    outputs.append(str(save_report(out_dir, report)))
    return outputs, warnings, list(errors)


def _warnings(col: Collection, options: RunOptions, names: list[str]) -> list[dict]:
    out = []
    if col.conflicts:
        out.append({"code": "conflict", "message": f"{len(col.conflicts)} ayahs or surahs came from more than one "
                    "input file; one was kept", "items": col.conflicts[:50]})
    for s in col.split:
        out.append({"code": "split_surah", "message": f"surah {s['surah']} is in {s['files']} files, but its timeline can "
                    f"follow only one: {Path(s['kept']).name} was kept, without ayahs {s['missing']}"
                    + ("" if options.cut else ". Add --cut to get every ayah in data.json"), "items": [s]})
    scopes = {n: get_format(n).scope for n in names}
    if col.uncut and "ayah" in scopes.values():
        out.append({"code": "uncut", "message": "per-ayah output needs one mp3 per ayah; surah recordings "
                    "were not cut (add --cut), so their ayahs are only in the surah timeline",
                    "items": col.uncut[:50]})
    # Asked for by name, and nothing to write it from ("auto" and "both" are not asking).
    for n in options.formats or []:
        if scopes.get(n) == "surah" and not col.surahs:
            out.append({"code": "empty", "message": f"{n} was not written: it needs surah recordings, "
                        "and these are one file per ayah", "items": [n]})
    return out


def _run_parallel(todo, total, options: RunOptions, progress: Progress, finish) -> None:
    import multiprocessing as mp

    from .workers import run_parallel

    def lost(item, exitcode) -> dict:
        index, path = item
        how = f"signal {-exitcode}" if exitcode and exitcode < 0 else f"exit status {exitcode}"
        scope = progress.scoped(file=path, index=index, total=total)
        record = {"input": str(Path(path).resolve())}
        try:
            record.update(_fingerprint(Path(path)))
        except OSError:
            pass
        record = _fail(record, options.out_dir, f"the process working on it ended ({how}), perhaps out of memory; "
                       "try again with fewer --jobs")
        scope.emit("error", message=record["error"])
        scope.emit("file_done", status="failed", ayahs=0, outputs=[])
        return _outcome(record)

    ctx = mp.get_context(options.extra.get("mp_context"))
    run_parallel([(i, str(p)) for i, p in todo], options.jobs, ctx, _work, (options, total), progress.relay, finish, lost)


def clear_engines() -> None:
    """Forget the engines loaded in this process (tests, or after changing models)."""
    _engines.clear()
