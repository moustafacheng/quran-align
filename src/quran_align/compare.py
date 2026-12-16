"""Comparing two QUL-shaped data.json files word by word (ours against QUL's, say).

Timings: only ayahs in both files are compared, and only ayahs the reference passes
``validate`` for (a reference with words out of order, or pointing at the glyph, is not a
ground truth). Ayahs with the reference's suspected one-word-late pattern (``stub_first``)
are left out of the timing numbers too, and counted. Where the reference groups words (one
segment for several, as QUL's Sudais does), a segment starts at the first word of its
group, so only its end is compared with ours. Errors are in ms: candidate minus reference.

Repeats: the reference's ayahs whose word numbers go back (QUL keeps repeats inline) are
the repeat ayahs. Each is *found* when the candidate has a ``repeats`` entry for it, or
word numbers going back inline. Candidate repeats on ayahs the reference reads straight
through are listed as *extra*.
"""

from __future__ import annotations

import json
from pathlib import Path

from .repeats import has_backward_jump
from .validate import _int, validate_data

THRESHOLDS = (40, 80, 120, 250)


def _rows(entry) -> list[tuple[int, int, int]]:
    out = []
    for seg in entry.get("segments") or []:
        try:
            out.append((_int(seg[0]), _int(seg[1]), _int(seg[2])))
        except (ValueError, TypeError, IndexError):
            continue
    return out


def _segments(entry, own_start_only: bool = False) -> dict[int, tuple[int | None, int]]:
    """word -> (start, end), first reading if a word repeats. With ``own_start_only`` the
    start is None where the segment covers more words than its own (grouped)."""
    out: dict[int, tuple[int | None, int]] = {}
    prev = 0
    for w, s, e in _rows(entry):
        grouped = own_start_only and w != prev + 1
        out.setdefault(w, (None if grouped else s, e))
        prev = w
    return out


def _has_repeat(entry) -> bool:
    if entry.get("repeats"):
        return True
    return has_backward_jump([list(r) for r in _rows(entry)])


def _stats(xs: list[int]) -> dict:
    if not xs:
        return {"n": 0}
    a = sorted(abs(x) for x in xs)
    n = len(a)

    def pct(p):
        return a[min(n - 1, int(round(p / 100 * (n - 1))))]
    out = {"n": n, "median": pct(50), "mean": round(sum(a) / n, 1), "p90": pct(90), "p95": pct(95),
           "max": a[-1], "bias": round(sum(xs) / n, 1)}
    for t in THRESHOLDS:
        out[f"within_{t}ms"] = round(sum(1 for x in a if x <= t) / n, 4)
    return out


def compare_data(candidate: dict, reference: dict, offset_ms: int = 0, skip_invalid: bool = True) -> dict:
    report = validate_data(reference)
    bad = report.bad_keys() if skip_invalid else set()
    stub = {i.key for i in report.warnings if i.code == "stub_first"} if skip_invalid else set()
    starts, ends = [], []
    per_ayah = {}
    keys = sorted(set(candidate) & set(reference), key=lambda k: tuple(int(x) for x in k.split(":")))
    skipped = [k for k in keys if k in bad]
    stubbed = [k for k in keys if k in stub and k not in bad]
    for key in keys:
        if key in bad or key in stub:
            continue
        c, r = _segments(candidate[key]), _segments(reference[key], own_start_only=True)
        common = sorted(set(c) & set(r))
        if not common:
            continue
        ds = [c[w][0] + offset_ms - r[w][0] for w in common if r[w][0] is not None]
        de = [c[w][1] + offset_ms - r[w][1] for w in common]
        starts += ds
        ends += de
        per_ayah[key] = max(map(abs, ds + de))
    worst = sorted(per_ayah.items(), key=lambda kv: -kv[1])[:25]

    ref_repeats = [k for k in keys if has_backward_jump([list(x) for x in _rows(reference[k])])]
    found = [k for k in ref_repeats if _has_repeat(candidate[k])]
    extra = [k for k in keys if k not in ref_repeats and _has_repeat(candidate[k])]
    return {
        "ayahs_compared": len(per_ayah),
        "ayahs_only_in_candidate": len(set(candidate) - set(reference)),
        "ayahs_only_in_reference": len(set(reference) - set(candidate)),
        "ayahs_skipped_invalid_reference": len(skipped),
        "ayahs_skipped_stub_first": len(stubbed),
        "offset_ms": offset_ms,
        "start": _stats(starts),
        "end": _stats(ends),
        "worst_ayahs": [{"key": k, "max_error_ms": v} for k, v in worst],
        "repeats": {"reference_ayahs": len(ref_repeats), "found": len(found),
                    "missed": [k for k in ref_repeats if k not in found], "extra": extra},
    }


def compare_files(candidate: Path, reference: Path, **kwargs) -> dict:
    load = lambda p: json.loads(Path(p).read_text(encoding="utf-8"))  # noqa: E731
    return compare_data(load(candidate), load(reference), **kwargs)


def summary(result: dict) -> str:
    lines = [f"ayahs compared: {result['ayahs_compared']} "
             f"(skipped {result['ayahs_skipped_invalid_reference']} the reference fails validate for, "
             f"{result.get('ayahs_skipped_stub_first', 0)} with its one-word-late pattern)"]
    for part in ("start", "end"):
        s = result[part]
        if not s.get("n"):
            lines.append(f"{part}: no words in common")
            continue
        within = ", ".join(f"≤{t} ms {s[f'within_{t}ms']:.1%}" for t in THRESHOLDS)
        lines.append(f"{part:5}: median {s['median']} ms, p95 {s['p95']} ms, mean {s['mean']} ms, "
                     f"bias {s['bias']:+} ms over {s['n']} words; {within}")
    rep = result.get("repeats") or {}
    if rep.get("reference_ayahs") or rep.get("extra"):
        lines.append(f"repeats: found {rep['found']} of {rep['reference_ayahs']} reference repeat ayahs, "
                     f"{len(rep['extra'])} extra")
    return "\n".join(lines)
