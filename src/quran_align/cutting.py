"""Cutting a surah recording into one file per ayah, as the app's per-ayah player needs.

Each cut falls in the middle of the silence between one ayah's last sound and the next
ayah's first (its Basmala, for ayah 1 of a surah that follows another in the same file).
The first ayah's file starts at 0, so an Isti'adha and Basmala at the start of the
recording stay in ayah 1's file, typed separately. Cuts are re-encoded (``audio.cut``),
so each file starts exactly where its stored offset says.
"""

from __future__ import annotations

from pathlib import Path

from .audio import ayah_file_name, cut, probe
from .result import FileResult


def cut_points(fr: FileResult) -> list[tuple[str, int, int | None]]:
    """[(key "S:A", start_ms, end_ms or None for the end of the file)], in file order."""
    items = sorted(fr.ayahs, key=lambda a: a.start_ms)
    spans = []
    for a in items:
        start = a.start_ms
        if a.ayah == 1 and a.surah in fr.basmala:
            start = min(start, fr.basmala[a.surah].start_ms)
        spans.append((a.key, start, a.end_ms))
    out = []
    for i, (key, start, end) in enumerate(spans):
        begin = 0 if i == 0 else (spans[i - 1][2] + start) // 2
        finish = None if i == len(spans) - 1 else (end + spans[i + 1][1]) // 2
        out.append((key, max(0, begin), finish))
    return out


def cut_file(fr: FileResult, audio_dir: Path, out_dir: Path, progress=None) -> dict[str, dict]:
    """Cut ``fr``'s audio into ``audio_dir``/SSSAAA.mp3. Returns {key: {audio, start_ms, duration_ms}}
    with ``audio`` relative to ``out_dir`` where possible."""
    src = Path(fr.path)
    rate = probe(src)["bit_rate"]
    points = cut_points(fr)
    cuts = {}
    for i, (key, start, end) in enumerate(points):
        s, a = (int(x) for x in key.split(":"))
        dst = audio_dir / ayah_file_name(s, a)
        length = cut(src, dst, start, end, rate)
        try:
            rel = str(dst.resolve().relative_to(out_dir.resolve()))
        except ValueError:
            rel = str(dst)
        cuts[key] = {"audio": rel, "start_ms": start, "duration_ms": length}
        if progress:
            progress.fraction((i + 1) / len(points), stage="cut", ayah=key)
    return cuts
