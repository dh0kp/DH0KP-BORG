# Synthetic ASR output fixtures (#277, ADR-0021 step 3)

The JSON files in this folder were composed for `tests/test_ear_asr.py`. They are **synthetic**: no ASR engine produced them, no audio exists for them, and nothing in them comes from a real reception. whisper.cpp and Vosk were not run to make them. Their structure follows the field names that whisper.cpp writes with `--output-json` / `--output-json-full` (`transcription[].offsets` in milliseconds, `tokens[].text`, `tokens[].p`, control tokens such as `[_BEG_]`) and that a Vosk recogniser returns from `Result()` with and without `SetWords(True)` (`result[].word`, `start`, `end`, `conf`; `text`). Whether real output of the pinned versions matches is checked in ADR-0021 step 4, when the engines run on synthetic audio in the hosted CI. Words, times and confidences are invented.

They contain only invented callsigns (`Q1ABC`, `Q2XYZ`, `Q3ABC`, `Q4KLM`, `N0CALL`); Q prefixes are not ITU prefixes. No personal data. Like all tests, they are licensed under GPL-3.0-or-later (see `LICENSING.md`); JSON has no comment syntax, so they carry no SPDX line.

| File | Covers |
|---|---|
| `whisper-cpp-full.json` | `--output-json-full`: two segments, word pieces joined from tokens (`Que`+`bec`), control tokens dropped, punctuation token attached, German digit and report words |
| `whisper-cpp-plain.json` | `--output-json`: the same segments without tokens, so words without time or confidence |
| `vosk-words.json` | a final result with `SetWords(True)`: word times and confidences |
| `vosk-text.json` | a final result with text only |
