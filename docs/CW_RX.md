# CW receive baseline (#20)

`borg.ear.cw.CwDecoder` turns RX audio into Morse characters. The input is PCM16 LE mono at 8 or 16 kHz, the format of the RX chain (#9). It is a small baseline without dependencies, so the pipeline can be tested from end to end. Fldigi stays the reference candidate for real CW decoding (#20, #46).

## How it works
1. **Tone level:** a Goertzel filter at the pitch, every 5 ms over a 10 ms window. Without a given pitch, the strongest of 300–1200 Hz (50 Hz steps) in the first 0.5 s with signal is taken.
2. **Key state:** an adaptive threshold between the noise floor and the peak, with hysteresis. A change only counts once it held for two blocks. The tone must stand at least 14 dB above the noise floor (`min_snr_db`).
3. **Timing:** marks are split into two clusters, dots and dashes. The unit is (dash − dot) / 2, which cancels the constant lengthening of marks by the level window. Speed changes from one transmission to the next are followed. Gaps between characters and between words are also split into two clusters, so Farnsworth spacing works. With only one cluster the standard 5 units apply.
4. **Characters:** the code table of `borg.academy.morse`. A code that is not in it gives `*` with `known: false`, and nothing is guessed.

## Events
```
{"kind": "char", "t", "text", "code", "known", "wpm", "snr_db"}
{"kind": "word_gap", "t"}   {"kind": "pause", "t"}
{"kind": "carrier", "t", "duration_s", "pitch_hz"}
```
Characters are emitted after a pause of `pause_s` (2 s), a carrier or `flush()`, because only then are the unit and the gap clusters well known. A mark of `carrier_s` (1 s) or longer is not a Morse element. It is reported as `carrier`, for example a 1750 Hz tone call, a carrier or a squelch tail, and never turned into characters: a bare tone is not an identification. `snr_db` is the ratio of peak to noise floor in the filter band. It is not a calibrated receiver SNR, and no S-meter value can be derived from it.

## Tested (synthetic audio only)
Tests: `tests/test_ear_cw.py`. They render audio with `academy.morse.tone_pcm16` and decode it again:
- 12, 15, 25 and 35 WPM, pitch 550–800 Hz estimated, at 8 and 16 kHz;
- Farnsworth 18/10;
- frame sizes 5–64 ms give the same text;
- white noise: tone 0.5 FS in σ = 0.25 FS at 8 kHz, about 3 dB SNR over the whole band;
- a 3 s tone at 1750 Hz is a carrier and gives no characters;
- silence and noise alone give no characters;
- an unknown code is marked.

## Not covered
- **Real signals:** fading, QSB, chirp, clicks, hand keying with uneven timing, QRM from neighbouring signals, two stations at once.
- **Real audio:** recordings from the radio (#17/#20 policy) and comparison with Fldigi.
- **Latency:** characters come up to `pause_s` after their transmission.

RX only: no device, no storage, no TX path.
