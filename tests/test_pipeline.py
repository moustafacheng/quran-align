"""The pipeline on synthetic recordings, through quran-word-align's real alignment code."""

import pytest
from conftest import basmala_words, needs_ffmpeg, quran_words, synthetic_recording

from quran_align import align_file
from quran_align.backends.qwa import QwaBackend
from quran_align.cutting import cut_points
from quran_align.pipeline import FileOptions, what_it_is
from quran_align.pipeline import align_file as align
from quran_align.result import Word

ISTIADHA = [(i + 1, t) for i, t in enumerate("أَعُوذُ بِٱللَّهِ مِنَ ٱلشَّيۡطَٰنِ ٱلرَّجِيمِ".split())]
TOLERANCE_MS = 120


def ayahs(surah, numbers, repeat=None):
    return [("ayah", surah, a, quran_words(surah, a), repeat.get(a) if repeat else None) for a in numbers]


def close(result_words, truth, kind="ayah"):
    want = {(t[1], t[2], t[3]): (t[4], t[5]) for t in truth if t[0] == kind}
    for key, (s, e) in result_words.items():
        ws, we = want[key]
        assert abs(s - ws) <= TOLERANCE_MS, (key, s, ws)
    return True


@needs_ffmpeg
def test_surah_with_istiadha_basmala_and_repeat(tmp_path, synthetic_model):
    parts = [("istiadha", 0, 0, ISTIADHA, None), ("basmala", 112, 0, basmala_words(), None)] + \
        ayahs(112, range(1, 5), {3: 2})
    syn = synthetic_model.add(synthetic_recording(tmp_path / "112.wav", parts))
    events = []
    fr = align_file(syn.path, listener=events.append)
    assert fr.layout == "surah"
    assert [a.key for a in fr.ayahs] == ["112:1", "112:2", "112:3", "112:4"]
    for a in fr.ayahs:
        assert [w.word for w in a.words] == list(range(1, len(quran_words(112, a.ayah)) + 1))
    # the reading that went on is kept; the first reading of words 2-4 of 112:3 is a repeat
    rep = fr.ayahs[2].repeats
    assert [(r.from_word, r.to_word) for r in rep] == [(2, 4)]
    later = {(112, 3, w.word): (w.start_ms, w.end_ms) for w in fr.ayahs[2].words if w.word >= 2}
    close(later, syn.truth, "repeat")
    assert 112 in fr.basmala and fr.basmala[112].kind == "basmala"
    assert fr.istiadha is not None and len(fr.istiadha.words) == 5
    assert fr.basmala[112].end_ms <= fr.ayahs[0].start_ms
    close({(112, 0, w.word): (w.start_ms, w.end_ms) for w in fr.basmala[112].words}, syn.truth, "basmala")
    detected = [e for e in events if e["event"] == "detected"]
    assert detected[0]["preliminary"] and detected[-1]["basmala"] is True and detected[-1]["istiadha"] is True
    fractions = [e["fraction"] for e in events if e["event"] == "progress"]
    assert fractions == sorted(fractions) and fractions[-1] == 1.0


@needs_ffmpeg
def test_surah_without_basmala(tmp_path, synthetic_model):
    syn = synthetic_model.add(synthetic_recording(tmp_path / "113.wav", ayahs(113, range(1, 6))))
    fr = align_file(syn.path)
    assert [a.ayah for a in fr.ayahs] == [1, 2, 3, 4, 5]
    assert fr.basmala == {} and fr.istiadha is None


@needs_ffmpeg
def test_fatiha_basmala_is_ayah_one(tmp_path, synthetic_model):
    syn = synthetic_model.add(synthetic_recording(tmp_path / "001.wav", ayahs(1, range(1, 8))))
    fr = align_file(syn.path)
    assert [a.ayah for a in fr.ayahs] == list(range(1, 8))
    assert fr.basmala == {}


@needs_ffmpeg
def test_ayah_file_with_basmala(tmp_path, synthetic_model):
    parts = [("basmala", 112, 0, basmala_words(), None)] + ayahs(112, [1])
    syn = synthetic_model.add(synthetic_recording(tmp_path / "112001.wav", parts))
    fr = align_file(syn.path)
    assert fr.layout == "ayah" and [a.key for a in fr.ayahs] == ["112:1"]
    assert 112 in fr.basmala
    close({(112, 1, w.word): (w.start_ms, w.end_ms) for w in fr.ayahs[0].words}, syn.truth)


@needs_ffmpeg
def test_ayah_file_with_repeat(tmp_path, synthetic_model):
    syn = synthetic_model.add(synthetic_recording(tmp_path / "112003.wav", ayahs(112, [3], {3: 1})))
    fr = align_file(syn.path)
    a = fr.ayahs[0]
    assert [w.word for w in a.words] == [1, 2, 3, 4]
    assert [(r.from_word, r.to_word) for r in a.repeats] == [(1, 4)]
    assert [w.word for w in a.heard] == [1, 2, 3, 4, 1, 2, 3, 4]


@needs_ffmpeg
def test_basmala_file(tmp_path, synthetic_model):
    syn = synthetic_model.add(synthetic_recording(tmp_path / "112000.wav", [("basmala", 112, 0, basmala_words(), None)]))
    fr = align_file(syn.path)
    assert fr.layout == "basmala" and fr.ayahs == [] and 112 in fr.basmala


@needs_ffmpeg
def test_unknown_name_is_located(tmp_path, synthetic_model):
    syn = synthetic_model.add(synthetic_recording(tmp_path / "recitation.wav", ayahs(36, range(1, 13))))
    fr = align_file(syn.path)
    assert fr.surahs == [36]
    assert fr.detection["located"].startswith("36:")
    assert [a.ayah for a in fr.ayahs] == list(range(1, 13))


@needs_ffmpeg
def test_two_surahs_in_one_file(tmp_path, synthetic_model):
    parts = ayahs(113, range(1, 6)) + [("basmala", 114, 0, basmala_words(), None)] + ayahs(114, range(1, 7))
    syn = synthetic_model.add(synthetic_recording(tmp_path / "113.wav", parts))
    fr = align_file(syn.path)
    assert fr.surahs == [113, 114]
    assert len(fr.ayahs_of(114)) == 6
    assert 114 in fr.basmala and 113 not in fr.basmala
    assert fr.basmala[114].end_ms <= fr.ayahs_of(114)[0].start_ms


@needs_ffmpeg
def test_ayah_one_that_is_a_basmala_word(tmp_path, synthetic_model):
    # 55:1 is ٱلرَّحۡمَٰنُ, the Basmala's third word: ayah 1 must come after the whole Basmala.
    parts = [("basmala", 55, 0, basmala_words(), None)] + ayahs(55, range(1, 6))
    syn = synthetic_model.add(synthetic_recording(tmp_path / "055.wav", parts))
    fr = align_file(syn.path)
    assert [a.ayah for a in fr.ayahs] == [1, 2, 3, 4, 5]
    assert 55 in fr.basmala and len(fr.basmala[55].words) == 4
    assert fr.basmala[55].end_ms <= fr.ayahs[0].start_ms
    close({(55, a.ayah, w.word): (w.start_ms, w.end_ms) for a in fr.ayahs for w in a.words}, syn.truth)


def test_trim_overlaps_ends_an_ayah_where_the_next_begins():
    from quran_align.pipeline import trim_overlaps
    from quran_align.result import AyahResult, Word

    def ayah(n, words):
        ws = [Word(i + 1, s, e) for i, (s, e) in enumerate(words)]
        return AyahResult(55, n, ws, list(ws))

    a19 = ayah(19, [(101040, 101680), (101680, 103000), (103000, 106000)])
    a20 = ayah(20, [(105600, 106760), (106760, 110480)])
    assert trim_overlaps([a19, a20]) == [{"key": "55:19", "next": "55:20", "ms": 400}]
    assert a19.end_ms == 105600 and a19.words[-1].start_ms == 103000

    # a whole word inside the next ayah is a misplacement, not a tail: left for verify
    b1 = ayah(1, [(0, 1000), (1500, 2500)])
    b2 = ayah(2, [(1200, 3000)])
    assert trim_overlaps([b1, b2]) == []
    # more than the limit is left too
    c1 = ayah(1, [(0, 5000)])
    c2 = ayah(2, [(3000, 6000)])
    assert trim_overlaps([c1, c2]) == [] and c1.end_ms == 5000


ISTI = ("istiadha", 0, 0, ISTIADHA, None)


@needs_ffmpeg
@pytest.mark.parametrize("name,surah,numbers", [
    ("001.wav", 1, range(1, 8)),          # its Basmala is ayah 1
    ("009.wav", 9, range(1, 4)),          # it has none
    ("055.wav", 55, range(1, 5)),         # said without one
    ("002255.wav", 2, [255]),             # a recording of one ayah inside a surah
])
def test_istiadha_without_a_basmala(tmp_path, synthetic_model, name, surah, numbers):
    syn = synthetic_model.add(synthetic_recording(tmp_path / name, [ISTI] + ayahs(surah, numbers)))
    fr = align_file(syn.path)
    assert fr.istiadha is not None and [w.word for w in fr.istiadha.words] == [1, 2, 3, 4, 5]
    assert fr.istiadha.end_ms <= fr.ayahs[0].start_ms and fr.basmala == {}
    close({(0, 0, w.word): (w.start_ms, w.end_ms) for w in fr.istiadha.words}, syn.truth, "istiadha")
    close({(a.surah, a.ayah, w.word): (w.start_ms, w.end_ms) for a in fr.ayahs for w in a.words}, syn.truth)


@needs_ffmpeg
def test_no_istiadha_where_there_is_none(tmp_path, synthetic_model):
    # something else is said first: ayah 1:2 before the file's 2:255
    syn = synthetic_model.add(synthetic_recording(tmp_path / "002255.wav", ayahs(1, [2]) + ayahs(2, [255])))
    assert align_file(syn.path).istiadha is None


@needs_ffmpeg
@pytest.mark.parametrize("name,surah,numbers,sounds_like", [
    ("113.wav", 112, range(1, 5), "112:1"), ("067.wav", 36, range(1, 13), "36:1"), ("002255.wav", 36, [12], "36:12")])
def test_a_misnamed_file_fails_and_says_what_it_is(tmp_path, synthetic_model, name, surah, numbers, sounds_like):
    syn = synthetic_model.add(synthetic_recording(tmp_path / name, ayahs(surah, numbers)))
    with pytest.raises(ValueError, match=f"sounds like {sounds_like};"):
        align_file(syn.path)


@needs_ffmpeg
def test_a_part_named_as_the_whole_is_not_misnamed(tmp_path, synthetic_model):
    syn = synthetic_model.add(synthetic_recording(tmp_path / "067.wav", ayahs(67, range(1, 4))))
    assert [a.ayah for a in align_file(syn.path).ayahs] == [1, 2, 3]


@needs_ffmpeg
def test_surahs_left_out_do_not_end_up_in_the_cuts(tmp_path, synthetic_model):
    parts = ayahs(112, range(1, 5)) + [("basmala", 113, 0, basmala_words(), None)] + ayahs(113, range(1, 6)) \
        + [("basmala", 114, 0, basmala_words(), None)] + ayahs(114, range(1, 7))
    syn = synthetic_model.add(synthetic_recording(tmp_path / "112.wav", parts))
    at = {(t[0], t[1], t[2], t[3]): t for t in syn.truth}
    end_112, begin_113 = max(t[5] for t in syn.truth if t[1] == 112), at[("basmala", 113, 0, 1)][4]
    end_113, begin_114 = max(t[5] for t in syn.truth if t[1:3] == (113, 5)), at[("basmala", 114, 0, 1)][4]

    fr = align(syn.path, QwaBackend(), FileOptions(surahs=[113]))
    assert fr.surahs == [113] and 113 in fr.basmala and fr.istiadha is None
    points = cut_points(fr)
    assert points[0][0] == "113:1" and end_112 - 100 <= points[0][1] <= begin_113
    assert points[-1][0] == "113:5" and end_113 - 100 <= points[-1][2] <= begin_114

    fr = align(syn.path, QwaBackend(), FileOptions(surahs=[112, 114]))
    points = {p[0]: p for p in cut_points(fr)}
    assert points["112:4"][2] <= begin_113 and points["114:1"][1] >= end_113 - 100 and points["114:6"][2] is None


@needs_ffmpeg
def test_length_is_what_was_decoded(tmp_path, synthetic_model, monkeypatch):
    import quran_align.pipeline as pipeline
    syn = synthetic_model.add(synthetic_recording(tmp_path / "113.wav", ayahs(113, range(1, 6))))
    true = pipeline.duration_ms(syn.path)
    monkeypatch.setattr(pipeline, "duration_ms", lambda p: true * 2)       # ffprobe on a VBR mp3 with no header
    assert abs(align_file(syn.path).duration_ms - true) <= 40


def test_options_fill_in_what_a_name_does_not_say():
    from quran_align.audio import name_hint
    named, unnamed = name_hint("002007.mp3"), name_hint("lesson.mp3")
    assert what_it_is(named, FileOptions(surah=3, first_ayah=5)) == ("ayah", 2, 7)      # a folder is not relabelled
    assert what_it_is(unnamed, FileOptions(layout="ayah", surah=3, first_ayah=5)) == ("ayah", 3, 5)
    assert what_it_is(name_hint("01.mp3"), FileOptions(layout="surah", surah=2))[:2] == ("surah", 2)


@needs_ffmpeg
@pytest.mark.parametrize("surah,ayah", [(36, 12), (2, 255), (67, 3)])
def test_one_unnamed_ayah_is_found(tmp_path, synthetic_model, surah, ayah):
    syn = synthetic_model.add(synthetic_recording(tmp_path / "clip.wav", ayahs(surah, [ayah])))
    fr = align_file(syn.path)
    assert fr.layout == "ayah" and [a.key for a in fr.ayahs] == [f"{surah}:{ayah}"]
    close({(surah, ayah, w.word): (w.start_ms, w.end_ms) for w in fr.ayahs[0].words}, syn.truth)


@needs_ffmpeg
def test_an_unnamed_ayah_is_the_one_heard_best_not_the_longest(tmp_path, synthetic_model, monkeypatch):
    syn = synthetic_model.add(synthetic_recording(tmp_path / "clip.wav", ayahs(36, [12])))
    monkeypatch.setattr(QwaBackend, "locate", lambda self, heard, top=3: [(2, 282, 0.9), (36, 12, 0.8)])
    assert [a.key for a in align_file(syn.path).ayahs] == ["36:12"]


@needs_ffmpeg
def test_istiadha_heard_as_an_earlier_reading_of_the_ayah(tmp_path, synthetic_model, monkeypatch):
    # The aligner may stretch the ayah's first words over the Isti'adha, as a reading before a repeat.
    syn = synthetic_model.add(synthetic_recording(tmp_path / "002255.wav", [ISTI] + ayahs(2, [255])))
    real = QwaBackend.align_windows

    def lead_in(self, *a, **k):
        raw = real(self, *a, **k)
        spoken = [t for t in syn.truth if t[0] == "istiadha"]
        lead = [Word(i, t[4], t[5], 0.3) for i, t in enumerate(spoken[:3], 1)]
        return {n: lead + ws for n, ws in raw.items()}
    monkeypatch.setattr(QwaBackend, "align_windows", lead_in)
    fr = align_file(syn.path)
    assert fr.istiadha is not None and fr.ayahs[0].repeats == []
    close({(0, 0, w.word): (w.start_ms, w.end_ms) for w in fr.istiadha.words}, syn.truth, "istiadha")


@needs_ffmpeg
def test_a_real_repeat_is_not_an_istiadha(tmp_path, synthetic_model):
    parts = [("ayah", 2, 255, quran_words(2, 255)[:4], None)] + ayahs(2, [255])
    fr = align_file(synthetic_model.add(synthetic_recording(tmp_path / "002255.wav", parts)).path)
    assert fr.istiadha is None and [(r.from_word, r.to_word) for r in fr.ayahs[0].repeats] == [(1, 4)]
