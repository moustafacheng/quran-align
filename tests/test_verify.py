import numpy as np

from quran_align.quran import word_count
from quran_align.result import AyahResult, FileResult, Opening, Word
from quran_align.verify import FileCheck, incomplete_flags, silence_checks, word_checks


def surah_1_words(confidence):
    words = [Word(i % 4 + 1, i * 400, i * 400 + 300, confidence(i)) for i in range(200)]
    ayahs = [AyahResult(1, 2, words[i:i + 4], words[i:i + 4], []) for i in range(0, 200, 4)]
    check = FileCheck("x.mp3")
    word_checks(FileResult("x.mp3", "surah", 90_000, ayahs=ayahs), check)
    return [f for f in check.flags if f.kind == "low_confidence"]


def test_a_clear_recording_has_no_low_confidence_words():
    # every recording has a lowest 1%: that alone used to make "verified" impossible from 100 words on
    assert surah_1_words(lambda i: 1.0) == []
    assert surah_1_words(lambda i: 0.55 if i < 5 else 0.9) == []


def test_lowest_one_percent_by_rank_not_by_ties():
    assert len(surah_1_words(lambda i: 0.35)) == 2      # 1% of 200, although all 200 share one confidence
    assert len(surah_1_words(lambda i: 0.2 if i < 7 else 0.9)) == 7     # under the floor: all of them


def test_words_held_by_tajweed_are_not_too_long():
    from quran_align.quran import words
    from quran_align.verify import beats

    def held(surah, ayah, word):
        return beats(dict(words()[(surah, ayah)])[word], 0)

    assert held(78, 14, 4) == 7         # مَآءࣰ: a madd of up to six counts, and an open tanween
    assert held(55, 39, 6) == 4         # إِنسࣱ: a hidden n (no mark), and an open tanween
    assert held(78, 5, 1) == 2          # ثُمَّ
    assert held(1, 7, 3) == 0           # أَنۡعَمۡتَ: n and m said clearly
    assert held(1, 2, 1) == 0           # ٱلۡحَمۡدُ


def whole_surah(name, ayahs, **kw):
    out, t = [], 0
    for a in ayahs:
        words = []
        for w in range(1, word_count(67, a) + 1):
            words.append(Word(w, t, t + 300, 0.9))
            t += 300
        out.append(AyahResult(67, a, words, words))
        t += 500
    return FileResult(name, "surah", t + 1000, out, **kw)


def flags(fr):
    check = FileCheck(fr.path)
    incomplete_flags(fr, check)
    return [(f.key, f.detail) for f in check.flags]


def test_a_surah_cut_short_is_not_verified():
    assert flags(whole_surah("067.mp3", range(1, 31))) == []
    assert flags(whole_surah("067.mp3", range(1, 5))) == [("67:4", "ends at ayah 4 of 30")]
    assert flags(whole_surah("067.mp3", range(3, 31))) == [("67:3", "begins at ayah 3, not 1")]
    # a part, and known to be one
    assert flags(whole_surah("lesson.mp3", range(1, 5))) == []
    assert flags(whole_surah("067.mp3", range(3, 31), detection={"begins_at": 3})) == []


def test_voice_outside_the_words_is_flagged():
    fr = whole_surah("067.mp3", range(1, 3))
    frames = int(fr.duration_ms / 40)
    db = np.full(frames + 250, -80.0)
    for a in fr.ayahs:
        db[a.start_ms // 40:a.end_ms // 40] = -10
    fr.loudness = (db, 0.04, 0)
    check = FileCheck("067.mp3")
    silence_checks(fr, check)
    assert check.flags == []
    db[frames + 50:frames + 150] = -10          # 4 s of voice after the last word
    check = FileCheck("067.mp3")
    silence_checks(fr, check)
    assert [f.kind for f in check.flags] == ["speech_in_gap"] and "after the last word" in check.flags[0].detail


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

    fr.detection = {"trimmed": [{"key": "55:19", "next": "55:20", "ms": 40}]}      # one frame: nothing to hear
    check = FileCheck("x.mp3")
    repair_flags(fr, check)
    assert check.verdict == "verified"
