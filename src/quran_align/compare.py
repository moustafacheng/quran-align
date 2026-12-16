"""Comparing two QUL-shaped data.json files word by word (ours against QUL's, say).

Only ayahs in both files are compared, and only ayahs the reference passes ``validate``
for (a reference with words out of order, or pointing at the glyph, is not a ground
truth). Where the reference groups words (one segment for several), only the words it
gives a segment of their own are compared. Errors are in ms: candidate minus reference.
"""

from __future__ import annotations

import json
from pathlib import Path

from .validate import _int, validate_data

THRESHOLDS = (40, 80, 120, 250)


def _segments(entry) -> dict[int, tuple[int, int]]:
    out = {}
    for seg in entry.get("segments") or []:
        try:
            w, s, e = _int(seg[0]), _int(seg[1]), _int(seg[2])
        except (ValueError, TypeError, IndexError):
            continue
        out.setdefault(w, (s, e))     # first reading, if a word repeats
    return out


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
    bad = validate_data(reference).bad_keys() if skip_invalid else set()
    starts, ends, worst = [], [], []
    per_ayah = {}
    keys = sorted(set(candidate) & set(reference), key=lambda k: tuple(int(x) for x in k.split(":")))
    skipped = [k for k in keys if k in bad]
    for key in keys:
        if key in bad:
            continue
        c, r = _segments(candidate[key]), _segments(reference[key])
        common = sorted(set(c) & set(r))
        if not common:
            continue
        ds = [c[w][0] + offset_ms - r[w][0] for w in common]
        de = [c[w][1] + offset_ms - r[w][1] for w in common]
        starts += ds
        ends += de
        per_ayah[key] = max(max(map(abs, ds)), max(map(abs, de)))
    worst = sorted(per_ayah.items(), key=lambda kv: -kv[1])[:25]
    return {
        "ayahs_compared": len(per_ayah),
        "ayahs_only_in_candidate": len(set(candidate) - set(reference)),
        "ayahs_only_in_reference": len(set(reference) - set(candidate)),
        "ayahs_skipped_invalid_reference": len(skipped),
        "offset_ms": offset_ms,
        "start": _stats(starts),
        "end": _stats(ends),
        "worst_ayahs": [{"key": k, "max_error_ms": v} for k, v in worst],
    }


def compare_files(candidate: Path, reference: Path, **kwargs) -> dict:
    load = lambda p: json.loads(Path(p).read_text(encoding="utf-8"))  # noqa: E731
    return compare_data(load(candidate), load(reference), **kwargs)


def summary(result: dict) -> str:
    lines = [f"ayahs compared: {result['ayahs_compared']} "
             f"(skipped {result['ayahs_skipped_invalid_reference']} the reference fails validate for)"]
    for part in ("start", "end"):
        s = result[part]
        if not s.get("n"):
            lines.append(f"{part}: no words in common")
            continue
        within = ", ".join(f"≤{t} ms {s[f'within_{t}ms']:.1%}" for t in THRESHOLDS)
        lines.append(f"{part:5}: median {s['median']} ms, p95 {s['p95']} ms, mean {s['mean']} ms, "
                     f"bias {s['bias']:+} ms over {s['n']} words; {within}")
    return "\n".join(lines)
