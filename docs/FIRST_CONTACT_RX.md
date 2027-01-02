# FIRST CONTACT, receive chain (#30)

Status: **simulation only.** `src/borg/station/` and the logbook CLI `python3 -m borg.logbook`, tests in `tests/test_station_rx.py`.
No radio, no sound card and no ESP32 were connected. Nothing was received over the air and nothing was transmitted. A green test run is no physical acceptance.

## Chain
```
PCM16 frames (borg.audio Packet or bytes, simulated)
  -> ActivityDetector   energy in dBFS, squelch with hysteresis, minimum duration, hang time
  -> Segment            start/end UTC, peak and mean level, confidence
  -> RxCapture          one logbook rx_event per segment, frequency/mode/path from the active profile
  -> Logbook (#31)      rx_event only; SWL and QSO entries stay manual / operator actions
manual fallback: python3 -m borg.logbook --db PATH add-rx | add-swl | list | export-adif
```

| File | Role |
|------|------|
| `station/profiles.py` | versioned radio and repeater profiles, RX/TX planning check |
| `station/path.py` | path categories `direct` / `repeater` / `internet-linked`, mapped onto `borg.logbook.Path` |
| `station/rx.py` | `ActivityDetector`, `Segment`, `ActiveChannel`, `RxCapture` |
| `logbook/__main__.py` | manual CLI for `rx_event` and `swl` |
| `contracts/station/repeaters.v1.json` | repeater profiles (contract `borg.station.repeaters`, version 1) |

## Rules
- **R1** Repeater profiles are data with frequencies in whole Hz. `shift_hz` is stored in the contract and must equal `input_hz - output_hz`. A mismatch (value or sign) rejects the file.
- **R2** `status` is `unverified` or `operator-verified`. `operator-verified` needs `verified_on` (ISO date) and `verified_by`. `unverified` must not carry either. `plan(profile, "tx")` refuses an unverified profile. RX planning (listening on the output frequency) is allowed.
- **R3** A TX plan is information, not permission. Keying stays with the local guard (#5, docs/GUARD.md) and the release gates (#17). Nothing in `borg.station` sends a 1750 Hz tone call or CTCSS, so nothing opens a repeater. `tone_access` is `null`, `"1750"` or `"ctcss:<Hz>"` and is only shown to the operator.
- **R4** Path categories: `direct`, `repeater`, `internet-linked`. They map 1:1 onto the logbook values `direct`, `repeater`, `network-linked`. The logbook was not changed. `unknown` maps to no category and is not guessed. `direct_rf_distance_km` returns a distance only for `direct`. For a repeater, internet-linked or unknown path it returns `None`, so an internet contact is never reported as direct RF reach.
- **R5** `RxCapture` writes only `rx_event`. It never sets a callsign, own callsign or locator, and never writes `swl`, `qso_candidate` or `qso`. Energy above squelch says nothing about who transmitted.
- **R6** Frequency, mode, path and repeater ID come from the active channel (`ActiveChannel.from_repeater`, which goes through RX planning). Band follows from the frequency (logbook rule). `source` is `rx-capture-sim` for a simulated radio profile, `rx-capture` otherwise. `extra` carries the radio profile, detector version and levels.
- **R7** Dedupe: the entry ID is a UUIDv5 over source, RX frequency, path, repeater and the start/end time in whole seconds (the logbook stores whole seconds). Capturing the same segment again is skipped. The logbook's `find_duplicate` (call/band/mode/minute) is not used here, because it would merge different segments within the same minute. The CLI uses it for manual entries (`--allow-duplicate` overrides).
- **R8** Times come from an injected UTC clock, read once at the first frame. Afterwards they follow the sample count. A naive datetime is refused.
- **R9** The CLI adds only `rx_event` and `swl`. `add-rx` with `--call` is refused (use `add-swl`). There is no command that creates or confirms a QSO. `confirm_qso()` stays a separate operator action (docs/LOGBOOK.md). `export-adif` writes SWL and confirmed QSOs only, as before.

## Activity detection
- Level: RMS in dBFS relative to 32768 over a sliding window of `window_frames` frames (default 5, i.e. 100 ms at 20 ms frames). A full-scale square wave is 0 dBFS, a full-scale sine about −3 dBFS. Digital silence is reported as −120 dBFS.
- Squelch: open at `open_dbfs` (default −35), stay open while the level is at least `close_dbfs` (default −42). `close_dbfs < open_dbfs` is enforced (hysteresis).
- Hang time: gaps below `close_dbfs` up to `hang_s` (default 0.3 s) are bridged. The segment ends at the last frame above `close_dbfs`, not at the end of the hang time.
- Minimum duration: segments shorter than `min_duration_s` (default 0.3 s) are dropped.
- Resolution: start and end are frame-accurate, but the energy window smears the end by up to `window_frames − 1` frames.
- Confidence: `c = clamp((mean_dbfs − close_dbfs) / confidence_span_db, 0, 1)` with `confidence_span_db` = 20 dB. `mean_dbfs` is the energy mean over the active frames of the segment. 0 means at the closing threshold, 1 means 20 dB or more above it. It measures how clearly the energy exceeds the squelch. It says nothing about speech, a station or the repeater.
- Default thresholds are placeholders, not measured values. Real values depend on the radio's audio level at K1 and the ADC (#23, #9) and need bench evidence.

## DB0SE planning values
`contracts/station/repeaters.v1.json` holds exactly one entry, DB0SE, with the planning values from the issue: output 438.950 MHz (our RX), input 431.350 MHz (our TX), shift −7.600 MHz, FM. These values are **unverified**. `status` is `unverified`, and `tone_access` is `null` with the note "to be verified with current repeater data; no automatic opening". Before any real use the operator verifies current repeater data, operating state, permitted parameters and access (1750 Hz tone call or CTCSS). Only then may the profile be set to `operator-verified`, with date and name. Even then TX needs the #5/#17 gates.

## Radio profile
`uv5r-class-sim` is simulated. It assumes only the K1 audio/PTT interface named in the issue and manual frequency setting on the radio. No CAT is assumed. It claims nothing about a real device's ranges, power or behaviour.

## Limits
- No hardware, no real audio input, no reception over the air. No transmission, no PTT, no access tone, no repeater opening.
- Simulation ≠ acceptance. Thresholds, hang time and minimum duration are unmeasured.
- Energy detection only: no CTCSS decoding, no speech/carrier discrimination, no repeater-ID or callsign recognition (ASR stays on the core, #20).
- Real RX depends on #23 (Baofeng/ESP32 interface), and TX tests on #5/#17 releases. The SWL step needs an operator who identifies the station and enters it with `add-swl`.

## RX over IP, end to end (simulation)

`borg.station.pipeline.run_rx_over_ip(source, n_frames, logbook, channel, start_utc, link=…)` runs the whole receive chain in virtual time:

1. RX audio of the simulated radio (`ScriptedRxAudio`, synthetic 1 kHz tone or silence).
2. `borg.audio` packets over loopback UDP through a simulated link: delay, jitter, loss, reordering and duplicates.
3. Jitter buffer.
4. `ActivityDetector`.
5. One `rx_event` per segment, written by `RxCapture`.

What the tests show (`tests/test_rx_over_ip.py`):
- **One over, one entry:** one over gives exactly one entry, also on a link with 5 % loss, jitter and reordering.
- **Two overs:** give two entries. An over that is still running when the stream ends is logged too.
- **A dead link creates nothing:** no phantom entry, both at 100 % loss and at 50 % loss on silence. Lost frames are concealed with silence, and silence is not activity.
- **No duplicates on a rerun:** running the same stream again adds nothing.

Receive only. Nothing in the chain keys PTT, sends audio towards the radio or opens a repeater. The real receive path (node audio interface, #22/#23) is not part of this and has no bench evidence.

## Callsign candidates from a transcript (`borg.ear`, #20)

`borg.ear.candidates(transcript)` is the text side of voice recognition. It takes a transcript, as a string or as words with confidences, and finds callsigns spoken as:
- ICAO/NATO spelling words, including the common ASR variants (`alpha`, `juliet`, `xray`, `whisky`);
- English, ICAO or German digit words (`niner`, `zwo`);
- bare letters, or whole tokens (`DL1ABC`);
- `stroke`/`slash`/`portable`/`mobile`.

Rules:
- **Never guessed.** A run of spoken symbols is read as callsigns and digit fillers (a report or a serial number) that together cover it, and no letter is ever left out. If exactly one such reading exists, its callsigns are certain. Otherwise the candidate is `ambiguous`: it lists every reading in `alternatives`, its `call` is `None`, and its confidence is divided between the readings. Some cases:
  - `five nine Delta Lima one …` → `9DL1ABC` or `DL1ABC`;
  - `Nine Alfa one Alfa Alfa` → `9A1AA` or `A1AA`, because a leading digit could also be a number. A callsign that begins with a digit is therefore always ambiguous when it is spoken digit by digit;
  - two callsigns without a word between them → `DL1ABC DL2XYZ` or `DL1ABCD L2XYZ`;
  - a letter that fits no callsign (`Mike Nine Alfa one Alfa Alfa`) → the readings that leave the fewest letters out, always ambiguous, with the confidence halved.
- **Bounded.** A run of more than 48 spoken symbols with no other word or punctuation in it gives no candidate, and so does a run with more than 256 readings: an incomplete list of readings would itself be a guess. Where letters have to be left out, the 256 are counted before keeping only the readings that leave the fewest out, which errs on the side of no candidate. Such runs come from ASR repetitions, and leaving them out keeps the time bounded and avoids exceptions. Word indices count the words after splitting the transcript, including list items, at spaces.
- **Punctuation ends a run.** The English words `I` and `a` at the edge of a run may be words. The run is read with and without them. If the letter fits no reading, it is dropped; if both readings work, both are listed (`… Charlie I copy` → `DL1ABC` or `DL1ABCI`). With edge words at both ends, all four combinations are read. Different readings of one run are merged into one ambiguous candidate spanning the run, with one alternative per reading of the whole run (an ambiguous part shown as `(a | b)`). If only a reading that keeps the edge word gives a callsign (`I four Kilo Lima Mike` → `I4KLM`), it is ambiguous too, because the word may be just a word. A written `/` as its own word counts like `stroke`. The 48-symbol limit applies to the run including its edge words. Spelling them (`India`, `Alfa`) avoids this.
- **Shape only.** The check is an ITU-like shape, never licence or country. Whole tokens with that shape that are not callsigns (`B2B`, `P2P`, `H2O`) are found as candidates too.
- **Confidence is a ranking aid.** It is the lowest word confidence times a factor for how the callsign was spoken (spelling word 1.0, token 0.9, bare letter 0.7). It is not a calibrated probability.
- **Writes nothing.** The module imports only `re`, `dataclasses`, `__future__` and the academy spelling tables, and a test checks that. Whether a candidate becomes an SWL or QSO entry is the operator's decision (#31).

Limits:
- No ASR and no audio: the transcript has to come from somewhere else.
- Tested on synthetic transcripts only. Recognition rate, latency and SNR dependence on real recordings have not been measured (#20 acceptance).

### Readings as data and a role (`borg.ear.roles`, #20)
- **Readings:** `roles.readings(candidate)` returns every reading as a tuple of callsigns in spoken order. The text form of `alternatives` is expanded, so `(A | B) C` gives `(A, C)` and `(B, C)`. An unambiguous candidate has one reading with its callsign. Text that does not parse raises `ValueError`, and more than 256 readings are refused, as in `candidates`.
- **Role:** `roles.role(candidate, own=…, repeaters=…)` is a lookup in two lists, not an observation:
  - `repeater`: a repeater id of the station profile (`ident.expected_from_profile`);
  - `own`: one of the station's own callsigns;
  - `station`: any other callsign;
  - `unclear`: readings with different roles, a reading with several callsigns, or no reading.
- **How a callsign fits a list:** the whole call or one of its `/` parts (`DH0KP/P`, `DL/DH0KP`) has to be on the list.
- **Ambiguous candidates:** one gets a role only if all its readings agree, and its `call` stays `None`.
- **What a role does not say:**
  - Whether the repeater itself was heard. That is `borg.ear.ident.match`, with observed, candidate, conflict or unknown, because a station may just name DB0SE.
  - Who called whom.
- **Nothing extra:** the module derives nothing from the frequency, no country, and stores nothing.

### Into the logbook (`borg.logbook.heard`, #31)
`entries_from_transcript(transcript, heard_at, rx_mhz=…, mode=…, path=…, owner_id=…)` makes one logbook entry per candidate. It stores nothing; `record(logbook, …)` adds them in one transaction, always written by `asr`.
- **Unambiguous callsign:** an **SWL** entry with `source: asr` and the candidate's confidence.
- **Ambiguous candidate or no callsign:** an **RX event** without a callsign. The readings go only into `notes`, as text for the operator, cut at 200 characters.
- **Never a QSO:** no QSO or QSO candidate, no transmit frequency, no operator confirmation. A QSO is still made only by the operator with `Logbook.confirm_qso`.
- **Role in the note (optional):** with `own_calls=…` and/or `repeater_ids=…` (command line: `--own-call CALL`, repeatable, and `--repeaters FILE` with a repeaters.v1 profile), each note names the role from `borg.ear.roles`, such as `role repeater; transcript words 0..0`. For an ambiguous candidate the role comes before the readings, so the 200-character cut drops readings first. For ASR segments the engine and model tag stands in front of the note. With a usual tag of about 80 characters the role still fits, as a test checks, but a much longer tag could push it past the cut. The role is a lookup: it changes neither the kind of entry nor the callsign, and it sets no `repeater_id`. A repeater id heard in a transcript stays an SWL entry, because whether the repeater itself was heard is for `borg.ear.ident.match` and the operator. Without lists no role is written. An unreadable profile is an error (exit 1).
- **Duplicates:** `record` leaves out an SWL entry whose call, band, mode and start minute are already in the logbook (as an entry of any kind, a QSO included) or earlier in the same transcript (`skip_duplicates=False` turns this off). RX events without a callsign are never merged.
- **Command line:** `PYTHONPATH=src python3 -m borg.logbook --db PATH add-heard --utc 2026-12-27T18:30:00Z --freq-mhz 438.95 --mode FM (--text "…" | --stdin) [--dry-run]`. It prints the ids of the new entries. `--dry-run` prints `new` or `duplicate` (the same rule as storing), kind, call, confidence and note; it works on a read-only in-memory snapshot (`Logbook.snapshot`), so it never creates, migrates or changes the logbook file. A missing directory fails as it would when storing. A transcript may have at most 10,000 characters.
- **Export only after a check:** `export-adif` leaves out SWL entries from transcripts (`source: asr`) until the operator has checked the callsign: `confirm-swl --id ID --operator NAME` (`Logbook.confirm_swl`). It reports how many were left out; `--include-unconfirmed-asr` exports them anyway. The check is kept in its own fields `call_checked_by` and `call_checked_at`: it is not a QSO confirmation, and the entry stays an SWL entry. A later correction of the callsign removes the check.

### From ASR transcript segments (`borg.ear.asr`, #277, ADR-0021 step 3)
Stage A (ADR-0016): no engine runs, no model is loaded, no audio device is opened, no network is used. Live ASR in the monitor is not wired (ADR-0021 step 6).
- **Contract:** [`borg.asr-transcript-segment` v1](../contracts/asr-transcript-segment.v1.schema.json), checked by `borg.ear.asr.validate`. One segment holds its words with `t0_s`/`t1_s` (seconds from the start of the audio, or null) and `confidence` (0..1 or null), the segment times and lowest confidence, `engine` (`id`, `version`), `model` (`id`, `sha256`), `audio.sha256` and the fixed provenance `source: asr`, `operator_confirmed: false`, `status: candidate`. `text` is the words joined by single spaces.
- **Adapters:** `from_whisper_cpp(doc, …)` reads whisper.cpp `--output-json` (words from `text`, without time or confidence) or `--output-json-full` (words joined from tokens, control tokens dropped, word confidence = lowest token `p`). `from_vosk(result, …)` reads one final Vosk result, with `SetWords(True)` (word times, `conf`) or text only; partial results and results with alternatives are refused. Engine version, model id and sha256 and the audio sha256 are not in that JSON: the caller passes them from its model manifest. Both are checked only against synthetic, hand-composed fixtures (`tests/fixtures/asr/`), not yet against real engine output (step 4).
- **Engine interface:** an engine has `id`, `version` and `transcribe(pcm, rate) -> [segment]`. `borg.ear.asr.transcribe(engine, pcm, rate)` checks every segment and that `audio.sha256` is that of the PCM given; an engine error or bad output raises `AsrError`, and the caller turns ASR off. `FakeEngine` returns scripted words, for tests.
- **Into candidates and the logbook:** `pairs(segment)` gives `(word, confidence)` pairs for `candidates()` (a word without confidence goes in as a bare word, which counts as 1.0 there, as in a typed transcript), `text(segment)` the string for `exchange.extract()`. `heard.entries_from_segments(segments, audio_start_utc, …)`, `plan_segments` and `record_segments` read the candidates of each segment separately (a callsign is never read across two segments), start each entry at the audio start plus the segment's `t0_s`, and prefix the note with engine, model id, the first 12 hex digits of the model sha256 and the segment number. They make the same entries as `record`: unconfirmed SWL entries with `source: asr` or RX events, never a QSO, left out of `export-adif` until `confirm-swl`. The transcript text is not stored. There is no command line for segments: a transcript stays in memory (ADR-0021, Privacy), and a file-based command would invite storing it.

## Exchange fields from a transcript (`borg.ear.exchange`, #20)

`borg.ear.exchange.extract(transcript, mode=None)` reads report (RS/RST), Maidenhead locator and contest serial number from an ASR or CW transcript string, German or English. Stage A (ADR-0016): synthetic transcripts only, no audio, no ASR. Tests: `tests/test_ear_exchange.py`.

Each result is an `ExchangeField` with `kind` (`report`, `serial`, `locator`, or `report_serial` when ambiguous), `status`, `value`, `alternatives`, and `evidence`: the character offsets and exact text of the words it was read from, plus the cue words in `cue`. There is no confidence value. The module imports only `re`, `dataclasses`, the callsign word table and the locator validator; it stores, logs and confirms nothing (#31).

Rules (voluntary quality standard):
- **Words.** Digits are tokens (`59`, `001`) or digit words as for callsigns (English, ICAO `niner`, German `null` … `neun`, `zwo`). Letters are ICAO/NATO spelling words with the ASR variants `alpha`, `juliet`, `xray`, `whisky`. The German spelling alphabet (`Anton`, `Berta`) is not in the repository and is not read, nor are tens words (`fifty-nine`, `neunundfünfzig`).
- **Groups.** Digits next to each other without another word or punctuation between them form one group. `and`/`und` joins two single spoken digits (`five and nine`). A token is never split (`59001` stays five digits); spoken digits may be split anywhere.
- **Report.** The first 2 (RS) or 3 (RST) digits of a group: R 1–5, S 1–9, T 1–9. `mode="phone"` allows only RS, `mode="cw"` only RST, `None` both. CW forms with N for 9 (`5NN`) count as RST in every mode. `59+20` gives 59; the plus part is not kept. The whole group must be used: the report alone, or the report and a serial of 1–4 digits greater than 0. So `69`, `0171 …` and long digit runs give nothing.
- **Serial.** Only (a) the group right after a serial cue (`number`, `Nummer`, `Nr.`, `serial`, `Seriennummer`, optionally `is`/`ist` between), 1–4 digits greater than 0, leading zeros kept; or (b) the rest of a report group (`59 001`). A bare number is never a serial. `you are 59, 001`: the comma separates the serial from the report, so only the report is read.
- **Locator.** A token (`JO40AB`) or a run of spelling words and digits that is exactly a locator (`Juliett Oscar vier null Alfa Bravo`). Every candidate goes through `borg.contest.locator.validate_locator`; nothing is completed.
- **Status.**
  - `read`: one reading, and something marks it: a report after a cue (`you are`, `report`, `Rapport`, `RST`, `UR`, `du bist`, …) or in CW form; a serial after its own cue or after a `read` report in the same group; a 6-character locator, or a 4-character one after `locator`/`QTH`/`grid`.
  - `uncued`: one reading, but nothing says what it is; it may be another number.
  - `ambiguous`: several readings of one group (`five nine nine` without a mode: RST 599, or RS 59 and serial 9). `value` is `None`, and `alternatives` lists `report=… serial=…` per reading. A cue does not resolve the split.
- **Blocked contexts.** No field from a group right after `Kanal`/`channel`, `um`/`at`, `QRG`/`frequency`, `Telefon`/`phone`, `plus`/`minus`, `seit`, or right before a unit (`Uhr`, `UTC`, `MHz`, `kHz`, `W`, `km`, `dB`, `Minuten`, …). The same holds next to `point`/`Komma` or a decimal or time token (`145.500`, `14:30`). `Nummer` after `Telefon`, `Zimmer`, `Kanal`, … is no serial cue.

Limits:
- The blocked lists are short. A bare `145 500` is read as RST 145 with serial 500, `uncued`; `15 30` as RS 15 with serial 30. A caller must never treat `uncued` as `read`.
- A report or locator in the same spelled run as a callsign (`… Bravo Charlie five nine`, `… Charlie Juliett Oscar four zero`) is not read. A word or punctuation must separate them (`you are`, `in`, a comma).
- Only the CW cut number N=9 is read (`5NN`), not T=0 or A=1 (`TT1`).
- Separately written locator parts (`JO 40 AB`) and bare letters are not read as a locator.
- Recognition rate on real recordings is unmeasured (#20 acceptance). Nothing here is physical evidence.
