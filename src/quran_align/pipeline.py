"""One audio file in, one FileResult out.

1. The file's name may say what it is (``002255.mp3`` an ayah, ``002000.mp3`` a Basmala,
   ``002.mp3`` a surah). Otherwise the surah and first ayah are found from the audio.
2. The engine hears the file once (the slow part), places the ayahs (surah layout) and
   times each ayah's words.
3. What comes before ayah 1, a Basmala and/or an Isti'adha, is heard on its own and kept
   when present, typed as such, never as an ayah.
4. Words as heard are split into one segment per word plus repeats (``repeats.py``).
5. Where an ayah's last word runs a little past the start of the next ayah, it is ended
   where the next ayah begins (``trim_overlaps``).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .audio import duration_ms, name_hint
from .backends import Backend
from .progress import Scoped
from .quran import has_basmala_before, is_ayah
from .repeats import split_repeats
from .result import AyahResult, FileResult, Opening, Word

# Share of a file's align phase spent on each stage, for the progress bar.
HEAR, PLACE, ALIGN, OPENING = 0.62, 0.08, 0.27, 0.03
# An ayah whose median word confidence is below this was not really heard (a recording
# that begins mid-ayah, or that runs past the last surah into something else).
UNSURE = 0.4
# Progress-bar span of each guess at where a recording begins, when it is found from the audio.
CANDIDATE_SPANS = ((HEAR, 0.9), (0.9, 0.95), (0.95, 0.99))
# An ayah whose last word runs at most this far past the next ayah's start is ended there.
# The next ayah's start is the first letter the model heard; the end of a last word is
# where the voice was found to stop, which slips easily into the next ayah when the
# reciter joins them. More than this, or more than the tail of the last word, is a real
# misplacement and is left for verify to fail.
TRIM_MAX_MS = 1000
# A Basmala found inside ayah 1 must end this much before ayah 1 does, so ayah 1 keeps room.
BASMALA_ROOM_MS = 300


@dataclass
class FileOptions:
    layout: str = "auto"            # auto | ayah | surah | basmala
    surah: int | None = None        # what the file is, when the name does not say
    first_ayah: int | None = None   # where a surah-layout file begins (default 1)
    surahs: list[int] | None = None # keep only these surahs


def _median(xs):
    xs = sorted(xs)
    return xs[len(xs) // 2] if xs else 0.0


def align_file(path: Path, backend: Backend, options: FileOptions | None = None,
               progress: Scoped | None = None) -> FileResult:
    options = options or FileOptions()
    path = Path(path)
    hint = name_hint(path)
    layout = options.layout if options.layout != "auto" else hint.layout
    surah = options.surah or hint.surah
    ayah = hint.ayah if layout == "ayah" else None
    if layout == "ayah" and options.first_ayah:
        ayah = options.first_ayah
    if layout == "ayah" and not (surah and ayah and is_ayah(surah, ayah)):
        raise ValueError(f"{path.name}: an ayah file needs a surah and ayah (name it SSSAAA.mp3, e.g. 002255.mp3)")

    total_ms = duration_ms(path)
    p = progress or _Null()
    if layout or surah:
        p.emit("detected", layout=layout or "surah", surahs=[surah] if surah else [], first_ayah=ayah or options.first_ayah or 1,
               basmala=None, istiadha=None, preliminary=True)

    heard = backend.hear(path, p.part(0.0, HEAR))
    total_ms = max(total_ms, round(heard.seconds * 1000)) if total_ms == 0 else total_ms
    result = FileResult(str(path), layout or "surah", total_ms, engine=backend.name)
    detection = {"from_name": hint.layout is not None and options.layout == "auto"}

    if layout == "basmala":
        if not surah:
            raise ValueError(f"{path.name}: a Basmala file needs its surah (name it SSS000.mp3, e.g. 002000.mp3)")
        o = backend.opening(path, heard, total_ms)
        if o.basmala:
            result.basmala[surah] = Opening("basmala", o.basmala)
        if o.istiadha:
            result.istiadha = Opening("istiadha", o.istiadha)
        detection["basmala_score"] = {str(surah): round(o.basmala_score, 3)}

    elif layout == "ayah":
        raw = backend.align_windows(heard, surah, [(ayah, 0.0, heard.seconds)], margin=0.0,
                                    progress=p.part(HEAR + PLACE, HEAR + PLACE + ALIGN))
        if ayah in raw:
            result.ayahs.append(_ayah(surah, ayah, raw[ayah]))
        if ayah == 1 and result.ayahs:
            _openings(result, backend, path, heard, surah, result.ayahs[0].start_ms, detection, first=True)
        detection["windows"] = {str(surah): [[ayah, 0.0, round(heard.seconds, 3)]]}

    else:
        located = surah is None
        if located:
            candidates = backend.locate(heard)
            if not candidates:
                raise ValueError(f"{path.name}: could not tell which surah this is; pass --surah")
            detection["candidates"] = [f"{s}:{a} ({sc:.2f})" for s, a, sc in candidates]
        else:
            candidates = [(surah, options.first_ayah or 1, 1.0)]
        best = None
        for i, (s0, at, score) in enumerate(candidates):
            # A located start: begin one ayah early (neighbours score alike); it is dropped if not heard.
            first = options.first_ayah or (max(1, at - 1) if located else at)
            # The first guess gets most of the bar; a retry still moves it (never backwards).
            span = p.part(*CANDIDATE_SPANS[min(i, len(CANDIDATE_SPANS) - 1)])
            found, ayahs, openings = _follow_and_align(backend, path, heard, s0, first, located, options, span)
            words = sum(len(a.words) for a in ayahs)
            if best is None or words > best[0]:
                best = (words, s0, at, score, found, ayahs, openings)
            if len(ayahs) >= 2 or not located:
                break
        _, surah, at, score, found, ayahs, openings = best
        if located:
            detection.update(located=f"{surah}:{at}", locate_score=round(score, 3))
        detection["windows"] = {str(s): [[a, round(st, 3), round(en, 3)] for a, st, en in ws] for s, ws in found.items()}
        result.ayahs = ayahs
        for s, until_ms, first_in_file, from_ms in openings:
            _openings(result, backend, path, heard, s, until_ms, detection, first=first_in_file, from_ms=from_ms)
        trimmed = trim_overlaps(result.ayahs)
        if trimmed:
            detection["trimmed"] = trimmed
        if len(result.ayahs) == 1 and located and options.layout == "auto":
            result.layout = "ayah"

    result.detection = detection
    result.loudness = backend.loudness(heard)
    p.fraction(1.0, stage="align")
    p.emit("detected", layout=result.layout, surahs=result.surahs,
           first_ayah=result.ayahs[0].ayah if result.ayahs else None,
           basmala=bool(result.basmala), istiadha=result.istiadha is not None, preliminary=False)
    return result


def _follow_and_align(backend: Backend, path: Path, heard, surah: int, first: int, located: bool,
                      options: FileOptions, p) -> tuple[dict, list[AyahResult], list[tuple]]:
    """Place and time the ayahs of a recording that begins at surah:first. Returns the
    windows found, the ayahs, and where to look for a Basmala: [(surah, ayah 1 start ms,
    first in file, from ms)]."""
    p = p or _Null()
    found = backend.follow(heard, surah, first, progress=p.part(0.0, PLACE / (1 - HEAR)))
    out: list[AyahResult] = []
    openings = []
    n = max(1, len(found))
    lo0 = PLACE / (1 - HEAR)
    for i, (s, windows) in enumerate(found.items()):
        if options.surahs and s not in options.surahs:
            continue
        lo = lo0 + (1 - lo0) * i / n
        raw = backend.align_windows(heard, s, windows, margin=1.0, progress=p.part(lo, lo + (1 - lo0) / n))
        ayahs = [_ayah(s, a, raw[a]) for a in sorted(raw)]
        if i == 0 and located:
            while ayahs and _median(w.confidence for w in ayahs[0].words) < UNSURE:
                ayahs.pop(0)
        if i > 0 and _median(w.confidence for a in ayahs for w in a.words) < UNSURE:
            break       # what follows the last surah is not the next surah
        if ayahs and ayahs[0].ayah == 1:
            before = [a for a in out if a.surah != s]
            openings.append((s, ayahs[0].start_ms, not before, before[-1].end_ms if before else 0))
        out.extend(ayahs)
    return found, out, openings


def _ayah(surah: int, ayah: int, heard: list[Word]) -> AyahResult:
    words, repeats = split_repeats(surah, ayah, heard)
    return AyahResult(surah, ayah, words, list(heard), repeats)


def _openings(result: FileResult, backend: Backend, path: Path, heard, surah: int, until_ms: int,
              detection: dict, first: bool, from_ms: int = 0) -> None:
    """Basmala (and, at the very start of the file, Isti'adha) before ayah 1 of ``surah``."""
    if from_ms:
        o = backend.opening_between(path, heard, from_ms, until_ms) if hasattr(backend, "opening_between") else None
        if o and o.basmala and has_basmala_before(surah):
            result.basmala[surah] = Opening("basmala", o.basmala)
        return
    o = backend.opening(path, heard, until_ms)
    if not o.basmala and has_basmala_before(surah):
        o = _basmala_inside_ayah1(result, backend, path, heard, surah, detection) or o
    detection.setdefault("basmala_score", {})[str(surah)] = round(o.basmala_score, 3)
    if o.basmala and has_basmala_before(surah):
        result.basmala[surah] = Opening("basmala", o.basmala)
    if o.istiadha and first:
        result.istiadha = Opening("istiadha", o.istiadha)


def _basmala_inside_ayah1(result: FileResult, backend: Backend, path: Path, heard, surah: int,
                          detection: dict):
    """A Basmala taken for ayah 1. When ayah 1 shares words with the Basmala (55:1 is
    ٱلرَّحۡمَٰنُ, the Basmala's third word), the whole recording, heard at once, can place
    ayah 1 on the Basmala's own ٱلرَّحۡمَٰنِ and stretch it over the rest of the Basmala.
    The opening is then heard only up to that wrong start, and has no Basmala in it.

    So the opening up to where ayah 1 ends is heard again as Basmala then ayah 1. When the
    Basmala is heard clearly there and ayah 1 begins well after the start found, ayah 1 is
    aligned again from there, and the opening heard up to it. Returns that opening, or None
    when nothing changes."""
    i = next((k for k, a in enumerate(result.ayahs) if a.surah == surah and a.ayah == 1), None)
    if i is None:
        return None
    first = result.ayahs[i]
    start = backend.ayah1_after_basmala(path, heard, surah, first.end_ms)
    if start is None or start - first.start_ms < BASMALA_ROOM_MS or start > first.end_ms - BASMALA_ROOM_MS:
        return None
    o = backend.opening(path, heard, start)
    if not o.basmala:
        return None
    windows = [(1, o.basmala[-1].end_ms / 1000, first.end_ms / 1000)]
    nxt = next((a for a in result.ayahs if a.surah == surah and a.ayah == 2), None)
    if nxt:     # ayah 1's last word ends where the voice stops, before ayah 2 begins
        windows.append((2, nxt.start_ms / 1000, nxt.end_ms / 1000))
    words = backend.align_windows(heard, surah, windows, margin=0.0).get(1)
    if not words:
        return None
    again = _ayah(surah, 1, words)
    if ([w.word for w in again.words] != [w.word for w in first.words] or again.start_ms < o.basmala[-1].end_ms
            or again.end_ms > first.end_ms):
        return None
    result.ayahs[i] = again
    windows = detection.get("windows", {}).get(str(surah))
    if windows and windows[0][0] == 1:
        windows[0][1] = round(again.start_ms / 1000, 3)
    detection.setdefault("moved", []).append(
        {"key": again.key, "from_ms": first.start_ms, "to_ms": again.start_ms, "why": "basmala"})
    return o


def trim_overlaps(ayahs: list[AyahResult], limit_ms: int = TRIM_MAX_MS) -> list[dict]:
    """Ends each ayah no later than the next one (in time) begins, where only the tail of
    its words runs over, by at most ``limit_ms``. Returns what was trimmed."""
    out = []
    ordered = sorted(ayahs, key=lambda a: a.start_ms)
    for a, b in zip(ordered, ordered[1:]):
        cut = b.start_ms
        over = a.end_ms - cut
        if over <= 0 or over > limit_ms:
            continue
        everything = a.words + a.heard + [w for r in a.repeats for w in r.words]
        if any(w.start_ms >= cut for w in everything if w.end_ms > cut):
            continue        # a whole word inside the next ayah: not a tail, leave it to verify
        for w in everything:
            if w.end_ms > cut:
                w.end_ms = cut
        out.append({"key": a.key, "next": b.key, "ms": over})
    return out


class _Null:
    def emit(self, *a, **k):
        pass

    def part(self, *a, **k):
        return self

    def fraction(self, *a, **k):
        pass
