"""Audio files: names, lengths, cutting and clips. Uses ffmpeg/ffprobe from PATH."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

AUDIO_EXTENSIONS = {".mp3", ".m4a", ".wav", ".ogg", ".opus", ".flac", ".aac"}
AYAH_NAME = re.compile(r"^(\d{3})(\d{3})$")
SURAH_NAME = re.compile(r"^(?:surah[ _-]?)?(\d{1,3})$", re.IGNORECASE)


SEEK_PREROLL_S = 0.5


class AudioError(RuntimeError):
    pass


def require_ffmpeg() -> None:
    for tool in ("ffmpeg", "ffprobe"):
        if shutil.which(tool) is None:
            raise AudioError(f"{tool} was not found on PATH; install ffmpeg (brew install ffmpeg)")


@dataclass
class NameHint:
    """What a file's name says: ``002255`` is 2:255, ``002000`` a Basmala, ``002`` surah 2."""

    layout: str | None = None   # ayah | surah | basmala | None (the name says nothing)
    surah: int | None = None
    ayah: int | None = None


def name_hint(path: Path) -> NameHint:
    stem = Path(path).stem
    m = AYAH_NAME.match(stem)
    if m:
        s, a = int(m.group(1)), int(m.group(2))
        if 1 <= s <= 114:
            return NameHint("basmala" if a == 0 else "ayah", s, a or None)
    m = SURAH_NAME.match(stem)
    if m and 1 <= int(m.group(1)) <= 114:
        return NameHint("surah", int(m.group(1)))
    return NameHint()


def find_audio(inputs: list[Path]) -> list[Path]:
    """Files given, and audio files inside folders given (not recursive), sorted by name."""
    out: list[Path] = []
    for p in inputs:
        p = Path(p)
        if p.is_dir():
            out.extend(sorted(x for x in p.iterdir() if x.suffix.lower() in AUDIO_EXTENSIONS and x.is_file()))
        elif p.exists():
            out.append(p)
        else:
            raise AudioError(f"no such file: {p}")
    seen, unique = set(), []
    for p in out:
        if p.resolve() not in seen:
            seen.add(p.resolve())
            unique.append(p)
    return unique


def probe(path: Path) -> dict:
    """ffprobe's format info: ``duration`` (s, float) and ``bit_rate`` (bit/s, int or None)."""
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration,bit_rate",
                        "-of", "json", str(path)], capture_output=True, text=True)
    if r.returncode != 0:
        raise AudioError(f"{path.name}: ffprobe could not read it: {r.stderr.strip()[:200]}")
    fmt = json.loads(r.stdout or "{}").get("format", {})
    rate = fmt.get("bit_rate")
    return {"duration": float(fmt.get("duration") or 0.0), "bit_rate": int(rate) if rate and rate != "N/A" else None}


def duration_ms(path: Path) -> int:
    return round(probe(path)["duration"] * 1000)


def cut(src: Path, dst: Path, start_ms: int, end_ms: int | None, bitrate: int | None = None,
        measure: bool = True) -> int:
    """Cut [start_ms, end_ms) of ``src`` into ``dst`` (mp3), re-encoded so the cut is
    sample-exact rather than snapped to an mp3 frame. Returns the new file's length in ms
    (0 without ``measure``, which saves an ffprobe). ``dst`` appears only when complete."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    kbps = max(32, min(320, round((bitrate or 128_000) / 1000)))
    span = [] if end_ms is None else ["-t", f"{(end_ms - start_ms) / 1000:.3f}"]
    # Seek in the input to half a second before the cut (fast: nothing before it is
    # decoded), then drop that half second after decoding. An mp3 decoder needs a few frames
    # after a seek before its output is exact, so the cut itself starts on clean samples.
    pre = min(SEEK_PREROLL_S, start_ms / 1000)
    tmp = dst.with_name(dst.name + ".part")
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-ss", f"{start_ms / 1000 - pre:.3f}", "-i", str(src),
           "-ss", f"{pre:.3f}", *span, "-map_metadata", "-1", "-vn", "-c:a", "libmp3lame", "-b:a", f"{kbps}k", "-f", "mp3", str(tmp)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        tmp.unlink(missing_ok=True)
        raise AudioError(f"cutting {dst.name} failed: {r.stderr.strip()[:200]}")
    tmp.replace(dst)
    return duration_ms(dst) if measure else 0


def clip(src: Path, dst: Path, center_ms: int, seconds: float = 3.0) -> None:
    """A short review clip around ``center_ms``."""
    start = max(0, center_ms - int(seconds * 500))
    cut(src, dst, start, start + int(seconds * 1000), 96_000, measure=False)


def cut_workers() -> int:
    """How many ffmpegs to cut with at once: each is one short, mostly single-threaded job."""
    return max(1, min(4, os.cpu_count() or 1))


def ayah_file_name(surah: int, ayah: int, ext: str = ".mp3") -> str:
    return f"{surah:03}{ayah:03}{ext}"
