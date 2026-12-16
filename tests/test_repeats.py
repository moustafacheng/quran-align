from quran_align.repeats import has_backward_jump, split_repeats
from quran_align.result import Word


def heard(*rows):
    return [Word(w, s, e, 0.9) for w, s, e in rows]


def test_no_repeat():
    words, reps = split_repeats(2, 1, heard((1, 0, 100), (2, 100, 200)))
    assert [w.word for w in words] == [1, 2] and reps == []


def test_reread_keeps_the_reading_that_goes_on():
    # 1 2 3 | back to 2: 2 3 4
    words, reps = split_repeats(2, 61, heard((1, 0, 100), (2, 100, 200), (3, 200, 300),
                                             (2, 500, 600), (3, 600, 700), (4, 700, 800)))
    assert [w.segment() for w in words] == [[1, 0, 100], [2, 500, 600], [3, 600, 700], [4, 700, 800]]
    assert len(reps) == 1
    r = reps[0]
    assert (r.from_word, r.to_word, r.start_ms, r.end_ms) == (2, 3, 100, 300)


def test_two_repeats():
    words, reps = split_repeats(2, 150, heard((1, 0, 1), (2, 1, 2), (1, 3, 4), (2, 4, 5), (3, 5, 6),
                                              (3, 7, 8), (4, 8, 9)))
    assert [w.word for w in words] == [1, 2, 3, 4]
    assert [(r.from_word, r.to_word) for r in reps] == [(1, 2), (3, 3)]


def test_reread_that_stops_short_keeps_every_word():
    # 1 2 3 4 | back to 2: 2 3 (end of ayah)
    words, reps = split_repeats(2, 1, heard((1, 0, 1), (2, 1, 2), (3, 2, 3), (4, 3, 4), (2, 5, 6), (3, 6, 7)))
    assert [w.word for w in words] == [1, 2, 3, 4]
    assert [(r.from_word, r.to_word) for r in reps] == [(2, 3)]


def test_backward_jump():
    assert has_backward_jump([[1, 0, 1], [3, 1, 2], [2, 2, 3]])
    assert not has_backward_jump([[1, 0, 1], [4, 1, 2]])
