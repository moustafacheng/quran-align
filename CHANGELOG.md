# Changelog

## Unreleased: fixes from the second review

Timings (files done before are aligned again with `--resume`):

- Fixed: a Basmala taken for ayah 1 (55:1), and an ayah's last word running into the next
  ayah, are repaired and flagged `repaired` (#3).
- Fixed: an Isti'adha was only heard when a Basmala followed it, so never before al-Fatiha,
  at-Tawbah or a recording that begins inside a surah. One the model loses among what follows
  it is now heard on its own, and one taken for an earlier reading of the ayah's first words is
  told from it.
- Fixed: a recording of one ayah whose name does not say which was not found; of several
  guesses the one with the most words won, not the one heard best.
- Fixed: a file named for the wrong surah or ayah was given timings for the wrong text. It now
  fails and says what it sounds like.
- Fixed: `--surah` and `--from-ayah` relabelled files whose names say what they are.
- Fixed: `--surahs` with `--cut` put the audio of the surahs left out into the files beside them.
- Fixed: the length of a variable-bitrate mp3 without a header could be more than double.

Batches:

- Ctrl-C and SIGTERM stop a run at once, also with `--jobs`, and still write what is done.
  Before, every file in the queue was finished first.
- A worker process that dies, a file that disappears, a check, cut or format that fails: each
  costs only itself. Before, any of them could end a run with no output, or replace good
  timings with an error.
- `--audio-url` and custom formats are checked before the first file, not after the last.
- `--resume` does only the cut or the check that is missing, aligns again what an older
  version timed otherwise, and makes cuts again whose files are gone.
- A surah spread over several files keeps its fullest part, with a warning that names the
  ayahs left out. Files moved or renamed since no longer compete with their new records.
- Entries this tool wrote to `data.json` or `surah-data.json` and no longer has are removed.
- `--files-from`; an empty folder and `--surahs 5-2` are errors; `align --verify` exits 1 when a
  file fails the check; `verify` goes on past a file that moved.

Self-check:

- "Verified" was out of reach for any file of 100 words or more, as the least confident 1% was
  always flagged; only words that are also unsure in themselves are now. A madd or ghunnah is
  no longer a word that is too long, and a repair of up to 80 ms is not flagged.
- New: a surah that begins late or stops early (`incomplete`), and voice before the first word
  or after the last.
- A third of the memory for the second engine's copy of the audio; clips and cuts are made a
  few at a time, with progress.

Formats:

- Subtitles are also written for ayahs with their own file when a batch has surah recordings
  too, and an ayah's cue starts with its first reading.
- `audio_url` is escaped in a web address; a custom format cannot write outside the output folder.
- `file_done` carries what `detected` said, also for skipped files, and `problems`.

## Unreleased: fixes from the first self-review

- Cutting surah recordings into per-ayah mp3s is now opt-in (`--cut`); by default only
  JSON is written. `--output auto` (default) picks `data.json` and/or `surah-data.json`
  from what the inputs are. A warning says when per-ayah output was asked for from uncut
  surah recordings.
- Fixed: an ayah whose first reading was repeated from word 1 was cut after that reading
  (its start now counts every reading).
- Fixed: `compare` compared the start of a grouped reference segment (Sudais) with the
  wrong word; only its end is compared now. Ayahs with QUL's suspected one-word-late
  pattern are left out of the numbers, and repeats are counted (found, missed, extra).
- The model is loaded once before the first file; a missing model stops the run at once.
- `--surahs` skips files by name before any work; a file in which nothing could be placed
  is a failure, not an empty success.
- Basmala detection hears up to 120 s before ayah 1 (was 25 s), for slow recitations.
- Two input files giving the same ayah: the one aligned last is kept, with a warning.
- Faster: cuts and review clips seek instead of decoding from the start (about 8x faster
  near the end of a 1-hour file, still sample-exact); each file's record is written once
  and `report.json` once per run; `--jobs N` aligns N files at once; model threads default
  from the CPU count; verify reuses the loudness measured while aligning.
- Verify: the second engine now finds the ayahs itself too (`ayah_placement` flags); the
  default perturbed engine shifts audio by 1.02 s (off the model's piece and frame grids);
  a Basmala between surahs is not "speech in a gap"; the lowest 1% of confidence is by rank.
- `--resume` aligns again when settings changed. `file_done` events list the files written.
- quran-word-align pinned to 0.4.0. Progress counting is thread-safe. Custom spec strings
  can only read plain fields.

## 0.1.0 (unreleased)

First version.

- `align`: per-ayah, per-surah and multi-surah recordings, in batches; surah and start
  found from the audio when the file name does not say.
- QUL word numbering (15:7 and 37:130 patched to QUL's split).
- Basmala and Isti'adha detected per file and typed separately.
- Repeats kept out of `segments`, in an optional `repeats` field (`--repeats inline` for QUL-style).
- Formats: `qul`, `qul-surah`, `srt`, `vtt`, `json`, custom YAML specs; `export` from `report.json`.
- Surah recordings cut into exact per-ayah mp3s.
- `--verify`: hard checks, second opinion, silence, word length and confidence flags, review clips.
- `--progress jsonl` events for GUIs; `--resume`.
- `validate`, `compare`, `benchmark` for QUL-shaped files.
