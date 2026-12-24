"""One audio file in, one FileResult out.

1. The file's name may say what it is (``002255.mp3`` an ayah, ``002000.mp3`` a Basmala,
   ``002.mp3`` a surah). Otherwise the surah and first ayah are found from the audio.
2. The engine hears the file once (the slow part), places the ayahs (surah layout) and
   times each ayah's words.
3. What comes before the first ayah, a Basmala (before ayah 1) and/or an Isti'adha, is heard
   on its own and kept when present, typed as such, never as an ayah.
4. Words as heard are split into one segment per word plus repeats (``repeats.py``).
5. Where an ayah's last word runs a little past the start of the next ayah, it is ended
   where the next ayah begins (``trim_overlaps``).
6. A file heard badly against the surah its name gives is looked up from its audio; one that
   is clearly something else fails and says what it sounds like, rather than getting timings.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .audio import NameHint, duration_ms, name_hint
from .backends import Backend
from .progress import Scoped
from .quran import ayah_count, has_basmala_before, is_ayah
from .repeats import split_repeats
from .result import AyahResult, FileResult, Opening, Word

# Share of a file's align phase spent on each stage, for the progress bar.
HEAR, PLACE, ALIGN, OPENING = 0.62, 0.08, 0.27, 0.03
# An ayah whose median word confidence is below this was not really heard (a recording
# that begins mid-ayah, or that runs past the last surah into something else).
UNSURE = 0.4
FIRST_WORDS = 5
# Progress-bar span of each guess at where a recording begins, when it is found from the audio.
CANDIDATE_SPANS = ((HEAR, 0.9), (0.9, 0.95), (0.95, 0.99))
# An ayah whose last word runs at most this far past the next ayah's start is ended there.
# The next ayah's start is the first letter the model heard; the end of a last word is
# where the voice was found to stop, which slips easily into the next ayah when the
# reciter joins them. More than this, or more than the tail of the last word, is a real
# misplacement and is left for verify to fail.
TRIM_MAX_MS = 1000
# Raise this when a change here or in an engine alters the timings a file gets, so that
# ``--resume`` aligns files done by an older version again. 2: the repairs of #3, and the
# Isti'adha before a first ayah with no Basmala.
RESULTS_VERSION = 2
# ffprobe guesses the length of some mp3s (variable bitrate without a header) from their
# first frames, and can be minutes off. Further from what was decoded than this, it is not used.
DURATION_SLACK_MS = 500
# A file is something else than its name says when that is heard this many times better.
MISNAMED_FACTOR = 2.0
# A Basmala found inside ayah 1 must end this much before ayah 1 does, so ayah 1 keeps room.
BASMALA_ROOM_MS = 300


@dataclass
class FileOptions:
    layout: str = "auto"            # auto | ayah | surah | basmala; anything but auto overrides the name
    surah: int | None = None        # what the file is, when the name does not say (or with a layout given)
    first_ayah: int | None = None   # where a surah-layout file begins (default 1), or the ayah of
                                    # an ayah file whose name does not say
    surahs: list[int] | None = None # keep only these surahs


def _median(xs):
    xs = sorted(xs)
    return xs[len(xs) // 2] if xs else 0.0


def _quality(ayahs: list[AyahResult], seconds: float) -> float:
    """How well these ayahs explain the recording, 0 to 1: how clearly their words were heard,
    times the share of the recording they cover. A long ayah forced onto a short recording has
    many words, none of them clear; a short one that merely fits somewhere leaves much unheard."""
    words = [w for a in ayahs for w in a.words]
    if not words or seconds <= 0:
        return 0.0
    covered = sum(a.end_ms - a.start_ms for a in ayahs) / 1000 / seconds
    return sum(w.confidence for w in words) / len(words) * min(1.0, covered)


def what_it_is(hint: NameHint, options: FileOptions) -> tuple[str | None, int | None, int | None]:
    """(layout, surah, ayah) of a file. Its name comes first and the options fill in what the
    name does not say, so ``--surah`` or ``--from-ayah`` on a folder cannot relabel its named
    files. Giving a layout says the names are not to be trusted, and turns that around."""
    layout = options.layout if options.layout != "auto" else hint.layout
    surah = (hint.surah or options.surah) if options.layout == "auto" else (options.surah or hint.surah)
    ayah = (hint.ayah or options.first_ayah) if layout == "ayah" else None
    return layout, surah, ayah


def align_file(path: Path, backend: Backend, options: FileOptions | None = None,
               progress: Scoped | None = None) -> FileResult:
    options = options or FileOptions()
    path = Path(path)
    hint = name_hint(path)
    layout, surah, ayah = what_it_is(hint, options)
    if layout == "ayah" and not (surah and ayah and is_ayah(surah, ayah)):
        raise ValueError(f"{path.name}: an ayah file needs a surah and ayah (name it SSSAAA.mp3, e.g. 002255.mp3)")

    total_ms = duration_ms(path)
    p = progress or _Null()
    if layout or surah:
        p.emit("detected", layout=layout or "surah", surahs=[surah] if surah else [], first_ayah=ayah or options.first_ayah or 1,
               basmala=None, istiadha=None, preliminary=True)

    heard = backend.hear(path, p.part(0.0, HEAR))
    decoded_ms = round(heard.seconds * 1000)
    detection = {"from_name": hint.layout is not None and options.layout == "auto"}
    if abs(total_ms - decoded_ms) > DURATION_SLACK_MS:
        detection["duration_probed_ms"] = total_ms
        total_ms = decoded_ms
    result = FileResult(str(path), layout or "surah", total_ms, engine=backend.name)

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
        _check_name(result, backend, path, heard, f"{surah}:{ayah}")

    else:
        located = surah is None
        if located:
            candidates = backend.locate(heard)
            if not candidates:
                raise ValueError(f"{path.name}: could not tell which surah this is; pass --surah")
            detection["candidates"] = [f"{s}:{a} ({sc:.2f})" for s, a, sc in candidates]
            # Neighbouring ayahs score alike, so begin one early; an ayah not heard is dropped. A
            # recording of one short ayah can be swallowed whole by the one before it, so then
            # also begin at the ayah itself, and at the next.
            tries = [(s, at, sc, first) for s, at, sc in candidates
                     for first in ([options.first_ayah] if options.first_ayah else [at - 1, at, at + 1]) if is_ayah(s, first)]
        else:
            tries = [(surah, options.first_ayah or 1, 1.0, options.first_ayah or 1)]
        best = None
        for i, (s0, at, score, first) in enumerate(tries):
            # The first guess gets most of the bar; a retry still moves it (never backwards).
            span = p.part(*CANDIDATE_SPANS[min(i, len(CANDIDATE_SPANS) - 1)])
            found, ayahs, openings, dropped = _follow_and_align(backend, path, heard, s0, first, located, options, span)
            quality = _quality(ayahs, heard.seconds)
            if best is None or quality > best[0]:
                best = (quality, s0, at, score, found, ayahs, openings, dropped)
            # Good enough to stop looking: the words are clear, and so are the very first ones. A
            # start one ayah too early takes the first words from the ayah that is really there.
            if not located or (_median(w.confidence for a in ayahs for w in a.words) >= UNSURE
                               and _median(w.confidence for w in ayahs[0].words[:FIRST_WORDS]) >= UNSURE
                               and (len(ayahs) >= 2 or quality >= UNSURE)):
                break
        _, surah, at, score, found, ayahs, openings, dropped = best
        if located:
            detection.update(located=f"{surah}:{at}", locate_score=round(score, 3))
        detection["windows"] = {str(s): [[a, round(st, 3), round(en, 3)] for a, st, en in ws] for s, ws in found.items()}
        result.ayahs = ayahs
        if dropped:
            detection["dropped"] = dropped
        if options.first_ayah:
            detection["begins_at"] = options.first_ayah
        if not located:
            _check_name(result, backend, path, heard, f"{surah}:{at}")
        for s, until_ms, first_in_file, from_ms in openings:
            _openings(result, backend, path, heard, s, until_ms, detection, first=first_in_file, from_ms=from_ms)
        trimmed = trim_overlaps(result.ayahs)
        if trimmed:
            detection["trimmed"] = trimmed
        if len(result.ayahs) == 1 and located and options.layout == "auto":
            result.layout = "ayah"

    _istiadha_alone(result, backend, path, heard, detection)
    result.detection = detection
    result.loudness = backend.loudness(heard)
    p.fraction(1.0, stage="align")
    p.emit("detected", layout=result.layout, surahs=result.surahs,
           first_ayah=result.ayahs[0].ayah if result.ayahs else None,
           basmala=bool(result.basmala), istiadha=result.istiadha is not None, preliminary=False)
    return result


def _follow_and_align(backend: Backend, path: Path, heard, surah: int, first: int, located: bool,
                      options: FileOptions, p) -> tuple[dict, list[AyahResult], list[tuple], list[dict]]:
    """Place and time the ayahs of a recording that begins at surah:first. Returns the
    windows found, the ayahs, where to look for a Basmala: [(surah, ayah 1 start ms, first
    in file, from ms)], and the surahs heard but left out by ``options.surahs``:
    [{"surah", "start_ms", "end_ms"}]."""
    p = p or _Null()
    found = backend.follow(heard, surah, first, progress=p.part(0.0, PLACE / (1 - HEAR)))
    out: list[AyahResult] = []
    openings = []
    dropped: list[dict] = []
    before_ms = 0           # where the surah before this one ends, kept or not
    n = max(1, len(found))
    lo0 = PLACE / (1 - HEAR)
    for i, (s, windows) in enumerate(found.items()):
        if options.surahs and s not in options.surahs:
            # Its first ayah tells whether this surah is really there; that and the last one
            # tell where it begins and ends, which bounds what is kept beside it.
            raw = backend.align_windows(heard, s, windows[:1], margin=1.0)
            ayahs = [_ayah(s, a, raw[a]) for a in raw]
            if i > 0 and _median(w.confidence for a in ayahs for w in a.words) < UNSURE:
                break
            begin = ayahs[0].start_ms if ayahs else round(windows[0][1] * 1000)
            if before_ms and windows[0][0] == 1 and has_basmala_before(s) and hasattr(backend, "opening_between"):
                o = backend.opening_between(path, heard, before_ms, begin)
                begin = o.basmala[0].start_ms if o.basmala else begin
            raw = backend.align_windows(heard, s, windows[-2:], margin=1.0)
            last = raw.get(windows[-1][0])
            before_ms = max(begin, max(w.end_ms for w in last) if last else round(windows[-1][2] * 1000))
            dropped.append({"surah": s, "start_ms": begin, "end_ms": before_ms})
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
            openings.append((s, ayahs[0].start_ms, i == 0, before_ms))
        out.extend(ayahs)
        if ayahs:
            before_ms = ayahs[-1].end_ms
    return found, out, openings, dropped


def _check_name(result: FileResult, backend: Backend, path: Path, heard, said: str) -> None:
    """Fails a file that is clearly not the surah or ayah its name (or an option) says: its
    words are then placed on audio that says something else, and look like real timings.

    Only a file that looks wrong is checked: heard badly, or a surah recording of which only
    a small part was found. What it sounds like is aligned too, and has to be heard much better."""
    words = [w for a in result.ayahs for w in a.words]
    surah = int(said.split(":")[0])
    partly = result.layout == "surah" and _quality(result.ayahs, heard.seconds) < UNSURE \
        and (not result.ayahs or result.ayahs[-1].ayah < ayah_count(surah))
    if words and _median(w.confidence for w in words) >= UNSURE and not partly:
        return
    ours = _quality(result.ayahs, heard.seconds)
    clear = {a.key for a in result.ayahs if _median(w.confidence for w in a.words) >= UNSURE}
    for s, at, _ in backend.locate(heard):
        if f"{s}:{at}" == said or f"{s}:{at}" in clear:
            continue
        if result.layout == "ayah":
            raw = backend.align_windows(heard, s, [(at, 0.0, heard.seconds)], margin=0.0)
            theirs = [_ayah(s, a, raw[a]) for a in raw]
        else:
            theirs = _follow_and_align(backend, path, heard, s, at, True, FileOptions(), None)[1]
        if (_median(w.confidence for a in theirs for w in a.words) >= UNSURE
                and _quality(theirs, heard.seconds) > max(UNSURE, MISNAMED_FACTOR * ours)):
            if s == surah and result.layout == "surah":
                raise ValueError(f"{path.name}: it begins at {theirs[0].key}, not {said}; pass --from-ayah {theirs[0].ayah}")
            raise ValueError(f"{path.name}: this is not {said}, it sounds like {theirs[0].key}; rename it, or say what "
                             f"it is (--layout {result.layout} --surah {s})")


def _istiadha_alone(result: FileResult, backend: Backend, path: Path, heard, detection: dict) -> None:
    """An Isti'adha with no Basmala after it, before whatever ayah the recording begins with:
    al-Fatiha (its Basmala is ayah 1), at-Tawbah (it has none), or a start inside a surah."""
    if result.istiadha or not result.ayahs:
        return
    first = min(result.ayahs, key=lambda a: a.start_ms)
    if any(o.start_ms < first.start_ms for o in result.basmala.values()):
        return      # looked for together with that Basmala
    if any(d["start_ms"] < first.start_ms for d in detection.get("dropped", [])):
        return      # the recording begins with a surah that was left out
    said = first.heard or first.words
    words = backend.istiadha_before(path, heard, first.surah, first.ayah, said)
    if not words:
        # An Isti'adha can pass for an earlier reading of the ayah's first words. A reciter who
        # really goes back to word 1 fits the ayah better than the Isti'adha.
        again = next((i for i in range(1, len(said)) if said[i].word <= said[i - 1].word), None)
        if again is None or said[again].word != 1:
            return
        words = backend.istiadha_before(path, heard, first.surah, first.ayah, said[again:])
        if not words or _mean(words) <= _mean(said[:again]):
            return
        result.ayahs[result.ayahs.index(first)] = _ayah(first.surah, first.ayah, said[again:])
    result.istiadha = Opening("istiadha", words)


def _mean(words: list[Word]) -> float:
    return sum(w.confidence for w in words) / len(words)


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
