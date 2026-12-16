"""Progress events, for a GUI (the Mac app) or a log.

With ``--progress jsonl`` the CLI prints one JSON object per line on stdout and nothing
else there; human messages go to stderr. Every event has ``event``, ``t`` (seconds since
the run began) and, when it is about a file, ``file`` and ``index`` (0-based, in the batch).

Events, in the order they come:

``run_start``   ``total`` files, ``phases`` (``["align"]`` or ``["align", "verify"]``)
``file_start``  a file begins
``detected``    early facts for the file's chips: ``layout`` (ayah|surah|basmala),
                ``surahs``, ``first_ayah``, ``basmala`` (bool), ``istiadha`` (bool)
``progress``    ``phase`` (align|verify), ``fraction`` (0..1, never goes down within a
                file and phase), ``stage`` (hear|align|opening|cut|write|check), and for the
                align stage ``ayah`` ("S:A") when known
``file_done``   ``status`` (ok|failed|skipped, with ``reason`` when skipped), ``ayahs``
                aligned, ``outputs`` (files written for this file: its record, cut mp3s,
                review clips), and with verify ``verdict`` (verified|review|failed),
                ``flags`` and ``failures`` (counts). A skipped file gets no ``file_start``.
``error``       ``message``; the run goes on to the next file
``warning``     ``code`` (conflict|uncut) and ``message``, after all files, about the batch
``run_done``    ``ok``, ``failed``, ``skipped`` counts and ``outputs`` (the formats, written
                once all files are done, also when the run is stopped part way, then with
                ``interrupted``)
"""

from __future__ import annotations

import json
import sys
import time
from typing import Callable, TextIO

Event = dict
Listener = Callable[[Event], None]


class Progress:
    """Sends events to a listener, keeping ``fraction`` from going backwards."""

    def __init__(self, listener: Listener | None = None):
        self.listener = listener
        self.t0 = time.monotonic()
        self._last: dict[tuple, float] = {}

    def emit(self, event: str, **fields) -> None:
        if self.listener is None:
            return
        if event == "progress":
            key = (fields.get("index"), fields.get("phase"))
            frac = max(0.0, min(1.0, float(fields.get("fraction", 0.0))))
            frac = max(frac, self._last.get(key, 0.0))
            self._last[key] = frac
            fields["fraction"] = round(frac, 4)
        self.listener({"event": event, "t": round(time.monotonic() - self.t0, 3), **fields})

    def scoped(self, **fields) -> "Scoped":
        return Scoped(self, fields)


class Scoped:
    """A Progress with some fields (file, index, phase) filled in, and a share of the
    phase's 0..1 range (``lo``..``hi``) that its own fractions are mapped into."""

    def __init__(self, progress: Progress, fields: dict, lo: float = 0.0, hi: float = 1.0):
        self.progress, self.fields, self.lo, self.hi = progress, fields, lo, hi

    def emit(self, event: str, **fields) -> None:
        if event == "progress" and "fraction" in fields:
            fields["fraction"] = self.lo + (self.hi - self.lo) * float(fields["fraction"])
        self.progress.emit(event, **{**self.fields, **fields})

    def part(self, lo: float, hi: float, **fields) -> "Scoped":
        span = self.hi - self.lo
        return Scoped(self.progress, {**self.fields, **fields}, self.lo + span * lo, self.lo + span * hi)

    def fraction(self, value: float, **fields) -> None:
        self.emit("progress", fraction=value, **fields)


def jsonl_listener(stream: TextIO = sys.stdout) -> Listener:
    def listen(event: Event) -> None:
        stream.write(json.dumps(event, ensure_ascii=False) + "\n")
        stream.flush()
    return listen


def text_listener(stream: TextIO = sys.stderr) -> Listener:
    """Short human lines: one per file and phase, not every progress tick."""
    def listen(event: Event) -> None:
        kind = event["event"]
        name = event.get("file", "")
        if kind == "file_start":
            stream.write(f"[{event['index'] + 1}/{event['total']}] {name}\n")
        elif kind == "detected":
            chips = [event["layout"], "surah " + ",".join(map(str, event.get("surahs", [])))]
            if event.get("basmala"):
                chips.append("basmala")
            if event.get("istiadha"):
                chips.append("isti'adha")
            stream.write("    " + " · ".join(chips) + "\n")
        elif kind == "file_done" and event.get("status") == "skipped":
            stream.write(f"[{event['index'] + 1}/{event['total']}] {name}: skipped ({event.get('reason', '')})\n")
        elif kind == "warning":
            stream.write(f"warning: {event['message']}\n")
        elif kind == "file_done":
            extra = f", {event['verdict']} ({event.get('flags', 0)} flags)" if "verdict" in event else ""
            stream.write(f"    {event['status']}: {event.get('ayahs', 0)} ayahs{extra}\n")
        elif kind == "error":
            stream.write(f"    error: {event['message']}\n")
        elif kind == "run_done":
            stream.write(f"done: {event['ok']} ok, {event['failed']} failed, {event.get('skipped', 0)} skipped\n")
        stream.flush()
    return listen
