# Changelog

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
