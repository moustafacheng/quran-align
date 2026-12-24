import numpy as np

from quran_align.result import AyahResult, FileResult, Opening, Word
from quran_align.verify import FileCheck, silence_checks, word_checks


def test_lowest_one_percent_by_rank_not_by_ties():
    words = [Word(i % 4 + 1, i * 400, i * 400 + 300, 0.9) for i in range(200)]
    ayahs = [AyahResult(1, 2, words[i:i + 4], words[i:i + 4], []) for i in range(0, 200, 4)]
    fr = FileResult("x.mp3", "surah", 90_000, ayahs=ayahs)
    check = FileCheck("x.mp3")
    word_checks(fr, check)
    low = [f for f in check.flags if f.kind == "low_confidence"]
    assert len(low) == 2          # 1% of 200, although all 200 share one confidence


def test_basmala_between_surahs_is_not_a_gap():
    frame = 0.04
    db = np.full(300, -80.0)
    db[0:50] = -10        # 113:5 last word, 0-2 s
    db[75:125] = -10      # the Basmala, 3-5 s
    db[150:200] = -10     # 114:1 first word, 6-8 s
    last = Word(5, 0, 2000)
    first = Word(1, 6000, 8000)
    fr = FileResult("x.mp3", "surah", 12_000, ayahs=[AyahResult(113, 5, [last], [last]),
                                                     AyahResult(114, 1, [first], [first])])
    fr.loudness = (db, frame, 0)
    check = FileCheck("x.mp3")
    silence_checks(fr, check)
    assert [f.kind for f in check.flags] == ["speech_in_gap"]      # without the Basmala known, it is voice in a gap
    fr.basmala[114] = Opening("basmala", [Word(1, 3000, 3500), Word(2, 3500, 4000), Word(3, 4000, 4500),
                                          Word(4, 4500, 5000)])
    check = FileCheck("x.mp3")
    silence_checks(fr, check)
    assert check.flags == []


def test_progress_counting_is_per_thread():
    import threading

    import numpy as np
    import quran_word_align.align as qa

    from quran_align.backends.qwa import _count_calls

    lp = np.log(np.full((20, len(qa.VOCAB)), 1 / len(qa.VOCAB), dtype=np.float32))
    counts = {}

    def work(name, n):
        seen = [0]
        with _count_calls(lambda: seen.__setitem__(0, seen[0] + 1)):
            for _ in range(n):
                qa.align(lp, [[1, 2]])
        counts[name] = seen[0]

    threads = [threading.Thread(target=work, args=(f"t{n}", n)) for n in (3, 7)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert counts == {"t3": 3, "t7": 7}


def test_repairs_are_flagged_for_a_listen():
    from quran_align.result import AyahResult, FileResult, Word
    from quran_align.verify import repair_flags

    fr = FileResult("x.mp3", "surah", 10_000, ayahs=[AyahResult(55, 19, [Word(1, 0, 900)]),
                                                    AyahResult(55, 20, [Word(1, 900, 2000)])])
    fr.detection = {"trimmed": [{"key": "55:19", "next": "55:20", "ms": 400}],
                    "moved": [{"key": "55:1", "from_ms": 1440, "to_ms": 5640, "why": "basmala"}]}
    check = FileCheck("x.mp3")
    repair_flags(fr, check)
    assert [(s.kind, s.key) for s in check.flags] == [("repaired", "55:19"), ("repaired", "55:1")]
    assert check.verdict == "review"
