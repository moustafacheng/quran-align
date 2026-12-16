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

With ``--jobs N`` files are aligned N at a time in separate processes.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
import traceback
from dataclasses import dataclass, field, replace
from pathlib import Path

from . import __version__
from .audio import find_audio, name_hint, require_ffmpeg
from .backends import Backend, get_backend
from .collection import Collection, build
from .cutting import cut_file
from .formats import WriteOptions, get_format, write_json
from .pipeline import FileOptions, align_file
from .progress import Progress
from .result import file_result_from_dict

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

    def settings(self) -> dict:
        """What decides a file's result: a file done with other settings is aligned again
        on --resume."""
        return {"engine": self.engine, "layout": self.layout, "surah": self.surah, "first_ayah": self.first_ayah,
                "surahs": self.surahs, "cut": self.cut, "verify": self.verify,
                "second_engine": self.second_engine if self.verify else None}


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
    keep = ("input", "size", "mtime", "settings", "aligned_at", "audio", "status", "error")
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
        return os.path.relpath(path.resolve(), out_dir.resolve())
    except ValueError:      # another drive on Windows
        return str(path.resolve())


# -- writing ------------------------------------------------------------------------

def write_formats(col: Collection, out_dir: Path, names: list[str], opts: WriteOptions) -> list[Path]:
    paths = []
    for name in names:
        paths += get_format(name).write(col, out_dir, opts)
    return paths


def export(report_dir: Path, out_dir: Path | None, names: list[str], opts: WriteOptions) -> list[Path]:
    """Write formats from an output folder's records, without aligning again."""
    report_dir = Path(report_dir)
    out_dir = Path(out_dir or report_dir)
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


def process_file(path: Path, options: RunOptions, index: int, total: int, listener,
                 engine: Backend | None = None) -> dict:
    """Align (cut, verify) one file. Returns its record; never raises for a bad file."""
    out_dir = Path(options.out_dir)
    progress = Progress(listener)
    scope = progress.scoped(file=str(path), index=index, total=total)
    fp = _fingerprint(path)
    record = {**fp, "settings": options.settings(), "audio": _audio_ref(path, out_dir), "status": "failed"}
    scope.emit("file_start")
    outputs: list[str] = []
    try:
        engine = engine or _engine(options.engine, options.models_dir, options.threads)
        align_p = scope.part(0.0, 1.0, phase="align")
        file_opts = FileOptions(options.layout, options.surah, options.first_ayah, options.surahs)
        fr = align_file(path, engine, file_opts, align_p.part(0.0, 0.9 if options.cut else 1.0))
        if fr.layout == "basmala" and not fr.basmala:
            raise NothingHeard(f"{path.name}: no Basmala heard in this file")
        if fr.layout != "basmala" and not fr.ayahs:
            raise NothingHeard(f"{path.name}: no ayah could be placed in this file "
                               "(too short, silent, or not the surah its name or --surah says)")
        record["result"] = fr.to_dict()
        if options.cut and fr.layout == "surah":
            cut_dir = Path(options.cut_to) if options.cut_to else out_dir / "audio"
            record["cuts"] = cut_file(fr, cut_dir, out_dir, align_p.part(0.9, 1.0))
            outputs += [str(out_dir / c["audio"]) for c in record["cuts"].values()]
        align_p.fraction(1.0, stage="write")
        done = {"status": "ok", "ayahs": len(fr.ayahs)}
        if options.verify:
            from .verify import verify_file
            second = _engine(options.second_engine, options.models_dir, options.threads) \
                if options.second_engine and options.second_engine != "none" else None
            cut_points = [c["start_ms"] for c in (record.get("cuts") or {}).values() if c["start_ms"] > 0]
            check = verify_file(fr, second, cut_points, out_dir / "review" if options.clips else None,
                                scope.part(0.0, 1.0, phase="verify"))
            record["verify"] = check.to_dict()
            outputs += [str(out_dir / "review" / c) for c in check.clips]
            done.update(verdict=check.verdict, flags=len(check.flags), failures=len(check.failures))
        record["status"] = "ok"
        record["aligned_at"] = time.strftime("%Y-%m-%dT%H:%M:%S") + f".{int(time.time() * 1000) % 1000:03d}"
        outputs.insert(0, str(save_record(out_dir, record)))
        scope.emit("file_done", outputs=outputs, **done)
    except Exception as e:  # one bad file must not stop a batch
        record["error"] = f"{type(e).__name__}: {e}"
        if os.environ.get("QURAN_ALIGN_DEBUG"):
            record["traceback"] = traceback.format_exc()
        save_record(out_dir, record)
        scope.emit("error", message=record["error"])
        scope.emit("file_done", status="failed", ayahs=0, outputs=[])
    return record


def _worker(path: str, options: RunOptions, index: int, total: int, queue) -> dict:
    return process_file(Path(path), options, index, total, queue.put if queue is not None else None)


# -- the run ------------------------------------------------------------------------

def _default_threads(jobs: int) -> int:
    cores = os.cpu_count() or 2
    return max(1, min(4, cores // max(1, jobs)))


def run(inputs: list[Path], options: RunOptions, listener=None, backend: Backend | None = None) -> dict:
    """Align every input file, cut (with ``cut``), verify (with ``verify``) and write the
    formats. Returns the run summary (also the ``run_done`` event)."""
    require_ffmpeg()
    out_dir = Path(options.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    for n in options.formats or []:            # fail early on a bad format, before any slow work
        get_format(n)
    if options.threads is None:
        options = replace(options, threads=_default_threads(options.jobs))
    progress = Progress(listener)
    files = find_audio([Path(p) for p in inputs])
    phases = ["align", "verify"] if options.verify else ["align"]
    progress.emit("run_start", total=len(files), phases=phases, out=str(out_dir))

    # Load the models once, up front: a model that cannot be found or downloaded stops the
    # run here instead of failing every file in turn.
    engine = backend or _engine(options.engine, options.models_dir, options.threads)
    engine.prepare()
    if options.verify and options.second_engine and options.second_engine != "none":
        _engine(options.second_engine, options.models_dir, options.threads).prepare()

    settings = options.settings()
    ok = failed = skipped = 0
    todo: list[tuple[int, Path]] = []
    for index, path in enumerate(files):
        hint = name_hint(path)
        scope = progress.scoped(file=str(path), index=index, total=len(files))
        if options.surahs and hint.surah and hint.surah not in options.surahs:
            skipped += 1
            scope.emit("file_done", status="skipped", reason="surah not in --surahs", ayahs=0, outputs=[])
            continue
        fp = _fingerprint(path)
        old = load_record(out_dir, {"input": fp["input"]}) if options.resume else None
        if old and old.get("status") == "ok" and old.get("size") == fp["size"] \
                and old.get("mtime") == fp["mtime"] and old.get("settings", settings) == settings:
            skipped += 1
            scope.emit("file_done", status="skipped", reason="done before (--resume)",
                       ayahs=len((old.get("result") or {}).get("ayahs", [])), outputs=[])
            continue
        todo.append((index, path))

    def finish(record: dict) -> None:
        # The record itself was saved as soon as its file was done; report.json is
        # written once at the end, so a long batch does not rewrite it after every file.
        nonlocal ok, failed
        if record["status"] == "ok":
            ok += 1
        else:
            failed += 1

    def forward(event: dict) -> None:
        fields = {k: v for k, v in event.items() if k not in ("event", "t")}
        progress.emit(event["event"], **fields)

    interrupted = False
    try:
        if options.jobs <= 1 or len(todo) <= 1:
            for index, path in todo:
                finish(process_file(path, options, index, len(files), forward, engine))
        else:
            _run_parallel(todo, len(files), options, forward, finish)
    except KeyboardInterrupt:
        interrupted = True

    # Write the formats and report.json from every file done so far, even when stopped part way.
    every = all_records(out_dir)
    report = {"engine": engine.info(), "files": [_summary(r) for r in every]}
    col = build([{**r, "result": file_result_from_dict(r["result"])} for r in every
                 if r.get("status") == "ok" and r.get("result")], out_dir)
    col.reciter = options.reciter
    names = options.format_names(col)
    wopts = WriteOptions(options.repeats, options.audio_url, options.cues)
    outputs = [str(p) for p in write_formats(col, out_dir, names, wopts)]
    warnings = []
    if col.conflicts:
        warnings.append({"code": "conflict", "message": f"{len(col.conflicts)} ayahs or surahs came from more than one "
                         "input file; the file aligned last was kept", "items": col.conflicts[:50]})
    if col.uncut and any(get_format(n).scope == "ayah" for n in names):
        warnings.append({"code": "uncut", "message": "per-ayah output needs one mp3 per ayah; surah recordings "
                         "were not cut (add --cut), so their ayahs are only in the surah timeline",
                         "items": col.uncut[:50]})
    for w in warnings:
        progress.emit("warning", code=w["code"], message=w["message"])
    report["warnings"] = warnings
    save_report(out_dir, report)
    if options.verify:
        checks = [r["verify"] for r in every if r.get("status") == "ok" and r.get("verify")]
        outputs.append(str(write_json(out_dir / "verify.json", {"files": checks}, indent=1)))
    outputs.append(str(out_dir / REPORT))
    summary = {"ok": ok, "failed": failed, "skipped": skipped, "outputs": outputs}
    progress.emit("run_done", **summary, **({"interrupted": True} if interrupted else {}))
    if interrupted:
        raise KeyboardInterrupt
    return summary


def _run_parallel(todo, total, options: RunOptions, forward, finish) -> None:
    """Files in separate processes; their events come back through a queue and go out
    through this process's listener, in order of arrival."""
    import multiprocessing as mp
    import queue as queue_mod
    from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait

    ctx = mp.get_context(options.extra.get("mp_context")) if options.extra.get("mp_context") else mp.get_context()
    manager = ctx.Manager()
    q = manager.Queue()
    try:
        with ProcessPoolExecutor(max_workers=options.jobs, mp_context=ctx) as pool:
            pending = {pool.submit(_worker, str(path), options, index, total, q) for index, path in todo}
            while pending:
                done, pending = wait(pending, timeout=0.1, return_when=FIRST_COMPLETED)
                while True:
                    try:
                        forward(q.get_nowait())
                    except queue_mod.Empty:
                        break
                for fut in done:
                    finish(fut.result())
            while True:
                try:
                    forward(q.get_nowait())
                except queue_mod.Empty:
                    break
    finally:
        manager.shutdown()


def clear_engines() -> None:
    """Forget the engines loaded in this process (tests, or after changing models)."""
    _engines.clear()
