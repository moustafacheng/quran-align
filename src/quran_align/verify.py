"""The optional self-check after conversion.

The first run is always the output. Verification never replaces it: it marks each file
``verified``, ``review`` (N spots worth a listen) or ``failed``, and can cut a 3-second
clip around each spot so a long surah takes a minute of listening instead of an hour.

Hard checks (any failure marks the file ``failed``):

order      word numbers and times only go forward inside an ayah; ayahs do not overlap
coverage   one segment per word of the word list, never the ayah-number glyph; no ayah
           missing between the first and last found in a surah recording
bounds     every time inside the audio

Review flags:

ayah_placement  the second engine, following the recording on its own, puts an ayah's
                start more than ``placement_ms`` (500) away, or does not find it
second_opinion  a different engine disagrees on a word's start or end by more than
                ``agree_ms`` (80), in an ayah where fewer than ``ayah_pass`` (95%) of
                words agree. Same engine twice proves nothing (no randomness), so the
                default second engine hears altered audio; that is weaker, and the
                report says which engine was used.
incomplete      a recording named as a whole surah (``067.mp3``) that does not begin with its
                first ayah or end with its last
speech_in_gap   a pause of 300 ms or more between words that has voice in it (a missed
                word or an unlisted repeat), or a second or more of voice before the first
                word or after the last; a Basmala or Isti'adha is not a gap
cut_on_speech   an ayah cut that lands where the voice is loud
short_word      a word under 60 ms
long_word       a word more than 3x the usual length for its letters (not at a pause or a
                stop mark), a madd or a ghunnah counted as the extra letters it is held for
low_confidence  any word under 0.3, and those of the file's least confident 1% under 0.4
opening         a Basmala, Isti'adha or repeat heard with confidence under 0.5
repaired        an ayah's last word ran more than ``agree_ms`` into the next ayah and was ended
                where it begins,
                or ayah 1 was found to hold the Basmala and was aligned again after it
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from .audio import name_hint
from .backends import Backend
from .quran import ayah_count, word_count
from .result import FileResult, Word

AGREE_MS = 80
PLACEMENT_MS = 500
AYAH_PASS = 0.95
FILE_PASS = 0.99
GAP_MS = 300
SHORT_MS = 60
LONG_FACTOR = 3.0
CONFIDENCE_FLOOR = 0.3
LOWEST_SHARE = 0.01
# On clear recitations the median word is near 0.85 and the lowest 1% between 0.35 and 0.5, so
# being among the lowest says nothing by itself: a perfect file has a lowest 1% too.
LOWEST_BELOW = 0.4
EDGE_VOICE_MS = 1000     # voice before the first or after the last word worth a listen
OPENING_FLOOR = 0.5
MAX_CLIPS = 200


@dataclass
class Spot:
    kind: str
    at_ms: int
    key: str = ""          # "S:A" or "S:A:W"
    detail: str = ""

    def to_dict(self) -> dict:
        return {"kind": self.kind, "at_ms": self.at_ms, "key": self.key, "detail": self.detail}


@dataclass
class FileCheck:
    path: str
    failures: list[Spot] = field(default_factory=list)
    flags: list[Spot] = field(default_factory=list)
    second_opinion: dict = field(default_factory=dict)
    clips: list[str] = field(default_factory=list)
    clips_failed: int = 0

    @property
    def verdict(self) -> str:
        if self.failures:
            return "failed"
        return "review" if self.flags else "verified"

    def to_dict(self) -> dict:
        return {"path": self.path, "verdict": self.verdict, "failures": [s.to_dict() for s in self.failures],
                "flags": [s.to_dict() for s in self.flags], "second_opinion": self.second_opinion, "clips": self.clips,
                **({"clips_failed": self.clips_failed} if self.clips_failed else {})}


# -- hard checks ------------------------------------------------------------------

def hard_checks(fr: FileResult, check: FileCheck) -> None:
    fail = check.failures.append
    prev_end, prev_key = -1, None
    for a in sorted(fr.ayahs, key=lambda x: x.start_ms):
        count = word_count(a.surah, a.ayah)
        idx = [w.word for w in a.words]
        if idx != sorted(idx) or len(set(idx)) != len(idx):
            fail(Spot("order", a.start_ms, a.key, "word numbers go back or repeat in segments"))
        if idx != list(range(1, count + 1)):
            missing = sorted(set(range(1, count + 1)) - set(idx))
            extra = sorted(set(idx) - set(range(1, count + 1)))
            fail(Spot("coverage", a.start_ms, a.key, f"missing words {missing[:8]} extra {extra[:8]}"))
        for w0, w1 in zip(a.words, a.words[1:]):
            if w1.start_ms < w0.start_ms:
                fail(Spot("order", w1.start_ms, f"{a.key}:{w1.word}", "starts before the word before it"))
        for w in a.words + [x for r in a.repeats for x in r.words]:
            if w.start_ms >= w.end_ms:
                fail(Spot("order", w.start_ms, f"{a.key}:{w.word}", "start not before end"))
            if w.start_ms < 0 or w.end_ms > fr.duration_ms + 50:
                fail(Spot("bounds", w.start_ms, f"{a.key}:{w.word}", f"outside the audio (0..{fr.duration_ms} ms)"))
        if a.start_ms < prev_end:
            fail(Spot("order", a.start_ms, a.key, f"begins before {prev_key} ends"))
        prev_end, prev_key = a.end_ms, a.key
    if fr.layout == "surah":
        for s in fr.surahs:
            got = sorted(a.ayah for a in fr.ayahs_of(s))
            if got:
                missing = sorted(set(range(got[0], got[-1] + 1)) - set(got))
                for n in missing:
                    fail(Spot("coverage", 0, f"{s}:{n}", "ayah not found"))


def incomplete_flags(fr: FileResult, check: FileCheck) -> None:
    """A surah recording that stops early, or begins late, is timed correctly as far as it
    goes, so nothing else notices. Only where the whole surah was to be expected: the file is
    named as one, or another surah follows it in the same file."""
    if fr.layout != "surah":
        return
    named = name_hint(Path(fr.path))
    ordered = sorted(fr.ayahs, key=lambda a: a.start_ms)
    surahs = list(dict.fromkeys(a.surah for a in ordered))
    for i, s in enumerate(surahs):
        got = [a for a in ordered if a.surah == s]
        first, last, count = min(a.ayah for a in got), max(a.ayah for a in got), ayah_count(s)
        whole = named.layout == "surah" and named.surah == s and fr.detection.get("from_name", True)
        begins = fr.detection.get("begins_at") or 1
        if first > 1 and (i > 0 or (whole and first > begins)):
            check.flags.append(Spot("incomplete", got[0].start_ms, f"{s}:{first}", f"begins at ayah {first}, not 1"))
        if last < count and (i < len(surahs) - 1 or whole):
            check.flags.append(Spot("incomplete", got[-1].end_ms, f"{s}:{last}", f"ends at ayah {last} of {count}"))


def repair_flags(fr: FileResult, check: FileCheck) -> None:
    """What the pipeline repaired, so it gets a listen."""
    for t in fr.detection.get("trimmed", []):
        if t["ms"] <= AGREE_MS:
            continue        # within what two engines may differ by
        a = next((x for x in fr.ayahs if x.key == t["key"]), None)
        if a:
            check.flags.append(Spot("repaired", a.end_ms, t["key"],
                                    f"ran {t['ms']} ms into {t['next']}; now ends where {t['next']} begins"))
    for m in fr.detection.get("moved", []):
        check.flags.append(Spot("repaired", m["to_ms"], m["key"],
                                f"held the Basmala; now starts at {m['to_ms']} ms, was {m['from_ms']} ms"))


# -- second opinion ---------------------------------------------------------------

def second_opinion(fr: FileResult, backend: Backend, check: FileCheck, progress=None) -> None:
    """The second engine hears the file itself and, for a surah recording, finds the ayahs
    itself too, so both where the ayahs are and when the words are get a second look."""
    from .pipeline import _ayah, trim_overlaps
    heard = backend.hear(Path(fr.path), progress.part(0.0, 0.7) if progress else None)
    own_windows = {s: [tuple(w) for w in ws] for s, ws in (fr.detection.get("windows") or {}).items()}
    windows = own_windows
    placement = {}
    if fr.layout == "surah" and fr.ayahs:
        first = min(fr.ayahs, key=lambda a: a.start_ms)
        begin = (first.surah, first.ayah)
        # The recording may begin with a surah that was left out (--surahs): follow from there.
        heard_first = min(((ws[0][1], int(s), ws[0][0]) for s, ws in own_windows.items() if ws), default=None)
        if heard_first and heard_first[1] != first.surah:
            begin = heard_first[1:]
        found = backend.follow(heard, *begin, progress=progress.part(0.7, 0.8) if progress else None)
        found = {str(s): ws for s, ws in found.items() if int(s) in fr.surahs}
        if found:
            windows = found
        theirs = {f"{s}:{a}": st for s, ws in found.items() for a, st, _ in ws}
        for a in fr.ayahs:
            t = theirs.get(a.key)
            if t is None:
                check.flags.append(Spot("ayah_placement", a.start_ms, a.key, "the second engine did not find this ayah"))
            elif abs(t * 1000 - a.start_ms) > PLACEMENT_MS:
                check.flags.append(Spot("ayah_placement", a.start_ms, a.key,
                                        f"second engine starts it at {round(t * 1000)} ms, ours at {a.start_ms} ms"))
        placement = {"ayahs_found": sum(1 for a in fr.ayahs if a.key in theirs), "ayahs": len(fr.ayahs)}
    other_ayahs = []
    for s, ws in windows.items():
        margin = 0.0 if fr.layout == "ayah" else 1.0
        raw = backend.align_windows(heard, int(s), [tuple(w) for w in ws], margin=margin,
                                    progress=progress.part(0.8, 1.0) if progress else None)
        other_ayahs += [_ayah(int(s), a, words) for a, words in raw.items()]
    trim_overlaps(other_ayahs)       # as the first run was
    other: dict[str, list[Word]] = {a.key: a.words for a in other_ayahs}
    ayahs_ok, total, words_ok, words_total = 0, 0, 0, 0
    for a in fr.ayahs:
        theirs_w = {w.word: w for w in other.get(a.key, [])}
        agree, bad = 0, []
        for w in a.words:
            t = theirs_w.get(w.word)
            if t and abs(t.start_ms - w.start_ms) <= AGREE_MS and abs(t.end_ms - w.end_ms) <= AGREE_MS:
                agree += 1
            else:
                bad.append((w, t))
        total += 1
        words_total += len(a.words)
        words_ok += agree
        if a.words and agree / len(a.words) >= AYAH_PASS:
            ayahs_ok += 1
        else:
            for w, t in bad:
                detail = "not found by the second engine" if t is None else \
                    f"second engine: {t.start_ms}-{t.end_ms} ms, ours {w.start_ms}-{w.end_ms} ms"
                check.flags.append(Spot("second_opinion", w.start_ms, f"{a.key}:{w.word}", detail))
    check.second_opinion = {
        "engine": backend.name, "weak": backend.name.endswith("-perturbed"),
        "ayahs_agreeing": ayahs_ok, "ayahs": total,
        "words_agreeing": words_ok, "words": words_total,
        "file_pass": total == 0 or ayahs_ok / total >= FILE_PASS,
        "placement": placement,
        "rules": {"agree_ms": AGREE_MS, "ayah_pass": AYAH_PASS, "file_pass": FILE_PASS, "placement_ms": PLACEMENT_MS},
    }


# -- soft checks ------------------------------------------------------------------

def _loudness(path: Path):
    import quran_word_align.align as qa
    wave = qa.decode(path)
    return qa.loudness(wave), qa.FRAME


def silence_checks(fr: FileResult, check: FileCheck, cut_points: list[int] | None = None) -> None:
    offset_ms = 0
    if fr.loudness is not None:          # kept from aligning: no need to decode again
        db, frame, offset_ms = fr.loudness
    else:
        try:
            db, frame = _loudness(Path(fr.path))
        except Exception as e:  # no ffmpeg, unreadable audio: the check is skipped, and said so
            check.second_opinion.setdefault("skipped", []).append(f"silence: {e}")
            return
    if not len(db):
        return
    loud = float(sorted(db)[int(len(db) * 0.9)])
    voiced = db > loud - 20.0

    def frames(a_ms, b_ms):
        a_f = int((a_ms + offset_ms) / 1000 / frame)
        return voiced[a_f: max(a_f + 1, int((b_ms + offset_ms) / 1000 / frame))]

    words = [(a.key, w) for a in fr.ayahs for w in a.heard or a.words]
    for s, o in fr.basmala.items():
        words += [(f"{s}:basmala", w) for w in o.words]
    if fr.istiadha:
        words += [("istiadha", w) for w in fr.istiadha.words]
    for d in fr.detection.get("dropped", []):       # surahs left out with --surahs
        words.append((f"{d['surah']}", Word(0, d["start_ms"], d["end_ms"])))
    words.sort(key=lambda kw: kw[1].start_ms)
    if words:
        (k0, w0), (k1, w1) = words[0], max(words, key=lambda kw: kw[1].end_ms)
        lead = float(frames(0, w0.start_ms - 80).sum()) * frame * 1000 if w0.start_ms > EDGE_VOICE_MS else 0.0
        tail = float(voiced[int((w1.end_ms + 80 + offset_ms) / 1000 / frame):].sum()) * frame * 1000
        if lead >= EDGE_VOICE_MS:
            check.flags.append(Spot("speech_in_gap", max(0, w0.start_ms - 1500), k0, f"{round(lead)} ms of voice before the first word"))
        if tail >= EDGE_VOICE_MS:
            check.flags.append(Spot("speech_in_gap", w1.end_ms, f"{k1}:{w1.word}" if w1.word else k1,
                                    f"{round(tail)} ms of voice after the last word"))
    for (k0, w0), (k1, w1) in zip(words, words[1:]):
        gap = w1.start_ms - w0.end_ms
        if gap >= GAP_MS:
            inner = frames(w0.end_ms + 80, w1.start_ms - 80)
            if len(inner) and inner.mean() > 0.3:
                check.flags.append(Spot("speech_in_gap", w0.end_ms, f"{k0}:{w0.word}",
                                        f"voice in the {gap} ms between it and {k1}:{w1.word}"))
    for cp in cut_points or []:
        f = frames(cp - 40, cp + 40)
        if len(f) and f.mean() > 0.5:
            check.flags.append(Spot("cut_on_speech", cp, "", f"ayah cut at {cp} ms lands on voice"))


# In the King Fahd mushaf's marks (what quran_word_align's text uses) a sound that is held is
# written differently from a clear one: an n or m with a ghunnah is doubled or carries no mark
# at all, a tanween with one is "open" (U+08F0..2), and one turned into m has a small m.
MARKS = "\u064b-\u0655\u0670\u06e1\u06e2\u06ed\u08f0-\u08f2"
HELD_MADD = re.compile("[\u0653\u06e4]")
HELD_NASAL = re.compile(f"[\u0646\u0645](?:\u0651|(?![{MARKS}]))|[\u06e2\u06ed\u08f0-\u08f2]")
STOP_MARK = re.compile("[\u06d6-\u06db]")


def beats(text: str, letters: int) -> int:
    """A word's length in letters as recited: a madd marked with a maddah is held for up to six
    counts, and a ghunnah for two. Without this, most madds of a slow recitation look too long."""
    return letters + 5 * len(HELD_MADD.findall(text)) + 2 * len(HELD_NASAL.findall(text))


def word_checks(fr: FileResult, check: FileCheck) -> None:
    from quran_word_align.align import letters
    from .quran import words as quran_words

    texts = quran_words()
    per_letter = []
    rows = []
    for a in fr.ayahs:
        wtext = dict(texts.get((a.surah, a.ayah), []))
        for i, w in enumerate(a.words):
            text = wtext.get(w.word, "")
            n = max(1, len(letters(text)))
            nxt = a.words[i + 1] if i + 1 < len(a.words) else None
            at_pause = nxt is None or nxt.start_ms - w.end_ms >= GAP_MS or STOP_MARK.search(text) is not None
            rows.append((a.key, w, beats(text, n), at_pause))
            if not at_pause:
                per_letter.append((w.end_ms - w.start_ms) / n)
    per_letter.sort()
    usual = per_letter[len(per_letter) // 2] if per_letter else None
    for key, w, n, at_pause in rows:
        length = w.end_ms - w.start_ms
        if length < SHORT_MS:
            check.flags.append(Spot("short_word", w.start_ms, f"{key}:{w.word}", f"{length} ms"))
        elif usual and not at_pause and length > LONG_FACTOR * usual * n:
            check.flags.append(Spot("long_word", w.start_ms, f"{key}:{w.word}",
                                    f"{length} ms, usual for its letters is {round(usual * n)} ms"))
    # The least confident 1% by rank (ties do not pull in more) where they are also unsure in
    # themselves, and anything under the floor.
    lowest = set()
    if len(rows) >= 100:
        ranked = sorted(range(len(rows)), key=lambda i: rows[i][1].confidence)
        lowest = {i for i in ranked[: int(len(rows) * LOWEST_SHARE)] if rows[i][1].confidence < LOWEST_BELOW}
    for i, (key, w, _, _) in enumerate(rows):
        if w.confidence < CONFIDENCE_FLOOR or i in lowest:
            check.flags.append(Spot("low_confidence", w.start_ms, f"{key}:{w.word}", f"confidence {w.confidence:.2f}"))
    for s, o in fr.basmala.items():
        if o.confidence < OPENING_FLOOR:
            check.flags.append(Spot("opening", o.start_ms, f"{s}:basmala", f"confidence {o.confidence:.2f}"))
    if fr.istiadha and fr.istiadha.confidence < OPENING_FLOOR:
        check.flags.append(Spot("opening", fr.istiadha.start_ms, "istiadha", f"confidence {fr.istiadha.confidence:.2f}"))
    for a in fr.ayahs:
        for r in a.repeats:
            if r.confidence < OPENING_FLOOR:
                check.flags.append(Spot("opening", r.start_ms, f"{a.key}:{r.from_word}-{r.to_word}",
                                        f"repeat heard with confidence {r.confidence:.2f}"))


def _dedupe(spots: list[Spot]) -> list[Spot]:
    seen, out = set(), []
    for s in sorted(spots, key=lambda x: x.at_ms):
        k = (s.kind, s.key, s.at_ms)
        if k not in seen:
            seen.add(k)
            out.append(s)
    return out


def make_clips(fr: FileResult, check: FileCheck, clips_dir: Path, progress=None) -> None:
    """A 3-second clip per spot, a few at a time. One that cannot be cut is counted, and the
    spot stays in the list without it."""
    from concurrent.futures import ThreadPoolExecutor

    from .audio import clip, cut_workers
    stem = Path(fr.path).stem
    spots = (check.failures + check.flags)[:MAX_CLIPS]

    def one(spot: Spot) -> str | None:
        name = f"{stem}-{spot.at_ms:08d}-{spot.kind}-{spot.key.replace(':', '_') or 'x'}.mp3"
        try:
            clip(Path(fr.path), clips_dir / stem / name, spot.at_ms)
            return f"{stem}/{name}"
        except Exception:
            return None

    with ThreadPoolExecutor(cut_workers()) as pool:
        try:
            for i, made in enumerate(pool.map(one, spots)):
                if made:
                    check.clips.append(made)
                else:
                    check.clips_failed += 1
                if progress:
                    progress.fraction((i + 1) / len(spots), stage="clips")
        except BaseException:       # the run was stopped: do not cut the rest
            pool.shutdown(wait=False, cancel_futures=True)
            raise


def verify_file(fr: FileResult, second: Backend | None = None, cut_points: list[int] | None = None,
                clips_dir: Path | None = None, progress=None) -> FileCheck:
    check = FileCheck(fr.path)
    hard_checks(fr, check)
    incomplete_flags(fr, check)
    repair_flags(fr, check)
    if progress:
        progress.fraction(0.05, stage="check")
    if second is not None and fr.ayahs:
        second_opinion(fr, second, check, progress.part(0.05, 0.85) if progress else None)
    silence_checks(fr, check, cut_points)
    word_checks(fr, check)
    check.failures = _dedupe(check.failures)
    check.flags = _dedupe(check.flags)
    if clips_dir is not None:
        make_clips(fr, check, clips_dir, progress.part(0.88, 1.0) if progress else None)
    if progress:
        progress.fraction(1.0, stage="check")
    return check
