"""Output formats. Each is a writer over a Collection; none of them touches alignment.

Built in: ``qul`` (default), ``qul-surah``, ``srt``, ``vtt``, ``json`` (everything we know,
confidence included). A path to a ``.yaml``/``.yml``/``.json`` spec is a custom format
(``custom.py``). Other packages can add writers through the ``quran_align.formats`` entry
point group: the entry point names a Format subclass.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

from ..collection import AyahEntry, Collection


@dataclass
class WriteOptions:
    repeats: str = "separate"        # separate | inline
    audio_url: str | None = None     # template: {file} {path} {surah} {ayah}; None = relative path
    cues: str = "ayah"               # srt/vtt: ayah | word
    source: str = "."                # whose records these are, when exporting to another folder


class Format(ABC):
    name: str = ""
    description: str = ""
    scope: str = "ayah"              # which part of the Collection it needs: ayah | surah | both

    def check(self, opts: WriteOptions) -> None:
        """Raises ValueError when this format cannot be written with these options, whatever
        the timings are. Called before any file is aligned."""

    @abstractmethod
    def write(self, col: Collection, out_dir: Path, opts: WriteOptions) -> list[Path]:
        ...


def audio_url(audio: str, opts: WriteOptions, surah: int, ayah: int | None = None) -> str:
    if not opts.audio_url:
        return audio
    p = Path(audio)
    fields = {"file": p.name, "path": audio, "stem": p.stem}
    if "://" in opts.audio_url:         # a web address: "Surah 55 #1.mp3" needs escaping, "/" does not
        fields = {k: quote(v) for k, v in fields.items()}
    try:
        return opts.audio_url.format(**fields, surah=surah, ayah=ayah or 0)
    except KeyError as e:
        raise ValueError(f"--audio-url: unknown field {{{e.args[0]}}} in {opts.audio_url!r}; "
                         "known: {file} {stem} {path} {surah} {ayah}") from None
    except (ValueError, IndexError, AttributeError) as e:
        raise ValueError(f"--audio-url: cannot read {opts.audio_url!r}: {e}") from None


def sample_audio_url(opts: WriteOptions) -> str:
    """What --audio-url gives for 2:255; raises ValueError when it cannot be used."""
    return audio_url("audio/002255.mp3", opts, 2, 255)


def segments(entry: AyahEntry, opts: WriteOptions, offset: int = 0) -> list[list[int]]:
    words = entry.heard if opts.repeats == "inline" and entry.heard else entry.words
    return [w.segment(offset) for w in words]


def builtin() -> dict[str, type[Format]]:
    from .full import FullJson
    from .qul import Qul, QulSurah
    from .subtitles import Srt, Vtt
    return {f.name: f for f in (Qul, QulSurah, Srt, Vtt, FullJson)}


def available() -> dict[str, type[Format]]:
    out = builtin()
    try:
        from importlib.metadata import entry_points
        for ep in entry_points(group="quran_align.formats"):
            out.setdefault(ep.name, ep.load())
    except Exception:
        pass
    return out


def get_format(name: str) -> Format:
    if name.endswith((".yaml", ".yml", ".json")) or "/" in name or "\\" in name:
        from .custom import CustomFormat
        return CustomFormat.from_file(Path(name))
    formats = available()
    if name not in formats:
        raise ValueError(f"unknown format {name!r}; built in: {', '.join(sorted(formats))}, or a path to a .yaml spec")
    return formats[name]()


def write_json(path: Path, data, indent: int | None = None) -> Path:
    import json
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=indent,
                              separators=None if indent else (",", ":")), encoding="utf-8")
    tmp.replace(path)
    return path
