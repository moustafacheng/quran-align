# Changelog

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
