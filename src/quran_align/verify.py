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

second_opinion  a different engine disagrees on a word's start or end by more than
                ``agree_ms`` (80), in an ayah where fewer than ``ayah_pass`` (95%) of
                words agree. Same engine twice proves nothing (no randomness), so the
                default second engine hears lightly altered audio; that is weaker, and
                the report says which engine was used.
speech_in_gap   a pause of 300 ms or more between words that has voice in it (a missed
                word or an unlisted repeat)
cut_on_speech   an ayah cut that lands where the voice is loud
short_word      a word under 60 ms
long_word       a word more than 3x the usual length for its letters (not at a pause)
low_confidence  the file's least confident 1% of words, and any word under 0.3
opening         a Basmala, Isti'adha or repeat heard with confidence under 0.5
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from .backends import Backend
from .quran import word_count
from .result import FileResult, Word

AGREE_MS = 80
AYAH_PASS = 0.95
FILE_PASS = 0.99
GAP_MS = 300
SHORT_MS = 60
LONG_FACTOR = 3.0
CONFIDENCE_FLOOR = 0.3
LOWEST_SHARE = 0.01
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

    @property
    def verdict(self) -> str:
        if self.failures:
            return "failed"
        return "review" if self.flags else "verified"

    def to_dict(self) -> dict:
        return {"path": self.path, "verdict": self.verdict, "failures": [s.to_dict() for s in self.failures],
                "flags": [s.to_dict() for s in self.flags], "second_opinion": self.second_opinion, "clips": self.clips}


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


# -- second opinion ---------------------------------------------------------------

def second_opinion(fr: FileResult, backend: Backend, check: FileCheck, progress=None) -> None:
    from .pipeline import _ayah
    heard = backend.hear(Path(fr.path), progress.part(0.0, 0.8) if progress else None)
    windows = fr.detection.get("windows") or {}
    other: dict[str, list[Word]] = {}
    for s, ws in windows.items():
        margin = 0.0 if fr.layout == "ayah" else 1.0
        raw = backend.align_windows(heard, int(s), [tuple(w) for w in ws], margin=margin,
                                    progress=progress.part(0.8, 1.0) if progress else None)
        for a, words in raw.items():
            other[f"{s}:{a}"] = _ayah(int(s), a, words).words
    ayahs_ok, total, words_ok, words_total = 0, 0, 0, 0
    for a in fr.ayahs:
        theirs = {w.word: w for w in other.get(a.key, [])}
        agree, bad = 0, []
        for w in a.words:
            t = theirs.get(w.word)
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
        "rules": {"agree_ms": AGREE_MS, "ayah_pass": AYAH_PASS, "file_pass": FILE_PASS},
    }


# -- soft checks ------------------------------------------------------------------

def _loudness(path: Path):
    import quran_word_align.align as qa
    wave = qa.decode(path)
    return qa.loudness(wave), qa.FRAME


def silence_checks(fr: FileResult, check: FileCheck, cut_points: list[int] | None = None) -> None:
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
        return voiced[int(a_ms / 1000 / frame): max(int(a_ms / 1000 / frame) + 1, int(b_ms / 1000 / frame))]

    words = sorted(((a.key, w) for a in fr.ayahs for w in a.heard or a.words), key=lambda kw: kw[1].start_ms)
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


def word_checks(fr: FileResult, check: FileCheck) -> None:
    from quran_word_align.align import letters
    from .quran import words as quran_words

    texts = quran_words()
    per_letter = []
    rows = []
    for a in fr.ayahs:
        wtext = dict(texts.get((a.surah, a.ayah), []))
        for i, w in enumerate(a.words):
            n = max(1, len(letters(wtext.get(w.word, ""))))
            nxt = a.words[i + 1] if i + 1 < len(a.words) else None
            at_pause = nxt is None or nxt.start_ms - w.end_ms >= GAP_MS
            rows.append((a.key, w, n, at_pause))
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
                                    f"{length} ms, usual for {n} letters is {round(usual * n)} ms"))
    confs = sorted(w.confidence for _, w, _, _ in rows)
    cutoff = confs[int(len(confs) * LOWEST_SHARE)] if len(confs) >= 100 else -1.0
    for key, w, _, _ in rows:
        if w.confidence < CONFIDENCE_FLOOR or w.confidence <= cutoff:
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


def verify_file(fr: FileResult, second: Backend | None = None, cut_points: list[int] | None = None,
                clips_dir: Path | None = None, progress=None) -> FileCheck:
    check = FileCheck(fr.path)
    hard_checks(fr, check)
    if progress:
        progress.fraction(0.05, stage="check")
    if second is not None and fr.ayahs:
        second_opinion(fr, second, check, progress.part(0.05, 0.85) if progress else None)
    silence_checks(fr, check, cut_points)
    word_checks(fr, check)
    check.failures = _dedupe(check.failures)
    check.flags = _dedupe(check.flags)
    if clips_dir is not None:
        from .audio import clip
        stem = Path(fr.path).stem
        for i, spot in enumerate((check.failures + check.flags)[:MAX_CLIPS]):
            name = f"{stem}-{spot.at_ms:08d}-{spot.kind}-{spot.key.replace(':', '_') or 'x'}.mp3"
            try:
                clip(Path(fr.path), clips_dir / stem / name, spot.at_ms)
                check.clips.append(str(Path(stem) / name))
            except Exception:
                pass
    if progress:
        progress.fraction(1.0, stage="check")
    return check
