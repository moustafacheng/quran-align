"""Custom formats from a small YAML (or JSON) spec, so most shapes need no code.

Example, ``examples/compact.yaml``::

    name: compact
    scope: ayah                  # ayah: one item per ayah file; surah: one per surah timeline
    file: "compact.json"         # or "{surah:03}.json" for one file per surah
    container: object            # object (keyed by `key`), list, or single (one item per file)
    key: "{surah}:{ayah}"
    item:
      s: $surah
      a: $ayah
      url: $audio_url
      ms: $duration_ms
      w: $segments
    word: [$word, $start_ms, $end_ms]
    indent: null                 # or 2 for readable output

In a template, a string that is exactly ``$name`` is replaced by that field's value
(any JSON type); other strings may hold ``{name}`` or ``{name:03}`` and are formatted.
``$$`` at the start keeps a literal ``$``. Fields whose value is null are left out of
objects unless ``keep_null: true``.

Fields of an ayah item: surah, ayah, key, audio_url, duration (s), duration_ms, start_ms,
end_ms, segments (rendered with ``word``), repeats (rendered with ``repeat``), basmala,
istiadha (rendered with ``opening``), text, word_count.

Fields of a surah item: surah, audio_url, duration, duration_ms, basmala, istiadha, ayahs
(each rendered with ``ayah``, which takes the ayah fields above; times are from the start
of the surah file).

Fields of a word: word, start_ms, end_ms, start (s), end (s), confidence, location, text.
Defaults: ``word: [$word, $start_ms, $end_ms]``; ``repeat: {from: $from, to: $to,
start_ms: $start_ms, end_ms: $end_ms, segments: $segments}``; ``opening: {start_ms:
$start_ms, end_ms: $end_ms, segments: $segments}``.
"""

from __future__ import annotations

import json
import re
import string
from pathlib import Path
from typing import Any

from ..collection import AyahEntry, Collection, SurahEntry
from ..quran import words as quran_words
from ..result import AyahResult, Opening, Repeat, Word
from . import Format, WriteOptions, audio_url, write_json

DEFAULT_WORD = ["$word", "$start_ms", "$end_ms"]
DEFAULT_REPEAT = {"from": "$from", "to": "$to", "start_ms": "$start_ms", "end_ms": "$end_ms", "segments": "$segments"}
DEFAULT_OPENING = {"start_ms": "$start_ms", "end_ms": "$end_ms", "segments": "$segments"}
FIELD = re.compile(r"^\$([A-Za-z_][A-Za-z0-9_]*)$")


class SpecError(ValueError):
    pass


class _PlainFormatter(string.Formatter):
    """str.format for spec strings, limited to plain field names: ``{surah:03}`` works,
    ``{surah.__class__}`` and ``{x[0]}`` do not, so a shared spec can only read the fields."""

    def get_field(self, field_name, args, kwargs):
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", field_name):
            raise SpecError(f"only plain field names may be used in {{...}}, not {field_name!r}")
        return super().get_field(field_name, args, kwargs)


_formatter = _PlainFormatter()


def render(template: Any, fields: dict, keep_null: bool = False) -> Any:
    if isinstance(template, str):
        if template.startswith("$$"):
            return template[1:]
        m = FIELD.match(template)
        if m:
            name = m.group(1)
            if name not in fields:
                raise SpecError(f"unknown field ${name}; known here: {', '.join(sorted(fields))}")
            value = fields[name]
            return value() if callable(value) else value
        if "{" in template:
            try:
                return _formatter.vformat(template, (), {k: v for k, v in fields.items() if not callable(v)})
            except (KeyError, ValueError, IndexError) as e:
                raise SpecError(f"cannot format {template!r}: {e}") from e
        return template
    if isinstance(template, list):
        return [render(t, fields, keep_null) for t in template]
    if isinstance(template, dict):
        out = {}
        for k, t in template.items():
            v = render(t, fields, keep_null)
            if v is None and not keep_null:
                continue
            out[str(render(k, fields, keep_null)) if isinstance(k, str) and "{" in k else k] = v
        return out
    return template


class CustomFormat(Format):
    def __init__(self, spec: dict, source: str = ""):
        self.spec = spec
        self.name = str(spec.get("name") or Path(source).stem or "custom")
        self.description = str(spec.get("description", f"custom format from {source}"))
        self.scope = spec.get("scope", "ayah")
        if self.scope not in ("ayah", "surah"):
            raise SpecError("scope must be ayah or surah")
        if "item" not in spec:
            raise SpecError("a format spec needs an `item` template")
        self.container = spec.get("container", "object")
        if self.container not in ("object", "list", "single"):
            raise SpecError("container must be object, list or single")
        self.file = spec.get("file", f"{self.name}.json")
        self.key = spec.get("key", "{surah}:{ayah}" if self.scope == "ayah" else "{surah}")
        self.keep_null = bool(spec.get("keep_null", False))
        self.indent = spec.get("indent")

    @classmethod
    def from_file(cls, path: Path) -> "CustomFormat":
        text = Path(path).read_text(encoding="utf-8")
        if path.suffix.lower() == ".json":
            spec = json.loads(text)
        else:
            import yaml
            spec = yaml.safe_load(text)
        if not isinstance(spec, dict):
            raise SpecError(f"{path}: a format spec is a mapping")
        return cls(spec, str(path))

    # -- fields ------------------------------------------------------------------
    def _word(self, w: Word, surah: int, ayah: int, texts: dict[int, str], offset: int = 0) -> Any:
        f = {"word": w.word, "start_ms": w.start_ms - offset, "end_ms": w.end_ms - offset,
             "start": round((w.start_ms - offset) / 1000, 3), "end": round((w.end_ms - offset) / 1000, 3),
             "confidence": round(w.confidence, 3), "location": f"{surah}:{ayah}:{w.word}",
             "text": texts.get(w.word, ""), "surah": surah, "ayah": ayah}
        return render(self.spec.get("word", DEFAULT_WORD), f, self.keep_null)

    def _words(self, words, surah, ayah, offset=0):
        texts = dict(quran_words().get((surah, ayah), []))
        return [self._word(w, surah, ayah, texts, offset) for w in words]

    def _repeat(self, r: Repeat):
        f = {"from": f"{r.surah}:{r.ayah}:{r.from_word}", "to": f"{r.surah}:{r.ayah}:{r.to_word}",
             "start_ms": r.start_ms, "end_ms": r.end_ms, "confidence": r.confidence,
             "segments": lambda: self._words(r.words, r.surah, r.ayah)}
        return render(self.spec.get("repeat", DEFAULT_REPEAT), f, self.keep_null)

    def _opening(self, o: Opening | None, surah: int):
        if o is None:
            return None
        s, a = (1, 1) if o.kind == "basmala" else (0, 0)
        f = {"kind": o.kind, "start_ms": o.start_ms, "end_ms": o.end_ms, "confidence": o.confidence,
             "segments": lambda: self._words(o.words, s, a)}
        return render(self.spec.get("opening", DEFAULT_OPENING), f, self.keep_null)

    def _ayah_fields(self, surah: int, ayah: int, words: list[Word], heard: list[Word], repeats: list[Repeat],
                     opts: WriteOptions, extra: dict) -> dict:
        shown = heard if opts.repeats == "inline" and heard else words
        texts = quran_words().get((surah, ayah), [])
        return {"surah": surah, "ayah": ayah, "key": f"{surah}:{ayah}",
                "start_ms": min((w.start_ms for w in (heard or words)), default=0),
                "end_ms": max((w.end_ms for w in (heard or words)), default=0),
                "segments": lambda: self._words(shown, surah, ayah),
                "repeats": lambda: [self._repeat(r) for r in repeats] if opts.repeats != "inline" and repeats else None,
                "text": " ".join(t for _, t in texts), "word_count": len(texts), **extra}

    def _ayah_item(self, e: AyahEntry, opts: WriteOptions):
        f = self._ayah_fields(e.surah, e.ayah, e.words, e.heard, e.repeats, opts, {
            "audio_url": audio_url(e.audio, opts, e.surah, e.ayah), "duration": round(e.duration_ms / 1000, 3),
            "duration_ms": e.duration_ms,
            "basmala": lambda: self._opening(e.basmala, e.surah), "istiadha": lambda: self._opening(e.istiadha, e.surah)})
        return f, render(self.spec["item"], f, self.keep_null)

    def _surah_item(self, s: int, e, opts: WriteOptions):
        def ayahs():
            tpl = self.spec.get("ayah", {"start_ms": "$start_ms", "end_ms": "$end_ms", "segments": "$segments"})
            return [render(tpl, self._ayah_fields(s, a.ayah, a.words, a.heard, a.repeats, opts, {}), self.keep_null)
                    for a in e.ayahs]
        f = {"surah": s, "audio_url": audio_url(e.audio, opts, s), "duration": round(e.duration_ms / 1000, 3),
             "duration_ms": e.duration_ms, "ayahs": ayahs,
             "basmala": lambda: self._opening(e.basmala, s), "istiadha": lambda: self._opening(e.istiadha, s)}
        return f, render(self.spec["item"], f, self.keep_null)

    # -- writing -----------------------------------------------------------------
    def check(self, opts: WriteOptions) -> None:
        """Writes one made-up item, with everything an item can have, to a folder thrown away."""
        import tempfile
        ws = [Word(1, 1000, 1500), Word(2, 1500, 2000)]
        rep = [Repeat(112, 1, 1, 1, [Word(1, 500, 900)])]
        basmala, istiadha = Opening("basmala", ws), Opening("istiadha", ws)
        col = Collection(
            ayahs={"112:1": AyahEntry(112, 1, "audio/112001.mp3", 3000, ws, rep[0].words + ws, rep, basmala, istiadha)},
            surahs={112: SurahEntry(112, "112.mp3", 3000, [AyahResult(112, 1, ws, rep[0].words + ws, rep)], basmala, istiadha)})
        with tempfile.TemporaryDirectory() as tmp:
            self.write(col, Path(tmp), opts)

    def _path(self, out_dir: Path, name: str) -> Path:
        path = (out_dir / name).resolve()
        if not path.is_relative_to(out_dir.resolve()) or path == out_dir.resolve():
            raise SpecError(f"file {name!r} is outside the output folder")
        return out_dir / name

    def write(self, col: Collection, out_dir: Path, opts: WriteOptions) -> list[Path]:
        if self.scope == "ayah":
            items = [self._ayah_item(e, opts) for e in col.sorted_ayahs()]
        else:
            items = [self._surah_item(s, e, opts) for s, e in sorted(col.surahs.items())]
        files: dict[str, list] = {}
        for fields, item in items:
            name = render(self.file, {k: v for k, v in fields.items() if not callable(v)})
            files.setdefault(name, []).append((fields, item))
        out = []
        for name, group in files.items():
            if self.container == "single":
                if len(group) > 1:
                    raise SpecError(f"container single, but {len(group)} items go to {name}; put a field in `file`")
                data = group[0][1]
            elif self.container == "list":
                data = [item for _, item in group]
            else:
                data = {render(self.key, {k: v for k, v in f.items() if not callable(v)}): item for f, item in group}
            out.append(write_json(self._path(out_dir, name), data, indent=self.indent))
        return out
