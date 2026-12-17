"""Turning words *as heard* into one segment per word plus a list of repeats.

A reciter who stops and goes back to re-read words (for the meaning) is heard reading
some words twice. A QUL-based player needs word numbers that only go up inside
``segments``, so:

* the reading that goes on into new words (the last one) stays in ``segments``;
* each earlier, interrupted reading becomes a ``Repeat``.

``inline`` keeps the words as heard instead, as QUL's own files do.
"""

from __future__ import annotations

from .result import Repeat, Word


def split_repeats(surah: int, ayah: int, heard: list[Word]) -> tuple[list[Word], list[Repeat]]:
    """(one Word per word number, ascending; the interrupted readings as Repeats)."""
    current: dict[int, Word] = {}
    order: list[int] = []
    repeats: list[Repeat] = []
    for w in heard:
        if w.word in current:
            # Back to a word already heard: what was read from it onward was interrupted.
            moved = [i for i in order if i >= w.word]
            repeats.append(Repeat(surah, ayah, moved[0], moved[-1], [current.pop(i) for i in moved]))
            order = [i for i in order if i < w.word]
        current[w.word] = w
        order.append(w.word)
    # A re-reading that stopped short of where the first reading got to: the words it did
    # not reach come back from the latest repeat that has them.
    for rep in reversed(repeats):
        for rw in list(rep.words):
            if rw.word not in current:
                current[rw.word] = rw
                rep.words.remove(rw)
    repeats = [r for r in repeats if r.words]
    for r in repeats:
        r.from_word, r.to_word = r.words[0].word, r.words[-1].word
    words = [current[i] for i in sorted(current)]
    return words, sorted(repeats, key=lambda r: r.start_ms)


def has_backward_jump(segments: list[list]) -> bool:
    idx = [int(s[0]) for s in segments]
    return any(b < a for a, b in zip(idx, idx[1:]))
