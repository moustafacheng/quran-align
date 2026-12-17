"""Checking a QUL-shaped data.json (ours or QUL's own) against the word list and the rules
a QUL-based player relies on.

Errors (the player shows a wrong highlight, or the file is malformed):

``bad_key``         key is not "S:A" of a real ayah, or disagrees with surah/ayah_number
``bad_segment``     a segment is not [word, start, end] of whole numbers
``glyph``           a segment points at the ayah-number glyph (word count + 1)
``out_of_range``    word number below 1 or past the glyph
``backward``        word numbers go back inside segments (a repeat inline)
``reversed``        start after end
``past_end``        a time past the file's duration (more than 50 ms; 1 s when the
                    duration is whole seconds, as quranicaudio's are, rounded down)

Warnings (allowed, worth a look):

``empty``           no segments
``grouped``         not every word has its own segment (QUL's Sudais groups words; the
                    player highlights a range up to each segment's word)
``overlap``         a word starts before the previous one ends
``stub_first``      first segment is [1, 0, <=100 ms] and the next starts inside it: the
                    pattern of the suspected one-word-late Tarteel timings (e.g. 2:21)
``zero_length``     start equals end
``no_duration``     duration is null (Tarteel-sourced files)

With ``strict`` (our own output), ``grouped`` and ``overlap`` are errors.
"""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from .quran import Words, is_ayah, word_count

ERRORS = {"bad_key", "bad_segment", "glyph", "out_of_range", "backward", "reversed", "past_end"}
STRICT_ERRORS = {"grouped", "overlap"}
END_SLACK_MS = 50
STUB_MS = 100


@dataclass
class Issue:
    key: str
    code: str
    message: str
    level: str = "error"


@dataclass
class Report:
    entries: int = 0
    issues: list[Issue] = field(default_factory=list)

    @property
    def errors(self) -> list[Issue]:
        return [i for i in self.issues if i.level == "error"]

    @property
    def warnings(self) -> list[Issue]:
        return [i for i in self.issues if i.level == "warning"]

    def bad_keys(self) -> set[str]:
        return {i.key for i in self.errors}

    def counts(self) -> dict[str, dict[str, int]]:
        out: dict[str, Counter] = {"error": Counter(), "warning": Counter()}
        seen = set()
        for i in self.issues:
            if (i.key, i.code) not in seen:       # count ayahs, not segments
                seen.add((i.key, i.code))
                out[i.level][i.code] += 1
        return {k: dict(sorted(v.items())) for k, v in out.items()}

    def to_dict(self) -> dict:
        return {"entries": self.entries, "ok": not self.errors, "ayahs_with": self.counts(),
                "issues": [i.__dict__ for i in self.issues]}


def _int(x) -> int:
    if isinstance(x, bool):
        raise ValueError
    if isinstance(x, (int,)):
        return x
    if isinstance(x, float) and x.is_integer():
        return int(x)
    if isinstance(x, str) and x.strip().lstrip("-").isdigit():
        return int(x)
    raise ValueError(x)


def check_segments(key: str, surah: int, ayah: int, segments, duration_ms: int | None, report: Report,
                   strict: bool = False, allow_inline: bool = False, word_list: Words | None = None,
                   where: str = "segments", slack_ms: int = END_SLACK_MS) -> None:
    def add(code, message, level=None):
        if level is None:
            level = "error" if code in ERRORS or (strict and code in STRICT_ERRORS) else "warning"
        if code == "backward" and allow_inline:
            level = "warning"
        report.issues.append(Issue(key, code, f"{where}: {message}" if where != "segments" else message, level))

    count = word_count(surah, ayah, word_list)
    if not segments:
        add("empty", "no segments")
        return
    rows = []
    for seg in segments:
        try:
            if len(seg) < 3:
                raise ValueError
            rows.append((_int(seg[0]), _int(seg[1]), _int(seg[2])))
        except (ValueError, TypeError):
            add("bad_segment", f"not [word, start, end]: {seg!r}")
            return
    for w, s, e in rows:
        if w == count + 1:
            add("glyph", f"word {w} is the ayah-number glyph ({count} words)")
        elif not 1 <= w <= count:
            add("out_of_range", f"word {w} not in 1..{count}")
        if s > e:
            add("reversed", f"word {w}: start {s} > end {e}")
        elif s == e:
            add("zero_length", f"word {w}: start equals end ({s})")
        if s < 0:
            add("bad_segment", f"word {w}: negative time {s}")
        if duration_ms is not None and e > duration_ms + slack_ms:
            add("past_end", f"word {w} ends at {e} ms, file is {duration_ms} ms")
    idx = [w for w, _, _ in rows]
    if any(b < a for a, b in zip(idx, idx[1:])):
        add("backward", "word numbers go back: " + ",".join(map(str, idx)))
    elif where == "segments":
        missing = sorted(set(range(1, count + 1)) - set(idx))
        if missing:
            add("grouped", f"{len(missing)} of {count} words have no segment of their own")
    for (w0, s0, e0), (w1, s1, e1) in zip(rows, rows[1:]):
        if s1 < e0 and w1 > w0:
            add("overlap", f"word {w1} starts at {s1}, before word {w0} ends at {e0}")
    if where == "segments" and len(rows) > 1:
        (w0, s0, e0), (_, s1, _) = rows[0], rows[1]
        if w0 == 1 and s0 == 0 and e0 - s0 <= STUB_MS and s1 < e0:
            add("stub_first", f"first segment [1, 0, {e0}] is a stub and the next starts inside it (one word late?)")


def validate_data(data: dict, strict: bool = False, allow_inline: bool = False,
                  word_list: Words | None = None) -> Report:
    report = Report(entries=len(data))
    for key, entry in data.items():
        try:
            s, a = (int(x) for x in key.split(":"))
            if not is_ayah(s, a):
                raise ValueError
            if int(entry.get("surah_number", s)) != s or int(entry.get("ayah_number", a)) != a:
                raise ValueError
        except (ValueError, AttributeError, TypeError):
            report.issues.append(Issue(key, "bad_key", "not the key of a real ayah, or surah/ayah_number disagree"))
            continue
        dur = entry.get("duration")
        dur_ms = None
        slack = END_SLACK_MS
        if dur is None:
            report.issues.append(Issue(key, "no_duration", "duration is null", "warning"))
        else:
            try:
                dur_ms = round(float(dur) * 1000)
                if float(dur).is_integer():
                    slack = 1000
            except (TypeError, ValueError):
                report.issues.append(Issue(key, "bad_segment", f"duration is not a number: {dur!r}"))
        check_segments(key, s, a, entry.get("segments"), dur_ms, report, strict, allow_inline, word_list,
                       slack_ms=slack)
        if a == 1 and isinstance(entry.get("basmala"), dict):
            check_segments(key, 1, 1, entry["basmala"].get("segments"), None if "audio_url" in entry["basmala"] else dur_ms,
                           report, strict, False, word_list, where="basmala", slack_ms=slack)
        for r in entry.get("repeats") or []:
            check_segments(key, s, a, r.get("segments"), dur_ms, report, strict, False, word_list, where="repeats",
                           slack_ms=slack)
    return report


def validate_file(path: Path, **kwargs) -> Report:
    return validate_data(json.loads(Path(path).read_text(encoding="utf-8")), **kwargs)
