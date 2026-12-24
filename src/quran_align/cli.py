"""quran-align command line.

  quran-align align INPUT... --out DIR       align mp3s (files or folders) into DIR
  quran-align export DIR --format FORMAT     write another format from DIR/report.json
  quran-align verify DIR                     self-check the files in DIR/report.json
  quran-align validate data.json             check a QUL data.json (ours or QUL's)
  quran-align compare ours.json theirs.json  word timing differences between two data.json
  quran-align benchmark AUDIO --reference data.json --out DIR
                                             align, then compare with a reference
  quran-align formats | engines | model      list formats, engines; fetch/locate the model
"""

from __future__ import annotations

import argparse
import contextlib
import json
import signal
import sys
from pathlib import Path

from . import __version__


def _formats_arg(value: str | None) -> list[str] | None:
    return [x.strip() for x in value.split(",") if x.strip()] if value else None


def _listener(kind: str):
    from .progress import jsonl_listener, text_listener
    return {"jsonl": jsonl_listener(sys.stdout), "text": text_listener(sys.stderr), "none": None}[kind]


def _add_write_options(p: argparse.ArgumentParser) -> None:
    p.add_argument("--repeats", choices=["separate", "inline"], default="separate",
                   help="separate (default): repeats in their own field, segments only go up; "
                        "inline: segments as heard, as QUL's own files")
    p.add_argument("--audio-url", default=None,
                   help="template for audio_url, e.g. 'https://cdn.example.com/aqel/{file}' "
                        "({file} {stem} {path} {surah} {ayah}, escaped for a web address); default: the file's path relative to --out")
    p.add_argument("--cues", choices=["ayah", "word"], default="ayah", help="srt/vtt: one cue per ayah or per word")


@contextlib.contextmanager
def _stoppable():
    """SIGTERM stops a run the way Ctrl-C does: what is done is written, then it ends. Once a
    stop has begun, a SIGTERM that follows (a GUI losing patience) does not interrupt that
    writing; a second Ctrl-C does."""
    stopping = False

    def stop(signum, frame):
        nonlocal stopping
        if stopping and signum == signal.SIGTERM:
            return
        stopping = True
        raise KeyboardInterrupt

    before = {}
    try:
        for s in (signal.SIGINT, signal.SIGTERM):
            before[s] = signal.signal(s, stop)
    except ValueError:      # not the main thread (used as a library): leave signals alone
        pass
    try:
        yield
    finally:
        for s, handler in before.items():
            signal.signal(s, handler)


def _inputs(a) -> list[Path]:
    """The files on the command line and those listed in --files-from."""
    out = list(a.inputs)
    if a.files_from:
        text = sys.stdin.read() if str(a.files_from) == "-" else a.files_from.read_text(encoding="utf-8")
        out += [Path(line) for line in text.replace("\0", "\n").replace("\r", "").split("\n") if line.strip()]
    if not out:
        raise ValueError("nothing to align: give audio files or folders, or --files-from")
    return out


def cmd_align(a) -> int:
    from .quran import parse_surahs
    from .runner import RunOptions, run

    options = RunOptions(
        out_dir=a.out, formats=_formats_arg(a.format), output=a.output, engine=a.engine, layout=a.layout,
        surah=a.surah, first_ayah=a.from_ayah, surahs=parse_surahs(a.surahs), repeats=a.repeats,
        audio_url=a.audio_url, cues=a.cues, cut=a.cut or a.cut_to is not None, cut_to=a.cut_to, resume=a.resume,
        verify=a.verify, second_engine=a.second_engine, clips=a.clips, models_dir=a.models_dir,
        threads=a.threads, jobs=max(1, a.jobs))
    with _stoppable():
        summary = run(_inputs(a), options, _listener(a.progress))
    if a.progress != "jsonl":
        for p in summary["outputs"]:
            print(p)
    bad = summary["failed"] or summary.get("problems") or summary.get("not_written")
    return 1 if bad or summary.get("verdicts", {}).get("failed") else 0


def cmd_export(a) -> int:
    from .formats import WriteOptions
    from .runner import export
    paths = export(a.dir, a.out, _formats_arg(a.format) or ["qul"], WriteOptions(a.repeats, a.audio_url, a.cues))
    for p in paths:
        print(p)
    return 0


def cmd_verify(a) -> int:
    from .backends import get_backend
    from .formats import write_json
    from .progress import Progress
    from .result import file_result_from_dict
    from .runner import RunOptions, _summary, all_records, load_report, save_record, save_report
    from .verify import verify_file

    every = all_records(a.dir)
    recs = [r for r in every if r.get("status") == "ok" and r.get("result")]
    if not recs:
        print(f"{a.dir} has no aligned files", file=sys.stderr)
        return 2
    second = get_backend(a.second_engine, models_dir=a.models_dir) if a.second_engine != "none" else None
    if second is not None:
        second.prepare()
    progress = Progress(_listener(a.progress))
    progress.emit("run_start", total=len(recs), phases=["verify"], out=str(a.dir))
    settings = RunOptions(out_dir=a.dir, second_engine=a.second_engine, clips=a.clips).verify_settings()
    checks, bad = [], 0
    for i, rec in enumerate(recs):
        fr = file_result_from_dict(rec["result"])
        scope = progress.scoped(file=fr.path, index=i, total=len(recs))
        scope.emit("file_start")
        cut_points = [c["start_ms"] for c in (rec.get("cuts") or {}).values() if c["start_ms"] > 0]
        try:
            if not Path(fr.path).exists():
                raise FileNotFoundError(f"{fr.path} is not there any more")
            check = verify_file(fr, second, cut_points, Path(a.dir) / "review" if a.clips else None,
                                scope.part(0.0, 1.0, phase="verify"))
        except Exception as e:      # moved, renamed, unreadable: the others are still checked
            bad += 1
            scope.emit("error", message=f"{type(e).__name__}: {e}")
            scope.emit("file_done", status="failed", ayahs=0, outputs=[])
            continue
        rec["verify"] = check.to_dict()
        rec["settings"] = {**(rec.get("settings") or {}), **settings}
        save_record(a.dir, rec)
        checks.append(check.to_dict())
        bad += check.verdict == "failed"
        scope.emit("file_done", status="ok", verdict=check.verdict, flags=len(check.flags), failures=len(check.failures),
                   outputs=[])
    report = load_report(a.dir)
    report["files"] = [_summary(r) for r in all_records(a.dir)]
    save_report(a.dir, report)
    path = write_json(Path(a.dir) / "verify.json", {"files": checks}, indent=1)
    progress.emit("run_done", ok=len(recs) - bad, failed=bad, skipped=0, outputs=[str(path)])
    if a.progress != "jsonl":
        for c in checks:
            print(f"{c['verdict']:9} {len(c['flags']):4} flags  {c['path']}")
        print(path)
    return 1 if bad else 0


def cmd_validate(a) -> int:
    from .quran import load_word_list
    from .validate import validate_file
    words = load_word_list(a.word_list) if a.word_list else None
    report = validate_file(a.file, strict=a.strict, allow_inline=a.allow_inline, word_list=words)
    if a.json:
        print(json.dumps(report.to_dict(), ensure_ascii=False, indent=1))
    else:
        counts = report.counts()
        print(f"{a.file}: {report.entries} ayahs, {'OK' if not report.errors else 'ERRORS'}")
        for level in ("error", "warning"):
            for code, n in counts[level].items():
                print(f"  {level:7} {code:13} {n} ayahs")
        for i in report.errors[: a.show]:
            print(f"  {i.key:8} {i.code}: {i.message}")
    return 1 if report.errors else 0


def cmd_compare(a) -> int:
    from .compare import compare_files, summary
    result = compare_files(a.candidate, a.reference, offset_ms=a.offset_ms)
    print(json.dumps(result, indent=1) if a.json else summary(result))
    return 0


def cmd_benchmark(a) -> int:
    from .compare import compare_files, summary
    from .quran import parse_surahs
    from .runner import RunOptions, run
    with _stoppable():
        run(a.inputs, RunOptions(out_dir=a.out, formats=["qul"], output="ayah", engine=a.engine,
                                 surahs=parse_surahs(a.surahs), repeats="separate", jobs=max(1, a.jobs)),
            _listener(a.progress))
    result = compare_files(Path(a.out) / "data.json", a.reference)
    (Path(a.out) / "benchmark.json").write_text(json.dumps(result, indent=1), encoding="utf-8")
    print(summary(result))
    return 0


def cmd_formats(a) -> int:
    from .formats import available
    for name, cls in sorted(available().items()):
        print(f"{name:10} {cls.description}")
    print(f"{'FILE.yaml':10} a custom format spec (see examples/compact.yaml)")
    return 0


def cmd_engines(a) -> int:
    from .backends import available
    for name, cls in sorted(available().items()):
        print(f"{name:14} {cls.description}")
    return 0


def cmd_model(a) -> int:
    from .backends.qwa import QwaBackend, model_file
    path = model_file(a.models_dir)
    if a.download:
        QwaBackend(models_dir=a.models_dir).model  # noqa: B018 (downloads and checks it)
    print(f"{path} ({'present' if path.exists() else 'not downloaded'})")
    return 0 if path.exists() or not a.download else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="quran-align", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--version", action="version", version=f"quran-align {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("align", help="align audio files into an output folder")
    p.add_argument("inputs", nargs="*", type=Path, help="mp3 files and/or folders of them")
    p.add_argument("--files-from", type=Path, metavar="FILE",
                   help="read more inputs from FILE, one path per line (- for stdin): for more files than a "
                        "command line can hold")
    p.add_argument("--out", type=Path, required=True, help="output folder (created if missing)")
    p.add_argument("--format", default=None,
                   help="comma-separated: qul, qul-surah, srt, vtt, json, or a spec.yaml (default: from --output)")
    p.add_argument("--output", choices=["auto", "ayah", "surah", "both"], default="auto",
                   help="which formats to write when --format is not given. auto (default): data.json for "
                        "per-ayah files, surah-data.json for surah recordings; ayah: data.json; surah: "
                        "surah-data.json; both")
    p.add_argument("--engine", default="qwa", help="alignment engine (see `quran-align engines`)")
    p.add_argument("--layout", choices=["auto", "ayah", "surah", "basmala"], default="auto",
                   help="what each file is; auto reads the name (002255 ayah, 002000 basmala, 002 surah) "
                        "or finds the surah from the audio")
    p.add_argument("--surah", type=int, help="the surah, when file names do not say (or with --layout, whatever they say)")
    p.add_argument("--from-ayah", type=int, help="where a surah recording begins (default 1), or the ayah of a single "
                                                 "ayah file whose name does not say")
    p.add_argument("--surahs", help="keep only these surahs, e.g. 1,2,78-114")
    _add_write_options(p)
    p.add_argument("--cut", action="store_true",
                   help="cut surah recordings into per-ayah mp3s (OUT/audio/SSSAAA.mp3), so they get "
                        "per-ayah entries in data.json; off by default: only JSON is written")
    p.add_argument("--cut-to", type=Path, help="with --cut: where the per-ayah mp3s go (default OUT/audio); implies --cut")
    p.add_argument("--resume", action="store_true", help="skip what an earlier run into OUT already did: files aligned with the same settings, and "
                        "of those only the cut or check that is still missing")
    p.add_argument("--verify", action="store_true", help="self-check each file after aligning it")
    p.add_argument("--second-engine", default="qwa-perturbed", help="engine for verify's second opinion, or none")
    p.add_argument("--clips", action="store_true", help="with --verify: cut a 3 s clip per spot into OUT/review")
    p.add_argument("--progress", choices=["text", "jsonl", "none"], default="text",
                   help="text (stderr, default), jsonl (one JSON event per line on stdout, for GUIs), none")
    p.add_argument("--models-dir", type=Path, help="where model files are kept")
    p.add_argument("--threads", type=int, help="CPU threads for the model, per file (default: from cores and --jobs)")
    p.add_argument("--jobs", type=int, default=1, help="files aligned at once, in separate processes (default 1)")
    p.set_defaults(func=cmd_align)

    p = sub.add_parser("export", help="write formats from an output folder's report.json, without aligning again")
    p.add_argument("dir", type=Path)
    p.add_argument("--format", required=True)
    p.add_argument("--out", type=Path, help="where to write (default: the same folder)")
    _add_write_options(p)
    p.set_defaults(func=cmd_export)

    p = sub.add_parser("verify", help="self-check the aligned files of an output folder")
    p.add_argument("dir", type=Path)
    p.add_argument("--second-engine", default="qwa-perturbed")
    p.add_argument("--clips", action="store_true")
    p.add_argument("--progress", choices=["text", "jsonl", "none"], default="text")
    p.add_argument("--models-dir", type=Path)
    p.set_defaults(func=cmd_verify)

    p = sub.add_parser("validate", help="check a QUL data.json against the word list")
    p.add_argument("file", type=Path)
    p.add_argument("--strict", action="store_true", help="every word needs its own segment, no overlaps")
    p.add_argument("--allow-inline", action="store_true", help="backward word jumps are warnings, not errors")
    p.add_argument("--word-list", type=Path, help="a QUL qpc-hafs-word-by-word.json to check against")
    p.add_argument("--json", action="store_true")
    p.add_argument("--show", type=int, default=20, help="errors to list (default 20)")
    p.set_defaults(func=cmd_validate)

    p = sub.add_parser("compare", help="per-word timing differences between two data.json files")
    p.add_argument("candidate", type=Path)
    p.add_argument("reference", type=Path)
    p.add_argument("--offset-ms", type=int, default=0, help="added to the candidate's times first")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_compare)

    p = sub.add_parser("benchmark", help="align per-ayah audio and compare with a reference data.json")
    p.add_argument("inputs", nargs="+", type=Path)
    p.add_argument("--reference", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--engine", default="qwa")
    p.add_argument("--surahs")
    p.add_argument("--jobs", type=int, default=1)
    p.add_argument("--progress", choices=["text", "jsonl", "none"], default="text")
    p.set_defaults(func=cmd_benchmark)

    sub.add_parser("formats", help="list output formats").set_defaults(func=cmd_formats)
    sub.add_parser("engines", help="list alignment engines").set_defaults(func=cmd_engines)
    p = sub.add_parser("model", help="show where the model is, or download it")
    p.add_argument("--download", action="store_true")
    p.add_argument("--models-dir", type=Path)
    p.set_defaults(func=cmd_model)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except (ValueError, RuntimeError, FileNotFoundError) as e:
        print(f"quran-align: {e}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("quran-align: stopped; what was done is saved (--resume goes on from there)", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
