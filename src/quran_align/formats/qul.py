"""QUL (Tarteel) shapes, as islamtaiwan-app loads them.

``qul`` writes ``data.json``: one object keyed ``"S:A"``::

    "2:255": {"surah_number": 2, "ayah_number": 255,
              "audio_url": "audio/002255.mp3", "duration": 52.817,
              "segments": [[1, 0, 640], [2, 640, 1310], ...]}

``segments`` are ``[word, start_ms, end_ms]``, times from the start of that ayah's own
file, one per word, word numbers only going up, never the ayah-number glyph. Optional
fields, which old app builds ignore:

``basmala`` / ``istiadha`` (ayah 1 only, when heard in its file)::

    {"start_ms": 120, "end_ms": 4980, "segments": [[1, 120, 610], ...]}

    A Basmala given as its own file (SSS000.mp3) also carries ``"audio_url"``, and its
    times are from the start of that file.

``repeats``: earlier readings the reciter went back over::

    [{"from": "2:61:12", "to": "2:61:15", "start_ms": 21400, "end_ms": 23950,
      "segments": [[12, 21400, 22010], ...]}]

With ``--repeats inline`` there is no ``repeats`` field: ``segments`` lists words as
heard, going back where the reciter did, as QUL's own files do.

An existing ``data.json`` in the output folder is updated: entries for ayahs not in this
run are kept.

``qul-surah`` writes ``surah-data.json``: one timeline per surah, keyed by surah number,
times from the start of the surah file (for videos). Its top-level fields mirror the app's
``surah-by-surah-audio/<reciter>/data.json``::

    "67": {"surah_number": 67, "audio_url": "067.mp3", "duration": 512.3,
           "basmala": {...}, "istiadha": {...},
           "ayahs": {"1": {"start_ms": 5210, "end_ms": 11800, "segments": [...]}, ...}}
"""

from __future__ import annotations

import json
from pathlib import Path

from ..collection import Collection
from ..result import Opening, Repeat
from . import Format, WriteOptions, audio_url, segments, write_json


def opening_json(o: Opening, offset: int = 0) -> dict:
    return {"start_ms": o.start_ms - offset, "end_ms": o.end_ms - offset,
            "segments": [w.segment(offset) for w in o.words]}


def repeats_json(reps: list[Repeat], offset: int = 0) -> list[dict]:
    return [{"from": f"{r.surah}:{r.ayah}:{r.from_word}", "to": f"{r.surah}:{r.ayah}:{r.to_word}",
             "start_ms": r.start_ms - offset, "end_ms": r.end_ms - offset,
             "segments": [w.segment(offset) for w in r.words]} for r in reps]


class Qul(Format):
    name = "qul"
    description = "QUL data.json, one entry per ayah (the app's per-ayah player)"
    scope = "ayah"
    filename = "data.json"

    def write(self, col: Collection, out_dir: Path, opts: WriteOptions) -> list[Path]:
        if not col.ayahs:
            return []
        path = out_dir / self.filename
        data = {}
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                data = {}
        for e in col.sorted_ayahs():
            entry = {"surah_number": e.surah, "ayah_number": e.ayah,
                     "audio_url": audio_url(e.audio, opts, e.surah, e.ayah),
                     "duration": round(e.duration_ms / 1000, 3),
                     "segments": segments(e, opts)}
            if e.basmala:
                b = opening_json(e.basmala)
                if e.basmala_audio:
                    b["audio_url"] = audio_url(e.basmala_audio, opts, e.surah, 0)
                entry["basmala"] = b
            if e.istiadha:
                entry["istiadha"] = opening_json(e.istiadha)
            if opts.repeats != "inline" and e.repeats:
                entry["repeats"] = repeats_json(e.repeats)
            data[e.key] = entry
        ordered = dict(sorted(data.items(), key=lambda kv: tuple(int(x) for x in kv[0].split(":"))))
        return [write_json(path, ordered)]


class QulSurah(Format):
    name = "qul-surah"
    description = "One timeline per surah (for videos), times from the start of the surah file"
    scope = "surah"
    filename = "surah-data.json"

    def write(self, col: Collection, out_dir: Path, opts: WriteOptions) -> list[Path]:
        if not col.surahs:
            return []
        path = out_dir / self.filename
        data = {}
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                data = {}
        for s, e in sorted(col.surahs.items()):
            entry = {"surah_number": s, "audio_url": audio_url(e.audio, opts, s),
                     "duration": round(e.duration_ms / 1000, 3)}
            if e.istiadha:
                entry["istiadha"] = opening_json(e.istiadha)
            if e.basmala:
                entry["basmala"] = opening_json(e.basmala)
            ayahs = {}
            for a in e.ayahs:
                words = a.heard if opts.repeats == "inline" and a.heard else a.words
                item = {"start_ms": a.start_ms, "end_ms": a.end_ms, "segments": [w.segment() for w in words]}
                if opts.repeats != "inline" and a.repeats:
                    item["repeats"] = repeats_json(a.repeats)
                ayahs[str(a.ayah)] = item
            entry["ayahs"] = ayahs
            data[str(s)] = entry
        return [write_json(path, dict(sorted(data.items(), key=lambda kv: int(kv[0]))))]
