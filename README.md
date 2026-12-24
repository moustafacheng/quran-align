# quran-align

Word-level timestamps for Quran recitations, made offline on your own computer.

Give it a reciter's mp3s (one per ayah, or whole surahs) and it writes the exact time
every word is recited, in the **QUL (Tarteel) `data.json` format** that Quran players
already read, or in another format you pick or define. The Quran's text never changes, so
this is *forced alignment*: the model only has to decide **when** each known word was said.

```sh
quran-align align ./alaa-aqel/ --out ./alaa-aqel-timings
```

```jsonc
// out/data.json (example values)
"112:1": {"surah_number": 112, "ayah_number": 1, "audio_url": "audio/112001.mp3", "duration": 4.71,
          "segments": [[1, 0, 380], [2, 380, 1020], [3, 1020, 1690], [4, 1690, 4520]]}
```

> **Status: alpha (0.1).** The pipeline, formats, checks and tests are in place. Accuracy
> against QUL's reference timings has **not been measured yet**; see [Accuracy](#accuracy).

## What it does

- **Per-ayah or per-surah audio, in batches.** Drop in a folder. Files named `002255.mp3`
  are ayahs, `002000.mp3` a Basmala on its own, `002.mp3` a surah. Any other name: the
  surah and starting ayah are found from the audio. One file may hold part of a surah or
  several surahs in a row.
- **QUL word numbering.** Word numbers match QUL's `qpc-hafs-word-by-word.json` (the list
  QUL-based players render), so `wordIndex` always means the same word on screen. Segments never
  point at the ayah-number glyph and only go forward.
- **JSON only, by default.** Per-ayah files give a per-ayah `data.json` for an app's ayah
  player; surah recordings give one timeline per surah (videos, or a player that seeks).
  With `--cut`, surah recordings are also cut into exact per-ayah mp3s, so they get
  per-ayah `data.json` entries too.
- **Basmala and Isti'adha** are detected in every file, kept when present, and always
  typed as `basmala` / `istiadha`, never as an ayah.
- **Repeats.** A reciter who goes back to re-read words for the meaning is followed. The
  reading that goes on stays in `segments`; earlier readings go in an optional `repeats`
  field that old players ignore.
- **Output formats:** `qul` (default), `qul-surah`, `srt`, `vtt`, `json`, or your own shape
  from a short YAML spec. Change format later without aligning again (`export`).
- **Self-check** (optional): hard checks, a second opinion, silence and confidence checks,
  and 3-second review clips for anything doubtful.
- **For GUIs:** one JSON progress event per line, with early "chips" (layout, surah,
  Basmala) and a fraction that never goes backwards.
- **Offline.** The 19 MB model is downloaded once; after that no network is used and
  nothing leaves your computer.

## Install

Needs Python 3.10+ and [ffmpeg](https://ffmpeg.org) (`brew install ffmpeg` on macOS).

```sh
pip install git+https://github.com/moustafacheng/quran-align
quran-align model --download        # once: fetches the model and checks its SHA-256
```

The model goes to `~/Library/Application Support/quran-align/models` on macOS
(`~/.local/share/quran-align/models` elsewhere). Set `QURAN_ALIGN_MODEL_FILE` to use a
copy you already have, for example one bundled inside an app, or `QURAN_ALIGN_HOME` to
move the whole folder.

## Use

```sh
# a folder of per-ayah files (001001.mp3 ...) -> out/data.json
quran-align align ./ayahs/ --out ./out

# whole-surah recordings -> one timeline per surah in out/surah-data.json
quran-align align ./surahs/ --out ./out

# ... and also cut them into per-ayah mp3s (out/audio/) with a per-ayah out/data.json
quran-align align ./surahs/ --out ./out --cut --output both

# a big batch, 4 files at a time
quran-align align ./ayahs/ --out ./out --jobs 4

# where the audio will be hosted, for audio_url
quran-align align ./ayahs/ --out ./out --audio-url "https://cdn.example.com/aqel/{file}"

# subtitles for a video, one cue per word
quran-align align 067.mp3 --out ./out --output surah --format srt,vtt --cues word

# check every file after converting, with review clips
quran-align align ./surahs/ --out ./out --verify --clips

# stopped halfway? carry on
quran-align align ./surahs/ --out ./out --resume

# a different format later, from what is already aligned
quran-align export ./out --format examples/compact.yaml
```

Useful options of `align`:

| Option | What it does |
|---|---|
| `--out DIR` | output folder (required) |
| `--output auto\|ayah\|surah\|both` | which formats by default: `auto` writes `data.json` for per-ayah files and `surah-data.json` for surah recordings |
| `--format LIST` | `qul`, `qul-surah`, `srt`, `vtt`, `json`, or a `.yaml` spec (overrides `--output`) |
| `--files-from FILE` | read more inputs from a file, one path per line (`-`: stdin), for more files than a command line holds |
| `--surah N`, `--from-ayah N` | what a file is, when its name does not say (`--from-ayah`: also where a surah recording begins) |
| `--layout auto\|ayah\|surah\|basmala` | override what the name says; `--surah` then wins over the name too |
| `--surahs 1,2,78-114` | keep only these surahs |
| `--repeats separate\|inline` | repeats in their own field (default), or inline as QUL's own files |
| `--audio-url TEMPLATE` | `{file}`, `{stem}`, `{path}`, `{surah}`, `{ayah}`; names are escaped in a web address |
| `--cut` | cut surah recordings into per-ayah mp3s (`OUT/audio/SSSAAA.mp3`); off by default |
| `--cut-to DIR` | where those mp3s go (default `OUT/audio`); implies `--cut` |
| `--jobs N` | files aligned at once, in separate processes (default 1) |
| `--verify`, `--clips`, `--second-engine` | the self-check |
| `--progress text\|jsonl\|none` | human lines on stderr (default) or JSON events on stdout |
| `--resume` | skip what an earlier run into `OUT` did: files aligned with the same settings (and by a version that times them the same), doing only the cut or check that is missing |

A file that is clearly not what its name says (`067.mp3` holding surah 36) fails and says what
it sounds like, instead of getting timings for the wrong text.

Ctrl-C (or SIGTERM) stops a run at once: the files being worked on are dropped, and the
formats are written from those already done. The exit status is 0 when all went well, 1 when a
file, a cut, a check or a format failed (also when `--verify` found a file **failed**), 2 when
the run could not start, and 130 when it was stopped.

## Output

Each input file gets a record in `OUT/.quran-align/` as soon as it is done: everything
found (layout, surah, words with confidence, Basmala, repeats, cuts, verify results).
Every format is written from these records when the run ends, also when it is stopped
part way, which is how `export` and `--resume` work. `report.json` is a short summary
per file (status, layout, ayahs, verdict, error), with warnings such as an ayah that two
input files both gave (the file aligned last is kept), a surah spread over several files (juz
recordings: a timeline follows one audio file, so it holds only the fullest part; add `--cut`
for every ayah), or per-ayah output asked for from surah recordings that were not cut.

A run that fails never leaves less than there was: a file's earlier timings are kept, with the
error beside them (`last_error`), and a format that cannot be written does not stop the others.

### `qul` → `data.json` (default)

An object keyed `"surah:ayah"`, as in QUL's per-ayah files:

| Field | |
|---|---|
| `surah_number`, `ayah_number` | numbers |
| `audio_url` | the ayah's own mp3 (`--audio-url`, else its path relative to the output folder); for surah recordings this needs `--cut` |
| `duration` | seconds |
| `segments` | `[[word, start_ms, end_ms], ...]`, times from the start of that ayah's file, one per word, word numbers 1-based and only going up |

Optional fields, ignored by players that do not know them:

```json
"basmala":  {"start_ms": 120, "end_ms": 4980, "segments": [[1, 120, 610], [2, 610, 1450], ...]},
"istiadha": {"start_ms": 0, "end_ms": ..., "segments": [...]},
"repeats":  [{"from": "2:61:12", "to": "2:61:15", "start_ms": 21400, "end_ms": 23950,
              "segments": [[12, 21400, 22010], ...]}]
```

`basmala` appears only on ayah 1, and `istiadha` on the first ayah of a recording (whichever
ayah that is), when heard in its file. Word times stay measured from the start of the file, so a player that ignores `basmala` still highlights
the right words. A Basmala given as its own file (`002000.mp3`) is attached to `2:1` with
its own `audio_url`. An existing `data.json` in the output folder is updated, not replaced:
only entries this tool wrote itself, and no longer has timings for, are removed.

### `qul-surah` → `surah-data.json`

One timeline per surah, times from the start of the surah file, keyed by surah number.
The top-level fields mirror QUL's surah-by-surah audio files:

```json
"67": {"surah_number": 67, "audio_url": "067.mp3", "duration": 512.3,
       "istiadha": {...}, "basmala": {...},
       "ayahs": {"1": {"start_ms": 5210, "end_ms": 11800, "segments": [[1, 5210, 5600], ...]}, ...}}
```

### `srt`, `vtt`, `json`

`subtitles/SSS.srt|vtt` for a surah recording and `subtitles/SSSAAA.srt|vtt` for an ayah with
its own file, one cue per ayah (or per word with `--cues word`); WebVTT ayah cues
carry a timestamp before each word for karaoke-style highlighting. `json` writes
`timings.json` with everything, per-word confidence and words as heard included.

### Your own format

A short YAML spec describes any JSON shape. [`examples/compact.yaml`](examples/compact.yaml):

```yaml
name: compact
scope: ayah                 # ayah: one item per ayah file; surah: one per surah timeline
file: compact.json          # or "{surah:03}.json" for one file per surah
container: object           # object (keyed by `key`), list, or single
key: "{surah}:{ayah}"
item: {s: $surah, a: $ayah, url: $audio_url, ms: $duration_ms, w: $segments}
word: [$word, $start_ms, $end_ms]
```

`$field` is replaced by a value; `"{field:03}"` formats one into text. The fields are listed
in [`formats/custom.py`](src/quran_align/formats/custom.py). For shapes a spec cannot express,
a Python writer can be registered under the `quran_align.formats` entry point.

## Repeats

Some reciters stop and go back to re-read words so the meaning stays whole. A player
highlights by word number, which must only go up, so:

- the reading that **goes on** into new words stays in `segments`;
- each earlier, interrupted reading becomes an entry in `repeats` (`from`/`to` are word
  locations `surah:ayah:word`, with its own segments).

`--repeats inline` writes words as heard instead (word numbers going back), as QUL's own
files do, which is useful to compare with them. Repeats that reach back into the previous
ayah are not detected yet.

## Self-check (`--verify`)

The first run is always the output; the check only accepts it or points to the few seconds
worth listening to. Each file is marked **verified**, **review** or **failed** in
`verify.json` (and in `report.json`).

| Check | Rule |
|---|---|
| order | word numbers and times only go forward; ayahs do not overlap (hard) |
| coverage | one segment per word, never the glyph, no ayah missing (hard) |
| bounds | every time inside the audio (hard) |
| incomplete | a file named as a whole surah begins with its first ayah and ends with its last |
| ayah placement | the second engine, finding the ayahs itself, starts each within 500 ms of ours |
| second opinion | another engine agrees within 80 ms on ≥ 95% of an ayah's words; file passes at ≥ 99% of ayahs |
| speech in gap | a pause of 300 ms+ between words has voice in it (a Basmala is not a gap), or 1 s+ of voice is left before the first word or after the last |
| cut on speech | an ayah cut lands on voice |
| word length | under 60 ms, or over 3× the usual for its letters, a madd or ghunnah counted for as long as it is held |
| confidence | any word under 0.3, and under 0.4 among the least confident 1% |
| openings, repeats | Basmala, Isti'adha or repeat heard with confidence under 0.5 |
| repaired | something the aligner fixed itself, below, by more than 80 ms, so it gets a listen |

Two mistakes the model makes are repaired while aligning, and each repair is flagged:

* **An ayah's last word running into the next ayah.** Where a reciter joins two ayahs, the
  end of the last word (where the voice stops) can land up to a few hundred ms after the
  next ayah's first letter. That ayah is ended where the next begins. Only a tail of up to
  1 s is repaired; a whole word inside the next ayah is a real misplacement and still fails
  **order**.
* **A Basmala taken for ayah 1.** 55:1 (ٱلرَّحۡمَٰنُ) is also the Basmala's third word, so
  ayah 1 can be placed on the Basmala. When no Basmala is found before ayah 1, the opening is
  heard again as Basmala then ayah 1, and ayah 1 is moved after a Basmala heard clearly
  there.

Running the same model twice gives the same answer, so the second opinion has to come
from somewhere else. Until a second engine is added, the default `qwa-perturbed` runs the
same model on altered audio: shifted by 1.02 s, so every 6-second piece the model hears
starts halfway between the first run's and off its 40 ms frame grid, 2 dB quieter, with
faint noise. It catches fragile timings but is a weaker check than a different model, and
`verify.json` says so (`"weak": true`). Verifying hears each file a second time, so it
roughly doubles the time a file takes.
`--clips` cuts a 3-second mp3 around each spot into `review/`.

## For GUIs: progress events

`--progress jsonl` prints one JSON object per line on stdout (nothing else goes there):

```json
{"event": "run_start", "t": 0.0, "total": 12, "phases": ["align", "verify"], "out": "./out"}
{"event": "file_start", "t": 0.01, "file": "067.mp3", "index": 0, "total": 12}
{"event": "detected", "t": 0.02, "file": "067.mp3", "index": 0, "layout": "surah", "surahs": [67], "first_ayah": 1, "basmala": null, "istiadha": null, "preliminary": true}
{"event": "progress", "t": 3.4, "file": "067.mp3", "index": 0, "phase": "align", "stage": "hear", "fraction": 0.31}
{"event": "detected", "t": 9.8, "file": "067.mp3", "index": 0, "layout": "surah", "surahs": [67], "first_ayah": 1, "basmala": true, "istiadha": false, "preliminary": false}
{"event": "progress", "t": 10.2, "file": "067.mp3", "index": 0, "phase": "align", "stage": "align", "ayah": "67:4", "fraction": 0.8}
{"event": "file_done", "t": 14.0, "file": "067.mp3", "index": 0, "status": "ok", "ayahs": 30, "layout": "surah", "surahs": [67], "first_ayah": 1, "basmala": true, "istiadha": false, "verdict": "review", "flags": 3, "failures": 0, "outputs": ["./out/.quran-align/files/3f2a….json"]}
{"event": "run_done", "t": 80.2, "ok": 12, "failed": 0, "skipped": 0, "outputs": ["./out/data.json", "..."]}
```

`fraction` never goes down within a file and phase. The full list is in
[`progress.py`](src/quran_align/progress.py).

## Checking any data.json

```sh
quran-align validate data.json            # ours or QUL's: glyph index, backward jumps, bounds ...
quran-align compare ours.json qul.json    # per-word start/end error (median, p95, share within 40/80/120 ms)
                                          # and how many of QUL's repeat ayahs were found
quran-align benchmark ./afasy-ayahs/ --reference qul/afasy/data.json --out ./bench
```

`validate` on four of QUL's reciters finds, for example, 41
(Afasy), 106 (Maher) and 55 (Shuraim) ayahs whose word numbers go back (inline repeats),
and about 360 ayahs per Tarteel reciter whose last segment points at the ayah-number glyph.

## Library

```python
from quran_align import align_file, run, RunOptions

result = align_file("002255.mp3")
for ayah in result.ayahs:
    print(ayah.key, [w.segment() for w in ayah.words], ayah.repeats)

run(["./surahs/"], RunOptions(out_dir="./out", output="both", cut=True, verify=True),
    listener=lambda event: print(event))
```

## How it works

1. The model hears the file once: letter probabilities every 40 ms (the slow part).
2. For a surah recording the ayahs are found by following the text a window at a time;
   each ayah is then aligned in its window with a few words of its neighbours as context.
3. A CTC Viterbi path through the ayah's letters gives each word's start and end. The path
   may go back to an earlier word (at a penalty), which is how repeats are followed. A word
   before a pause ends where the voice stops.
4. What comes before the first ayah is heard on its own against the Isti'adha and Basmala, or
   the Isti'adha alone where no Basmala belongs (al-Fatiha, at-Tawbah, a start inside a surah).
5. Words as heard are split into segments plus repeats. With `--cut`, surah recordings
   are cut in the middle of the silence between ayahs and re-encoded, so each file starts
   exactly at its stored offset (seeking is fast and sample-exact).

The engine is [quran-word-align](https://github.com/voltarostudio/quran-word-align) (MIT)
with [Abdou/quran-asr-tiny](https://huggingface.co/Abdou/quran-asr-tiny) (MIT, 16M
parameters, 19 MB int8 ONNX, runs on CPU), behind a small `Backend` interface so other
engines can be added (`quran_align.backends` entry point). Models with non-commercial
licences are not used.

## Accuracy

Not measured yet. The plan is to compare against QUL's word timings for four reciters
(Afasy, Maher, Shuraim and Sudais: 24,944 ayahs, minus those QUL's own files fail `validate` on):

- word start and end: median error under 40 ms, 95th percentile under 120 ms (targets, to agree on)
- ayah cuts in surah mode: every cut inside the silence between ayahs
- repeats: every QUL repeat ayah found, no false repeats on a hand-checked sample

The tests run the real alignment code on synthetic recordings (exact letter timings laid
down by hand), so they check the pipeline, not the model.

## Text and numbering

The text is the King Fahd Complex's Hafs mushaf as bundled with quran-word-align. Its word
split matches QUL's `qpc-hafs-word-by-word.json` letter for letter in 6,234 of the 6,236
ayahs; 15:7 and 37:130 are patched to QUL's split ([`quran.py`](src/quran_align/quran.py)).
QUL's own files are not included. Only Hafs is supported for now.

## Development

```sh
pip install -e ".[test]"
pytest
```

Set `QUL_DATA` to a folder of QUL's files to also check the word numbering and `validate`
against them. The tests look for `quran/text/qpc-hafs-word-by-word.json` and
`quran/audio-url-and-segments/<reciter>/data.json` under it, and skip those checks when
`QUL_DATA` is not set.

## Licence

MIT. See [LICENSE](LICENSE).
