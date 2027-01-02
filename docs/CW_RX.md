# CW receive baseline (#20)

`borg.ear.cw.CwDecoder` turns RX audio into Morse characters. The input is PCM16 LE mono at 8 or 16 kHz, the format of the RX chain (#9). It is a small baseline without dependencies, so the pipeline can be tested from end to end. Fldigi stays the reference candidate for real CW decoding (#20, #46).

## How it works
1. **Tone level:** a Goertzel filter at the pitch, every 5 ms over a 10 ms window.
   - Without a given pitch, each 0.5 s is searched over 300–1200 Hz in 50 Hz steps. The search stops once one bin is at least 20 times the median of the range, which means a clear tone.
   - Only 10 ms windows that a tone dominates count: the strongest bin stands 20 times above the median, holds at least a quarter of the window's energy and is at least −50 dB re a full-scale sine (`MIN_TONE`), in at least 5 windows. So a squelch crash and a faint whine of the sound card in silence (seen at 1 kHz, about −61 dBFS, on the station's card) do not set the pitch.
   - Noise, speech without a clear tone and silence set no pitch. Nothing is decoded until a tone was found. The 0.5 s before the window that gave the pitch is decoded as well, so a start that was too short to stand out on its own is not lost.
   - Once set, the pitch stays. A second signal on another pitch is not followed.
2. **Key state:** an adaptive threshold between the noise floor and the peak, with hysteresis. A mark also needs the pitch to stand 6 dB above the mean of the bins 200 and 400 Hz to either side, and 3 dB to stay down. So broadband noise such as a squelch tail or static does not key, and marks under 12 ms are dropped as glitches. This costs five Goertzel filters per 5 ms. A change counts once it held for two blocks in a row (10 ms). **Masked start:** when a group closes, the loudest key-up window in the 40 ms before each mark is compared with that mark's tone level and with the group's steady key-up level (the median of its key-up windows, which a short crash does not move). If that window was at least as loud as the tone **and** 10 dB above the steady level (a squelch crash), the start may have been hidden: the mark gives no timing, counts as a dash from 1.3 units on (instead of 2), and its character carries `masked_start: true`. Steady noise, even as loud as the tone, is no jump and marks nothing, so the timing stays adaptive in loud noise; a whine before the first tone is quieter than the tone. If every mark of a group would count as masked, none does. **Uncertain start:** if a group begins within 0.5 s after a key-up window that was at least as loud as the tone and 10 dB above the group's steady level, its first character carries `uncertain_start: true`: whole elements of it may have been under the crash. Live on the station (#176, 11:20) the crash swallowed the whole dash of the leading D and the ID came out as IB0SE; no timing rule can bring such an element back, so it is flagged, not guessed. The RX monitor shows such a text with a leading `?`. On a real repeater ID the crash hid the first 0.08 s of the dash of the leading D, so 0.1 s of it was seen and it was read as S. The tone must stand at least 14 dB above the noise floor (`min_snr_db`).
3. **Timing:**
   - Marks are split into two clusters, dots and dashes. The unit is (dash − dot) / 2, which cancels the constant lengthening of marks by the level window.
   - The unit comes from the current group first and only from earlier groups if the group has no dots and dashes. A change of speed between two transmissions, such as a repeater ID followed by an operator, is followed.
   - Gaps between characters and between words are also split into two clusters, so Farnsworth spacing works. With only one cluster the standard 5 units apply, so a single Farnsworth word comes out letter by letter.
4. **Characters:** the code table of `borg.academy.morse`. A code that is not in it gives `*` with `known: false`, and nothing is guessed.

## Events
```
{"kind": "char", "t", "text", "code", "known", "wpm", "snr_db"}
{"kind": "word_gap", "t"}   {"kind": "pause", "t"}
{"kind": "carrier", "t", "duration_s", "pitch_hz"}
```
Characters are emitted in groups: after a pause of `pause_s` (2 s), a carrier, the next word gap after 600 marks and spaces (the next character gap after 1200), or `flush()`. A group never ends inside a character. A forced close is marked in the `pause` event with `forced: true`; at a gap between characters also `word_gap: false`, and `text_of` adds no space there. Only then are the unit and the gap clusters well known. A mark of `carrier_s` (1 s) or longer on the decoder's pitch is not a Morse element. It is reported as `carrier` and never turned into characters: a bare tone is not an identification.
- Only the decoder's own pitch is watched. A 1750 Hz tone call shows up as a carrier only in a decoder set to 1750 Hz, and the event's `pitch_hz` is that set pitch, not a measurement.
- Telling Morse ID, tone call and carrier apart over several pitches therefore needs one decoder per pitch, or a separate tone detector. Neither is part of this PR.

`snr_db` is the ratio of peak to noise floor in the filter band at the last block with the key down before the group closed. It is given for every character of the group. It is not a calibrated receiver SNR, and no S-meter value can be derived from it.

## Tested (synthetic audio only)
Tests: `tests/test_ear_cw.py`. They render audio with `academy.morse.tone_pcm16` and decode it again:
- 12, 15, 25 and 35 WPM, pitch 550–800 Hz estimated, at 8 and 16 kHz;
- Farnsworth 18/10;
- a crash that hides the whole first dash of DB0SE: IB0SE, with `uncertain_start` on the I only;
- steady noise at about 0 and −3 dB broadband SNR, 12 and 35 WPM: no `masked_start`, speed within 15 %;
- a squelch crash (a clipped thump below the pitch range, 0.3 s) that hides the start of the first dash of DB0SE, with a 1 kHz whine at −61 dBFS in the silence before: DB0SE with `masked_start` on the D, pitch 800 Hz;
- 250 ms of broadband noise after an ID within the same group, a squelch tail after digital silence: no extra character;
- a pitch between the raster steps (625 Hz) in noise of about 3 dB SNR, found because the estimate averages 10 ms windows instead of one coherent 0.5 s window;
- a forced close is marked (`forced`, `word_gap`);
- a change of speed between two transmissions in one decoder, 12 → 35 and 35 → 12 WPM;
- a pitch between the raster steps (625 Hz);
- 1.5 s of noise before the tone does not fix a wrong pitch;
- long traffic without a pause is emitted before `flush()`;
- frame sizes 5–64 ms give the same text;
- white noise: tone 0.5 FS in σ = 0.25 FS at 8 kHz, about 3 dB SNR over the whole band;
- a 3 s tone at 1750 Hz is a carrier and gives no characters;
- silence and noise alone give no characters;
- an unknown code is marked.

## Not covered
- Broadband SNR under about −6 dB in a 10 ms window: the pitch is then not found, even if the tone stands out in its bin, because a tone must hold a quarter of the window's energy to set the pitch (#176).
- A burst of noise (not steady noise) that is as loud as the tone and 10 dB above the steady level just before a mark also marks it `masked_start`; the mark then counts as a dash from 1.3 units on.
- Broadband SNR of 0 to −3 dB (8 kHz): speed is measured and no mark is flagged, but characters go wrong (tested: exact text only at 0 dB and 12 WPM).
- **Real signals:** fading, QSB, chirp, clicks, hand keying with uneven timing, QRM from neighbouring signals, two stations at once.
- **Speech:** the decoder alone does not tell it apart from Morse. Voice energy on the pitch can give characters with `known: true`. `CwDecoder` used on its own still does this. The RX monitor puts a segment class in front (see "Segment class" below).
- **Real audio:** recordings from the radio (#17/#20 policy) and comparison with Fldigi.
- **Latency:** characters come up to `pause_s` after their transmission.
- **Start in the middle of a tone:** the decoder takes that level as its first noise floor and needs some time with the key up before it decodes. Characters at the start may be missing or cut.
- **Endless carrier:** a carrier is reported when it ends. A carrier that never ends is never reported, and the group before it stays open.
- **Time:** `t` must grow with the samples. A jump back or lost frames give wrong durations.

RX only: no device, no storage, no TX path.

## In the RX monitor
`tools/rx_monitor.py --squelch --cw` feeds the frames of each squelch segment into its own decoder, so the pitch is estimated per segment. The input is 16 kHz from the RX chain, taken from a fanout consumer named `cw`. `/status` and the page show the last 5 decoded segments with their text, WPM, pitch and the count of unknown characters, marked as **unconfirmed candidates**. Text and decode events come only from segments that the segment class (below) calls `tonal_keyed`.

Each result also gives `first_char_uncertain` (its first character came right after a crash and may miss elements; the page puts a `?` before the text) and `frames_lost`: frames that the `cw` consumer lost in that segment, so a text with gaps is marked. A burst that the chain drops as too short (`dropped_ids`) gives no candidate. The decoder runs in the RX chain's thread. On the station computer (x86_64, Celeron N3050) it took 0.55 s of CPU for 11.4 s of 16 kHz audio with a tone (load 0.05). Next to the chain's own p99 load of 0.26 from `tools/rx_bench.py` this leaves room. An error in it stops CW only: squelch and segments go on, and `/status` shows it under `cw.error`.

The text stays in memory only. It is not written to the `--log` level log and not stored anywhere, following the #17/#20 policy.

A segment ends when the squelch closes. For CW keyed on an FM carrier, such as a repeater ID, the squelch stays open for the whole ID. For CW keyed by switching the carrier on and off, a gap longer than the squelch hang time (0.5 s) splits the text into two segments.

**Gate.** Decoding a live channel with `--cw` is automatic processing of received signals, and speech segments run through the decoder too; their text is dropped, not shown (segment class). #20 asks for a separate RX/processing release under #30/#17 for that in live operation. This is an operator contract, not a legal requirement. The code is stage A. A station run with `--cw` needs that release, stays in memory only and stores no text or audio.

**Policy gates.** `borg.ear.policy` makes that release machine-checkable, local and deny by default. Each use of received audio has its own gate: `live_processing`, `ram_buffer`, `metadata`, `persistent_audio`, `transcripts`, `export`, `training`, `publication`. A gate is open only if the operator's file (format `borg.rx-policy` v1, see `contracts/rx-policy.v1.example.json`, all closed) opens it with `allow: true` and an `until` time in UTC that has not passed. No file, a malformed file, an unknown gate or field, or a passed end closes everything. `rx_monitor --cw` refuses to start without `--rx-policy FILE` opening `live_processing`, and stops CW (squelch and levels go on) when the gate ends during a run; the reason shows as `cw.error`. The operator's file lives outside the repository; software reads it and never writes or widens it. Only `live_processing` is checked today; the other gates are defined for the uses that come later. The format is `contracts/rx-policy.v1.schema.json`; the module also rejects impossible dates (2026-02-30) and a trailing newline. When CW stops, its fanout consumer is removed, so no audio frames collect in memory for it. **Limit:** the end time is compared with the system clock; a host without a battery clock may start with a clock behind real time, and an ended gate then looks open until time sync. Keep end dates short.

## Segment class
`borg.ear.segclass.classify(pcm_or_samples, rate)` (or `SegmentClassifier` fed frame by frame) looks at one whole squelch segment and returns `Result(kind, features, reason)`. There is no probability, only the class, the measured values and one line saying which rule decided.

| kind | meaning |
|---|---|
| `tonal_keyed` | one narrow tone on a stable frequency, switched on and off: CW on an FM carrier, MCW |
| `carrier` | one narrow tone on a stable frequency without keying: every on-run at least 1 s, e.g. a 1750 Hz tone call (also 3 s on, 2 s off) |
| `voice` | no stable single tone, a spectrum far from flat, level swings and syllable-rate envelope |
| `noise` | no stable tone, flat spectrum, steady level; or silence (nothing above −60 dBFS) |
| `unknown` | everything else, and segments under 0.4 s. When unsure, the answer is `unknown`, not a guess |

How: 16 kHz is filtered and decimated to 8 kHz, then blocks of 32 ms (256 samples, Hann window, FFT, 31.25 Hz bins). Per block it keeps only a few numbers, no audio: level, the strongest bin in 250–2600 Hz, the share of the 200–3400 Hz band energy within one bin of it (**concentration**), whether that peak is a single tone, and the spectral **flatness**. Thresholds are named constants in the module, each with its reason:
- A block is tonal at concentration ≥ 0.45 (`CONC_TONE`) **and** if the peak is one tone, not a harmonic series: the strongest bin more than 3 bins away is either ≥ 20 dB below the peak (`PURE_DB`) or looks like noise, at most 14 dB above the band's median bin (`SIDE_NOISE_DB`). The synthetic voice puts its strongest harmonic above 0.45 often, so concentration alone does not separate it; its other harmonics stand 17–35 dB above the median, white noise about 8 dB.
- The tone frequency is the most common peak bin of the tonal blocks. At least 90 % of them must be within one bin of it (`STABLE_MIN`, **stability**), at least 4 blocks, and at least 15 % of the blocks above −60 dBFS (`TONE_SHARE_MIN`). A stable tone that is rarer gives `unknown` (weak or rare tone), not `noise`.
- On-runs (a gap of one block bridged): at least 3 runs shorter than 1 s (`MIN_ELEMENTS`, `CARRIER_S` as in the decoder) give `tonal_keyed`; otherwise a run of 1 s or more gives `carrier`; otherwise `unknown`.
- Without a stable tone: `voice` needs level depth (p90 − p10 of the blocks above −60 dBFS) ≥ 12 dB, median flatness of the loud blocks ≤ 0.25 and at least 30 % of the envelope modulation (0.5–15 Hz) at 2.5–9 Hz, over at least 1 s. The syllable share is the weakest of the three (a flat modulation spectrum gives about 45 %). `noise` needs depth < 6 dB and flatness ≥ 0.35 (white noise gives about 0.56).

**In the RX monitor.** `rx_monitor --cw` feeds the same frames of each segment to the decoder and to a `SegmentClassifier`. When the segment ends: only a `tonal_keyed` segment gives a CW result (text, decode event) as before, now with `class`. A segment of any other class whose decoder gave characters gives only an entry in `cw.suppressed` (`segment`, `class`, `reason`, `chars`: the count), with no text and no decode event. `cw.last_class` holds the class, reason and features of the last segment, with or without characters. The page shows the last class and the suppressed segments. All of it lives in memory for `/status` only, like the text before; nothing goes into the `--log` level log (#17/#20 policy).

Why after decoding and not before: the class needs the whole segment, but the decoder works as the frames come. Holding the audio of a segment back until its class is known would mean buffering audio in memory (gate `ram_buffer`), which `--cw` never did. So the decoder runs as before and its text is dropped at the end of a non-`tonal_keyed` segment. The cost is the decoder's CPU on voice segments.

Tested (`tests/test_ear_segclass.py`, `tests/test_rx_monitor.py`, synthetic only): Morse from `academy.morse` at 12–35 WPM, 550–800 Hz, 8 and 16 kHz, up to σ = 0.25 FS of white noise (also σ = 0.5 FS at 16 kHz in a run that is no test); Morse with a noise lead and a squelch tail; 1750 Hz for 3 s, 1000 Hz in noise, 3 s on / 2 s off; white noise; a speech-like signal (glottal pulses with F0 jitter and intonation through three formant resonators under a syllable envelope with pauses, F0 95–240 Hz, also monotone); white noise amplitude-modulated at 4 Hz (`unknown`); 0.2 s → `unknown`; silence → `noise`. In the monitor, the speech-like segment gave 6 characters from the decoder, now dropped and counted. Morse in σ = 0.5 FS at 8 kHz (about −3 dB broadband SNR) gives `unknown` (a stable but rare tone), so its text is dropped; at that SNR the decoder's characters go wrong anyway (see Not covered).

**Limits.**
- Thresholds are calibrated on synthetic signals only. Real FM audio of the K1 (de-emphasis, hiss, limiter, CTCSS, squelch crash, real voices, music, data bursts) has not been checked; there is no measurement or recording behind any number above.
- A segment with Morse **and** voice (an ID right after a voice transmission, inside one squelch opening) is not `tonal_keyed`, and its CW text is dropped. So is an ID that follows a tone call in the same segment on another frequency.
- Two tones at once (a second station, a CTCSS tone leaking near 250 Hz, a DTMF pair) and keyed tones that drift (chirp, QSB deeper than the key-up level) can give `unknown`.
- Real voice with a steady pitch (humming, singing, a whistle) can look like a tone; the synthetic monotone voice did not, but that is no proof.
- CPU: about 0.04 s per second of 16 kHz audio on the development machine; not yet measured on the station computer.
- Stage A (ADR-0016). No gate changes: live use with `--cw` still needs the `live_processing` release.

## RX decode event
`borg.ear.events.cw_event` turns the events of one segment into one RX decode event v1 (`contracts/rx-decode-event.v1.schema.json`, ADR-0018). Its status is always `candidate`, and radio, channel, frequency and mode stay `null` unless a named configuration gives them. `rx_monitor --cw` adds one to each result as `cw.decoded[].event`, in memory only and never in the level log; decoder times there run from the segment start.

## Repeater id match
`borg.ear.ident.match(event, expected, expected_source)` compares one RX decode event with the repeater ids of a profile (`expected_from_profile("contracts/station/repeaters.v1.json")`). It returns evidence, not a decision:

| state | when |
|---|---|
| `observed` | the text holds an expected id exactly, every character known |
| `candidate` | after an uncertain start, the first word is a suffix of at least 3 characters (B0SE for DB0SE) or its first character lost leading elements (IB0SE: D `-..` read as I `..`), both seen live on 2026-12-28; or the id with exactly one unknown character |
| `conflict` | a callsign-like word (letters and digits, at least one digit, also with a / part; not a report such as 5NN) that fits none |
| `unknown` | nothing callsign-like |

`confirmed` is never set by code; only the operator confirms (#31). The result reports the word that was read (`observed_token`), never the expected id in its place, and the frequency plays no part. Other callsign-like words of the event, also with a / part (DL1ABC/P), are always listed in `other_tokens`, so a candidate never hides a second station. Words with an unknown character that fit no expected id (DL*ABC) are listed in `uncertain_words`, not judged. Only the first word gets the uncertain-start allowance; a later group after a crash does not (limit).

**To the logbook (#31).** `borg.logbook.repeater_heard.entry_from_match(match)` makes at most one unsaved `rx_event` with source `cw`, kept apart from SWL entries of other stations and from QSOs. Only `observed` sets `repeater_id` and path `repeater`; a `candidate` or `conflict` is an `rx_event` without `repeater_id`, with the word read and the reason in the note; `unknown` gives no entry. Nothing is operator-confirmed, there is no confidence value, and a receive frequency is taken only from a named configuration the caller gives (`rx_mhz_source`), never from the repeater profile; never a transmit frequency. Other callsign-like words are named in the note, not logged as SWL. `record(logbook, match)` writes the one entry, once per decode event (the entry id comes from the event id); nothing records automatically. Limit: entries written before this rule (#188) have random ids, so recording such an event again adds a second entry.

**Over time.** `borg.ear.ident_history.summarize(matches)` reads a series of such results and gives per expected id:
- **Counts:** how many distinct events were `observed` and `candidate` (by basis), with first and last `utc_start`.
- **`support`:** a rank, not a probability: `repeated` (observed in two or more events), `single`, `partial` (candidates only, two or more), `weak` (one candidate), `none`. No number is given, because nothing is calibrated.

Conflicting callsign-like words are listed with their counts. They do not cancel an observation, because a station may name another call on the channel. `unknown` events are only counted. The same event id twice counts once; one event id with two different results is refused. It sets no `confirmed`, writes nothing to the logbook and uses no frequency. The two live readings of 30.12. (`IB0SE`, `B0SE`) give `partial`, not `observed`.

## CW to and from WAV files
`tools/cw_wav.py encode "CQ DE DB0XX" out.wav --wpm 20 [--effective-wpm 12] [--pitch 700] [--rate 16000] [--level 0.5] [--ramp-ms 5]` writes text as an ITU Morse tone (raised-cosine edges, PARIS timing, optional Farnsworth spacing) into a mono PCM16 WAV file. `tools/cw_wav.py decode in.wav [--json]` reads one back with the BORG decoder; the text is a candidate. Together they are the first acceptance of CW encoding from #20: a roundtrip through a real file, tested for 12 to 30 WPM, Farnsworth, 550 to 800 Hz and 8 and 16 kHz.

Files only: the tool opens no audio device and has no PTT, VOX, CAT or keying path. It refuses paths under `/dev`, `/proc` and `/sys` (also through a symlink), anything that is not a regular file, and names not ending in `.wav`. Files are opened without following a final symlink (`O_NOFOLLOW`) and checked on the open handle; `encode` always creates a new file and replaces an existing one only with `--force`, atomically (temporary file, then rename); without `--force` the file is put in place with a hard link that fails if anything exists, so nothing is ever overwritten; `decode` refuses files over 32 MiB and reports a broken WAV with exit code 2. The tone is audible Morse on audio, as sent on FM (MCW); it is not A1A keyed HF CW, which needs a separate keying interface on a suitable radio and its own technical and legal acceptance (#5/#17/#30). Stage A. Comparison with Fldigi is still open.

## Offline benchmark
`tools/cw_bench.py` measures the decoder on synthetic audio, for the DB0SE scenario of #20 (false alarm rate, character and callsign error rate, latency). It opens no device and plays, stores or transmits nothing. Stage A (ADR-0016).

```
python3 tools/cw_bench.py                 # default sweep, text table
python3 tools/cw_bench.py --json          # the same as JSON
python3 tools/cw_bench.py --quick         # tiny sweep, as used by the tests
python3 tools/cw_bench.py --snr=-6,0,10 --wpm 15,25 --text "CQ DE Q1ABC K" --trials 5 --fa-seconds 60
```

- **Sweep:** for each SNR × WPM point a Morse tone from `borg.academy.morse` (PARIS timing, 700 Hz, amplitude 0.1 FS, 8 kHz by default) plus white Gaussian noise goes through `CwDecoder` in 20 ms frames, the pitch estimated as in the RX monitor (`--known-pitch` gives it). SNR is tone power over noise power in 2500 Hz; all SNR points of one speed and trial share one noise realisation, only scaled.
- **Per point:** `cer` (`morse.char_error_rate`); `call_ok`, the share of trials in which every callsign of the reference text came out as an unambiguous candidate of `borg.ear.callsign.candidates`; `extra_calls`, other callsign candidates (misreadings that look like a callsign); `latency_s`, stream time from the end of the last mark to the frame that returned the last character (mostly `pause_s`; `null` if nothing came before `flush()`); `rtf`, processing time over audio duration on this machine.
- **False alarms:** white noise, a 1750 Hz tone call (3 s on, 2 s off) and a speech-like signal (pulse train with jittered F0 through three formant resonators, syllables and pauses), each decoded with the pitch estimated and with the decoder set to 700 Hz (the tone call also at 1750 Hz). Reported per minute: characters, known characters, callsign candidates, carrier events.
- **Determinism:** fixed seeds (`--seed`); the same arguments give the same numbers except `rtf`.
- Reference texts use the Q prefix (`Q1ABC`, `Q1TEST`), never real callsigns.

**Limits.** Synthetic only: an ideal tone with exact timing in white noise. No fading, QSB, QRM, chirp, hand keying, AGC, FM or receiver filter. The speech-like signal is not speech. A few seconds of audio per point give coarse rates; use `--trials` and `--fa-seconds` for more. The numbers describe this decoder on this test signal and are no substitute for real recordings from the radio or a comparison with Fldigi; they are not a physical acceptance.
