# Audio over IP with a simulated radio (#9, M4)

Status: **simulation only.** `src/borg/audio/` with tests in `tests/test_audio.py`.
There is no hardware acceptance. No sound card, no I²S or codec hardware and no radio were tested. Nothing was transmitted.
This document makes no claim of wideband I/Q capability for the Baofeng or any other radio. The link carries narrowband PCM audio only.

## Modules
| File | Role |
|------|------|
| `packet.py` | versioned packet format, strict parser |
| `jitter.py` | fixed-depth jitter buffer, silence concealment, statistics |
| `sim.py` | simulated radio, seeded simulated channel, UDP link on 127.0.0.1, measurement |
| `control.py` | separate control channel (heartbeat, PTT request) to a `TxGuard` |

Standard library only, Python 3.13.

## Packet format (version 1)
Network byte order, 16-byte header, then the payload.

| Offset | Size | Field |
|--------|------|-------|
| 0 | 2 | magic `BA` |
| 2 | 1 | version `1` |
| 3 | 1 | codec: `1` = PCM16 LE mono 8000 Hz, `2` = PCM16 LE mono 16000 Hz |
| 4 | 4 | stream ID |
| 8 | 2 | sequence number, wraps at 2¹⁶ |
| 10 | 4 | timestamp of the first sample, in samples, wraps at 2³² |
| 14 | 2 | payload length in bytes, must equal the rest of the datagram |
| 16 | n | payload, whole samples, at most 1920 bytes (60 ms at 16 kHz) |

`Packet.decode` raises only `PacketError` for any input: wrong length, magic, version, unknown codec, odd payload size. A fuzz test with 5000 seeded random and mutated inputs checks this, and that every accepted input re-encodes to the same bytes.
Sequence numbers are compared on the 16-bit circle (`seq_diff`). The jitter buffer unwraps them, so a stream that starts just below 65535 plays straight through the wrap.

## Jitter model
- **Channel** (`SimulatedChannel`, deterministic per seed): fixed delay, extra uniform delay 0..`jitter_ms`, loss probability, reordering (extra `reorder_ms` delay with a set probability) and duplication. Time is virtual in whole milliseconds. Only the datagrams really cross a UDP socket on 127.0.0.1.
- **Buffer** (`JitterBuffer`): one stream and one frame size. It locks onto the first stream ID and rejects other streams, codecs and frame sizes. Playout starts once `target_depth` frames are buffered. After that one frame is played per frame period. The depth never adapts and there is no time-stretching.
- **Concealment**: a missing frame is played as silence.
- **Statistics**: `received`, `lost` (frames concealed at playout), `late` (arrived after its slot was played), `duplicate`, `reordered`, `overflow` (too far ahead), `rejected`, `played`.

## Measured values
`run_loopback` returns a `StreamReport` per direction:
- `loss_rate`: 1 − unique arrived packets / sent packets, measured at the receiver.
- `concealed_rate`: concealed frames / all frames played out (real and concealed).
- `transit_ms`: arrival − capture time (from the packet timestamp). Min/mean/max/stdev.
- `latency_ms`: playout − capture time, end to end including the buffer. Min/mean/max/stdev.

Capture time comes from the timestamp, on a clock shared by sender and receiver in the simulation. A real link would need clock synchronization or a round-trip measurement for this.

Values the tests measure (virtual time, 20 ms frames at 8 kHz, 500 frames, channel delay 40 ms, jitter 0–30 ms, loss 5 %, seed 9). They are deterministic for this seed:

| Target depth | `loss_rate` | transit min/mean/max | end-to-end latency | late | concealed |
|---|---|---|---|---|---|
| 4 | 0.058 | 40 / 54.0 / 70 ms | 120 ms, constant | 0 | 29 of 500 |
| 1 | 0.058 | 40 / 54.0 / 70 ms | 60 ms, constant | 132 | 161 of 500 |

The tests check these values only within tolerances, plus exact consistency: concealed = lost in the channel + late, and every frame is either played or concealed.
A buffer shallower than the jitter turns jitter into late packets. That is the trade-off between latency and concealment.
These are simulation numbers. They say nothing about a real network, sound card or radio.

## PTT and safety
- The audio path (`packet`, `jitter`, `sim`) has no PTT logic and never calls the guard. A test checks the source for this. There is no VOX. The operator-keyed TX of the RX monitor (`borg.radio_tx`, ADR-0014) is separate from this path. `SimulatedRadio` only *reads* a PTT callable (normally `TxGuard.ptt`). TX audio fed to it while PTT is off is discarded and counted, never "sent".
- `ControlSession` (its own socket via `ControlEndpoint`, separate from audio) passes PTT requests to a given `TxGuard` with a network source. It refuses the source `local`, so it cannot authorize, revoke or clear a lockout. Keying happens only inside a valid local authorization (docs/GUARD.md).
- Only valid control heartbeats feed the guard link watchdog. Audio and malformed messages do not.
- Fail-safe: if the control link is silent longer than `timeout_s`, PTT is released. `timeout_s` must not exceed the guard link time-out. `close()` also releases. The guard link watchdog and the hardware interlocks H1–H3 stay in force on top.

Tests cover: audio alone never keys, even while armed with a live link. A control time-out releases PTT. A shadow source without local authorization never keys, also not with an injected `authorize` message. Malformed control data never keys. Binding to anything but 127.0.0.1 is refused.

## Limits and open points
- Only 127.0.0.1. No IPv6, no remote endpoints, no authentication or encryption on audio or control. A real deployment needs them first.
- No real-time audio I/O, no resampling, no codec other than PCM16. The fixed jitter depth does not adapt.
- Concealment is plain silence.
- The duplicate window is limited. A very old copy is counted as late.
- One stream per buffer. A sender restart with a new stream ID needs a new buffer.
- Physical acceptance (sound card or I²S codec, radio audio levels, PTT timing) is awaiting bench evidence.

## RX monitor (receive only, #23)
`tools/rx_monitor.py` plays the radio's receive audio in a browser. It reads the capture channel of a USB sound card through `borg.audio.alsa_capture` and needs no libasound. It uses the kernel's PCM ioctls, S16_LE, mono, 48 kHz.
- **Receive only:** the capture module accepts only capture devices (`/dev/snd/pcmC*D*c`) and opens them read-only. It cannot play audio, so it cannot put a tone on the radio's mic input (VOX).
- **Loopback only:** the server binds to `127.0.0.1` and answers only requests whose Host header is a loopback name (DNS rebinding). Other users logged in on the same host can still listen; for public radio reception that is accepted.
- **Interference filter (browser):** notches on the 1 kHz raster up to 4 kHz and a 3.4 kHz low-pass, switchable on the page. The filter runs in WebAudio, so the host spends no CPU; the dBFS levels stay unfiltered. Observed 2026-12-26 (FFT of 4 s at rest, not a measurement): a comb at 1, 2, 3 … kHz, about 35 dB above the median noise. Assumed cause: the USB full-speed 1 ms frames picked up by the sound card; not confirmed, the check with the plug pulled is pending.
- **TX filters (browser, #23):** the voice from the page passes two filters, each with its own switch and both on by default. The **band-pass** (high-pass 300 Hz, low-pass 3 kHz) comes first, then the **comb** (notches at 1, 2, 3 and 4 kHz, Q 30). Both act only on the audio that the browser sends. A tone that arises after it, in the node, the sound card, through ground or supply or from RF pick-up, reaches the air anyway. Operator report of 2027-01-01: loud whistle heard at the far end, frequency not recorded. The check with "Mikro stumm" is in #23.
- **Remote:** reach it from elsewhere with `ssh -L 8073:127.0.0.1:8073 USER@HOST`.
- **Page:** live audio, peak and RMS in dBFS, clipping, overruns, and a waterfall up to 3 kHz. `--log FILE` appends one JSON line of levels per second, as evidence for setting the level. Target: peaks around −6 dBFS, no clipping.
- **Evaluating the log (offline):** `python3 tools/level_report.py FILE [--json]` (`borg.audio.levelreport`) reports the quiet level (median and spread of the quietest fifth of the seconds), passages (seconds at least 10 dB above it, `--margin-db`), clipped seconds, capture errors, gaps in the time stamps and overruns. It also gives **candidates** for `open_dbfs`/`close_dbfs` of the energy squelch, with their distance to the quiet level and to the passages. They are a starting point, not set values: the log has one RMS per second, while the squelch works on short frames, so short passages are diluted. If quiet and passages are less than 12 dB apart, the report says that an energy squelch will not separate them reliably.
- **Test without a device:** `--test-tone`.
- **First use (2026-12-26, operator):** with a C-Media USB sound card on the 2.5 mm SPK+ of a UV-5R, the CW identifier of a repeater and voice came through clearly. Peaks reached 0 dBFS, with clipping in 4 of 67 seconds with signal, so the radio volume has to come down a little. This is a functional check, not a measurement.

### TX from the monitor (#30)
`tools/rx_monitor.py --device /dev/snd/pcmC1D0c --tx-serial /dev/ttyUSB0 --tx-device /dev/snd/pcmC1D0p` adds a 1750 Hz button and a talk button; the tone, or the browser's microphone, goes out only while its button is held (the 5 s tone burst until 2026-12-29; ADR-0014 amendment 3). Operator decision 2026-12-26 in #30: every press is the operator's GO for that transmission; the software never keys on its own. Ends: button released, window loses focus or is hidden, no audio for 0.6 s, the host maximum of 180 s (`VOICE_MAX_S`, 15 s until 2026-12-29; then locked until released), any sound-card or serial error; the firmware releases after 1 s without keepalive and after `PTT_MAX_MS` (185 s from firmware 0.6.8, 16 s before). From 0.6.10/2026-12-29 also: 20 s without signal (host; 25 s on the node). The radio's TOT is set by the operator on the radio: at most 180 s by the ADR-0013 amendment of 2026-12-29 (#23; 15 s before). POSTs need the header `X-BORG-TX: 1` and no foreign `Origin`, so another web page cannot key. Not fail-safe against a host failure (ADR-0013). This is a supervised test (stage D in #17), not an acceptance of the guard (#5); it runs outside `TxGuard` by ADR-0014.

## Squelch and segmentation (#9)
`borg.audio.segment.Segmenter` splits receive audio (mono PCM16 little-endian `bytes` frames, as from `Capture.read`, `Packet.payload` and `sim.pcm16`, with the caller's timestamps) into transmissions. It is an energy squelch with hysteresis: it opens at `open_dbfs` (default −40 dBFS RMS per frame) and closes after `hang_s` (0.5 s) below `close_dbfs` (−46 dBFS). The hang time is not counted in the segment's end. Segments shorter than `min_s` (0.2 s) are dropped and the sink is told via `on_drop`. A segment that reaches `max_s` (60 s) is cut, and the next one starts at once with its own peak; that continuation is never dropped for being short and carries `continued=True`; if the transmission ended on the cutting frame it is empty (0 s, no peak), so consumers should skip empty continuations. After a bridged gap the hang time starts at the first silent frame received, so a segment can stay open for up to about 2 × `hang_s`; its end time is still the end of the last loud frame. Through a bridged gap (≤ `hang_s`) a segment can reach at most `max_s` + `hang_s` + one frame before the cut. A forward gap in the frame times (capture dropout, reconnect, lost packets) longer than `hang_s` closes an open segment at its old end (`gap`), so two transmissions are never merged across a gap. A clock that runs backwards closes an open segment; a repeated frame time is ignored.

Frames go only to an optional sink while the squelch is open. The segmenter stores no audio; whether anything is recorded is the consumer's decision under the #20/#17 policy (default: none). It imports nothing from the guard, the control channel or playback, so it has no path to PTT. It is not a voice detector: a noisy carrier opens it too. The thresholds are placeholders until they are measured on the real RX chain.

## Downmix and resampling (#9)
`borg.audio.resample` converts what a USB sound card typically captures (48 kHz, often stereo) into the engine's PCM16 mono rates (`Codec.PCM16_8K`, `PCM16_16K`):
- `downmix(frame, channels)` turns interleaved multi-channel PCM16 into mono by taking the mean of the channels.
- `Decimator(factor)` filters with a Blackman-windowed sinc low-pass, cut-off at 0.9 × the new Nyquist frequency (default 16 × factor + 1 taps). It then keeps every `factor`-th sample. Factor 3 takes 48 → 16 kHz, factor 6 takes 48 → 8 kHz. The filter state carries across frames, so the output does not depend on how the input is split. The delay is (taps − 1) / 2 input samples, 24 samples (0.5 ms) for factor 3. The output is clipped to the PCM16 range.

The cut-off of 0.9 × the new Nyquist frequency is the −6 dB point, not where full suppression starts. Simulated with synthetic tones and the default taps (48 → 16 kHz, 49 taps): 3 kHz 0 dB, 6 kHz −0.9 dB, 7.2 kHz −6 dB, 9 kHz −33 dB, 10 kHz and above −75 dB or better. So content from 8 to about 9.5 kHz folds back into 6.5–8 kHz suppressed by less than 40 dB. For narrow-band FM audio (up to about 3 kHz) this hardly matters; for wider audio use more taps. 48 → 8 kHz (factor 6, 97 taps): 3 kHz −0.9 dB, 3.6 kHz −6 dB, 5 kHz −75 dB. This is a simulation result, not a measurement on the real RX chain. Only integer factors are supported. The code is pure Python: on the station computer one second of 48 kHz audio takes about 0.2 s of CPU at factor 3 (see "Measuring the chain" for the whole chain).

## Fanout and backpressure (#9)
`borg.audio.fanout.Fanout` hands the same receive frames to several consumers (CW decoder, ASR, monitor), each with its own bounded queue (`add(name, maxlen, policy)`). `publish(t, frame)` never blocks, so a slow or hung consumer cannot stall the capture loop or the others. When a queue is full, the consumer's policy decides: `drop-oldest` (default, keeps the newest audio for live listening) or `drop-newest` (keeps a contiguous start). Every lost frame is counted, and the next item the consumer receives carries `gap_before`, the number of frames lost directly before it. `health()` reports per consumer the frames delivered and dropped, the queue depth, and `stale` when the consumer has not called `get()` for `stale_s` (default 5 s). A consumer blocked in `get()` waiting for audio is reported `waiting`, not `stale`. `get(timeout=None)` does not wait, unlike `queue.Queue`. Only immutable `bytes` can be published: a capture loop that reuses a `bytearray` must copy it with `bytes()` first. Frames are passed by reference and are not stored beyond the queue bound. Nothing is written (#20/#17 policy).

## Receive chain (#9)
`borg.audio.rxchain.RxChain` wires the parts above together: `push(t, frame)` takes one captured frame (PCM16 LE, `channels` interleaved, `in_rate`, default 48 kHz). The chain downmixes it to mono, decimates it to `out_rate` (default 16 kHz, an integer divisor of `in_rate`), runs it through the squelch and segmenter, and passes it to the fanout. By default only frames that arrive while the squelch is open are passed on (`publish="open"`); `publish="all"` passes every frame. Output frames are stamped with the time of the input sample they are aligned to, minus the filter delay, so segment times refer to the air. `health()` reports:
- frames in and out, the last level, and whether the squelch is open;
- segments and dropped short bursts;
- `state`: `no-input` before the first frame, `ok` while frames arrive, `silent` when no frame was pushed for `silent_s` (the source stopped, not a quiet band);
- the per-consumer fanout health.

With `publish="open"` every frame carries its segment id (`Item.tag`). A short burst is only known to be too short after its frames went out; its id is then reported to `on_drop` and kept in `dropped_ids`, so consumers can discard those frames. `out_rate` must divide `in_rate` by a factor of at most 12. Only segment metadata is kept (at most `keep_segments`), never audio. The chain opens no device; the station wiring to `alsa_capture.Capture` and `rx_monitor` is a separate step.

### In the RX monitor
`tools/rx_monitor.py --squelch` also feeds the capture into the RX chain (48 kHz mono → 16 kHz). `/status` and the page then show whether the squelch is open, the number of segments and the last segment (duration, peak). The chain runs in its own thread behind a bounded queue of 100 frames, so the capture loop never waits for it. If the chain falls behind, which is possible under parallel load on the station computer (pure Python, see "Measuring the chain"), frames are dropped and counted as `chain_drops`. The listeners and the level meter are not affected. Frame times are counted in samples (the real frame length) on a monotonic clock and resynced only when the count is more than 2 s behind, a real dropout, so the segmenter sees the gap. The bound is well above the squelch hang time (0.5 s), so clock drift does not split a transmission. If the chain fails, `/status` shows `squelch.error` and the squelch as closed; capture and listeners go on. Without `--squelch` nothing changes. The thresholds are placeholders until they are measured on the station.

## Capture outage and reconnect (#9)
`borg.audio.reconnect.Reconnecting(open_source)` wraps a capture source. When reading or opening fails with an OSError (USB card pulled, EIO, card id not there yet), it closes the source and opens it again. The delay doubles from `min_delay_s` (0.5 s) to `max_delay_s` (10 s). Errors other than OSError are bugs and are not retried; `stop()` ends a waiting `read()`. `health()` gives the state (`open`, `reconnecting`, `stopped`), reconnects, failed attempts, the last error and the seconds in the current outage. Overruns are counted across reopened sources.

`tools/rx_monitor.py --reconnect` uses it, and with `--card-id` it resolves the card index again on every attempt, because the index can change when the card comes back. `/status` carries the live `source` health even during an outage, and the page shows "Aufnahme unterbrochen". After a reopen the frame clock is resynced, so the RX chain closes an open segment as `gap`. With `--reconnect` and `--card-id` a card that is missing at start is waited for as well; a bad card id, a device number out of range or an ambiguous id still end the monitor at once. During an outage `/status` gives `null` for the levels. The delay goes back to 0.5 s only after a frame was read. Every OSError is retried without end, also a wrong `--device` path or missing permission (EACCES): check `source.last_error` in `/status`. `--reconnect` is receive only: with `--tx-serial` a capture failure still aborts TX and ends the monitor. Tested with fake sources only; pulling and replugging the real card is a stage B check.

## Measuring the chain (#9)
`python3 tools/rx_bench.py [--seconds 10] [--json]` feeds synthetic tone bursts through `RxChain` and reports several numbers. No device is opened.
- processing time per frame: p50, p99 and max;
- the p99 load as a share of the frame length;
- the real-time factor (time spent in `push()`; the final `flush()` is not timed);
- the algorithmic latency: one capture period plus the decimator's filter delay. Squelch attack and hang time come on top.

The numbers hold only for the machine they ran on. The station computer is the host that the USB sound card is attached to, and the lane also runs on it. It is an x86_64 machine with an Intel Celeron N3050 (2 cores), not a Raspberry Pi as assumed earlier. Two runs there with CPython 3.13, 48→16 kHz and period 1024 gave:
- p99 5.2 ms per 21.3 ms frame and a real-time factor of 4.8;
- p99 13.0 ms (61 % of the frame) and a real-time factor of 3.9, while other work ran on the host at the same time.

The algorithmic latency was 21.8 ms in both runs. The chain keeps up, but with tests or builds running in parallel the headroom shrinks; `rx_monitor` then shows `chain_drops`. End-to-end latency (radio → browser) is not covered by this tool.
