"""Cutting a surah recording into one file per ayah, as a per-ayah player needs.

Each cut falls in the middle of the silence between one ayah's last sound and the next
ayah's first (its Basmala, for ayah 1 of a surah that follows another in the same file).
The first ayah's file starts at 0, so an Isti'adha and Basmala at the start of the
recording stay in ayah 1's file, typed separately. Surahs left out with ``--surahs`` are
not cut, and none of their audio goes into the files of the ayahs beside them. Cuts are
re-encoded (``audio.cut``), so each file starts exactly where its stored offset says.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .audio import ayah_file_name, cut, cut_workers, probe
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
    # Surahs heard in the file but left out: they bound the cuts beside them.
    spans += [(None, d["start_ms"], d["end_ms"]) for d in fr.detection.get("dropped", [])]
    spans.sort(key=lambda x: x[1])
    out = []
    for i, (key, start, end) in enumerate(spans):
        if key is None:
            continue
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

    def one(point) -> dict:
        key, start, end = point
        s, a = (int(x) for x in key.split(":"))
        dst = audio_dir / ayah_file_name(s, a)
        length = cut(src, dst, start, end, rate)
        try:
            rel = dst.resolve().relative_to(out_dir.resolve()).as_posix()
        except ValueError:
            rel = str(dst)
        return {"audio": rel, "start_ms": start, "duration_ms": length}

    with ThreadPoolExecutor(cut_workers()) as pool:
        try:
            for i, (point, made) in enumerate(zip(points, pool.map(one, points))):
                cuts[point[0]] = made
                if progress:
                    progress.fraction((i + 1) / len(points), stage="cut", ayah=point[0])
        except BaseException:       # a failed cut, or the run was stopped: do not cut the rest
            pool.shutdown(wait=False, cancel_futures=True)
            raise
    return cuts
