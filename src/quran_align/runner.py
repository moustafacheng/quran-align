"""A batch: many audio files in, one output folder out.

The output folder holds:

``report.json``     everything the run found, per input file: layout, surah, word times
                    with confidence, Basmala/Isti'adha, repeats, cuts, verify results. It
                    is the source every format is written from, so ``quran-align export``
                    can write another format later without aligning again, and
                    ``--resume`` skips files already in it.
``data.json`` ...   the chosen formats (``qul`` by default)
``audio/``          per-ayah mp3s cut from surah recordings (when per-ayah output is asked for)
``verify.json``     with ``--verify``: each file's verdict and the spots to review
``review/``         with ``--clips``: a 3-second clip per spot
"""

from __future__ import annotations

import json
import os
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path

from . import __version__
from .audio import find_audio, require_ffmpeg
from .backends import Backend, get_backend
from .collection import Collection, build
from .cutting import cut_file
from .formats import WriteOptions, get_format, write_json
from .pipeline import FileOptions, align_file
from .progress import Progress
from .result import file_result_from_dict

REPORT = "report.json"
DEFAULT_FORMATS = {"ayah": ["qul"], "surah": ["qul-surah"], "both": ["qul", "qul-surah"]}


@dataclass
class RunOptions:
    out_dir: Path
    formats: list[str] | None = None          # None: from `output`
    output: str = "ayah"                      # ayah | surah | both
    engine: str = "qwa"
    layout: str = "auto"
    surah: int | None = None
    first_ayah: int | None = None
    surahs: list[int] | None = None
    repeats: str = "separate"
    audio_url: str | None = None
    cues: str = "ayah"
    cut_to: Path | None = None                # default: out_dir / "audio"
    resume: bool = False
    verify: bool = False
    second_engine: str = "qwa-perturbed"
    clips: bool = False
    models_dir: Path | None = None
    threads: int | None = None
    reciter: str = ""
    extra: dict = field(default_factory=dict)

    def format_names(self) -> list[str]:
        return self.formats or DEFAULT_FORMATS[self.output]


# -- report.json --------------------------------------------------------------------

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


def records(report: dict) -> list[dict]:
    """The report's file records with their results as objects, for the writers."""
    out = []
    for f in report.get("files", []):
        if f.get("status") == "ok" and f.get("result"):
            out.append({**f, "result": file_result_from_dict(f["result"])})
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
    """Write formats from an existing report.json, without aligning again."""
    report_dir = Path(report_dir)
    out_dir = Path(out_dir or report_dir)
    col = build(records(load_report(report_dir)), out_dir)
    return write_formats(col, out_dir, names, opts)


# -- the run ------------------------------------------------------------------------

def run(inputs: list[Path], options: RunOptions, listener=None, backend: Backend | None = None) -> dict:
    """Align every input file, cut, verify and write. Returns the run summary (also the
    ``run_done`` event)."""
    require_ffmpeg()
    out_dir = Path(options.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    names = options.format_names()
    for n in names:            # fail early on a bad format, before any slow work
        get_format(n)
    progress = Progress(listener)
    files = find_audio([Path(p) for p in inputs])
    phases = ["align", "verify"] if options.verify else ["align"]
    progress.emit("run_start", total=len(files), phases=phases, out=str(out_dir))

    report = load_report(out_dir)
    by_input = {f.get("input"): f for f in report.get("files", [])}
    engine = backend or get_backend(options.engine, models_dir=options.models_dir, threads=options.threads)
    second = None
    report["engine"] = engine.info()
    cut_dir = Path(options.cut_to) if options.cut_to else out_dir / "audio"
    want_cuts = options.output in ("ayah", "both")
    file_opts = FileOptions(options.layout, options.surah, options.first_ayah, options.surahs)

    ok = failed = skipped = 0
    for index, path in enumerate(files):
        fp = _fingerprint(path)
        scope = progress.scoped(file=str(path), index=index, total=len(files))
        old = by_input.get(fp["input"])
        if options.resume and old and old.get("status") == "ok" and old.get("size") == fp["size"] \
                and old.get("mtime") == fp["mtime"]:
            skipped += 1
            scope.emit("file_done", status="ok", skipped=True, ayahs=len(old["result"].get("ayahs", [])), outputs=[])
            continue
        scope.emit("file_start")
        record = {**fp, "audio": _audio_ref(path, out_dir), "status": "failed"}
        try:
            align_p = scope.part(0.0, 1.0, phase="align")
            fr = align_file(path, engine, file_opts, align_p.part(0.0, 0.9 if want_cuts else 1.0))
            record["result"] = fr.to_dict()
            if want_cuts and fr.layout == "surah" and fr.ayahs:
                record["cuts"] = cut_file(fr, cut_dir, out_dir, align_p.part(0.9, 1.0))
            align_p.fraction(1.0, stage="write")
            done = {"status": "ok", "ayahs": len(fr.ayahs)}
            if options.verify:
                from .verify import verify_file
                if second is None and options.second_engine:
                    second = get_backend(options.second_engine, models_dir=options.models_dir, threads=options.threads)
                cut_points = [c["start_ms"] for c in (record.get("cuts") or {}).values() if c["start_ms"] > 0]
                check = verify_file(fr, second, cut_points, out_dir / "review" if options.clips else None,
                                    scope.part(0.0, 1.0, phase="verify"))
                record["verify"] = check.to_dict()
                done.update(verdict=check.verdict, flags=len(check.flags), failures=len(check.failures))
            record["status"] = "ok"
            ok += 1
            scope.emit("file_done", outputs=[], **done)
        except Exception as e:  # one bad file must not stop a batch
            failed += 1
            record["error"] = f"{type(e).__name__}: {e}"
            if os.environ.get("QURAN_ALIGN_DEBUG"):
                record["traceback"] = traceback.format_exc()
            scope.emit("error", message=record["error"])
            scope.emit("file_done", status="failed", ayahs=0, outputs=[])
        by_input[fp["input"]] = record
        report["files"] = list(by_input.values())
        save_report(out_dir, report)      # after every file, so a stopped run can --resume

    col = build(records(report), out_dir)
    col.reciter = options.reciter
    wopts = WriteOptions(options.repeats, options.audio_url, options.cues)
    outputs = [str(p) for p in write_formats(col, out_dir, names, wopts)]
    if options.verify:
        checks = [f["verify"] for f in report["files"] if f.get("verify")]
        outputs.append(str(write_json(out_dir / "verify.json", {"files": checks}, indent=1)))
    outputs.append(str(out_dir / REPORT))
    summary = {"ok": ok, "failed": failed, "skipped": skipped, "outputs": outputs}
    progress.emit("run_done", **summary)
    return summary
