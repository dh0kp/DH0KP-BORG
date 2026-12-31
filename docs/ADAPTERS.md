# Adapters to upstream software (#46)

Status: simulation only. No real radio or rotor was connected, nothing was transmitted and nothing was moved.

## PoC 1: Hamlib rigctld/rotctld (`src/borg/adapters/hamlib.py`)
The adapter speaks the documented rigctld/rotctld TCP text protocol to a separately started daemon. It does not import or link any Hamlib code; the process boundary is the integration path. The registry entry `hamlib-hamlib` is `approved-for-simulation` (#46): the licence is verified at the pinned upstream tag 4.5.5 and at tag 4.7.2, with the same result (LGPL-2.1-or-later for the library, GPL-2.0-or-later for `rigctld`/`rotctld`). Its `simulation` evidence is a hosted CI run in which `RealRigctldTests` and `RealRotctldTests` ran against the pinned `libhamlib-utils=4.5.5-3.2build2` with the dummy backends (see [UPSTREAM.md](UPSTREAM.md)). It is not `integrated` (no `ci` evidence) and not bench-verified (ADR-0005).

### Protocol scope
Every command is sent in the Extended Response form with a `+` prefix, for example `+f`. The reply then has:
- a header line `<long_name>:`, for set commands followed by the echoed arguments
- `Key: value` lines
- always a final `RPRT <code>` line

The adapter uses this form because it gives an explicit end marker and named fields for every command. In the default form a successful get command answers with bare value lines and no `RPRT`, so the client would have to rely on a line count.

| Client | Command | Method | Allowed |
|---|---|---|---|
| `RigctldClient` | `f` get_freq | `get_frequency()` → Hz (int) | always |
| `RigctldClient` | `m` get_mode | `get_mode()` → `Mode(mode, passband_hz)` | always |
| `RigctldClient` | `t` get_ptt | `get_ptt()` → bool (read-only state) | always |
| `RigctldClient` | `F` set_freq | `set_frequency(hz)` | only with `allow_tune=True` |
| `RigctldClient` | `M` set_mode | `set_mode(mode, passband_hz)` | only with `allow_tune=True` |
| `RotctldClient` | `p` get_pos | `get_position()` → `Position(az, el)` | always |

The parser is strict. Each of these raises an exception and drops the connection, and the next call opens a new one:
- a missing or wrong header
- an unknown, duplicate or missing field
- a malformed value
- data after `RPRT`
- a reply over 4096 bytes or 16 lines
- non-ASCII text

| Exception | Raised for |
|---|---|
| `HamlibRprtError` | a negative `RPRT` (`.code`) |
| `HamlibTimeout` | no complete reply within `timeout` |
| `HamlibProtocolError` | any other unexpected reply |
| `SafetyRefusal` | a command refused locally; nothing was sent |

### Safety boundaries
- **No PTT.** The adapter has no PTT command. `set_ptt()` exists only to raise `SafetyRefusal`. All commands go through an allowlist, so `T`, `\set_ptt`, `\x87` and every other command not in the table are refused before any byte is sent. PTT goes only through the local guard (`borg.guard.TxGuard`, source `LOCAL`) and a separate, gate-checked path that is not built yet. Exception: the operator-keyed TX of the RX monitor (ADR-0014), which does not use this adapter.
- **No rotor movement.** `set_position`, `move`, `park` and `stop` raise `SafetyRefusal`. Rotor actuation is not released. Stopping a real rotor belongs to the local `MotorGuard` and the hardware, not to this adapter.
- **Loopback only.** The host must be a loopback IP literal (`127.0.0.0/8` or `::1`). Names, including `localhost`, and all other addresses raise `ValueError` before any socket is opened.
- **Tuning is opt-in.** Only `allow_tune=True` enables `F`/`M`; a truthy non-`True` value does not. Arguments are validated, so they cannot carry a second command.

### Capability manifest
`capability_manifest()` declares only `borg.radio.status`, which is exempt from rule S3 as read-only. Its fields:
- module `BORG-ADAPTER-HAMLIB-01`
- safety class `none`, default state `idle`
- status `simulated`, with evidence of kind `simulation`

Two things are deliberately left out:
- **Tuning:** `borg.radio.*` setters are bound to safety class `tx` and need a guard.
- **Rotor position:** `borg.rotor.*`, including position, is bound to `actuator`.

Declaring either one needs a guard-backed design, or a justified exemption in a separate PR.

### Test matrix
| Environment | Peer | Covered |
|---|---|---|
| local and CI | `tests/fake_rigctld.py` on `127.0.0.1:0` | reads, `RPRT -1`, garbage, missing header, bad values, timeout and reconnect, non-loopback refused, tune only with `allow_tune`, PTT and rotor commands never reach the daemon (checked in the fake's log), manifest valid |
| CI only (`ubuntu-latest`, package `libhamlib-utils`) | `rigctld -m 1 -T 127.0.0.1 -t <port>` (dummy rig) | read frequency, mode and PTT; set and read back frequency and mode |
| CI only | `rotctld -m 1 -T 127.0.0.1 -t <port>` (dummy rotor) | read position; motion refused |

Without `rigctld`/`rotctld` on `PATH` the real-daemon tests are skipped.

### Limits and open points
- **The CI dummy is not a radio.** Hamlib model 1 is a software dummy. A pass proves only protocol compatibility with the Hamlib version Ubuntu ships. It is no hardware or bench evidence.
- **Not yet checked by a CI run:**
  - the rigctld/rotctld options `-m`, `-T` and `-t`
  - the exact reply format of that version (frequency as an integer, `PTT: 0`, `Azimuth:`/`Elevation:`)
  - the header line on error replies

  These rest on the rigctld/rotctld documentation, because Hamlib is not installed locally.
- **No VFO argument.** The client assumes rigctld runs without `--vfo`; with `--vfo` the commands need a VFO argument and the replies differ.
- **CI runs Hamlib.** CI installs a distribution package and runs it as a test peer on loopback. This is outside the discovery rule "nothing is downloaded or executed", which applies to collecting registry data.
- **No authentication or TLS.** rigctld offers neither, which is a further reason for loopback only.

## Findings from the real Hamlib dummy in CI
- `get_ptt` on `rigctld -m 1` answers `RPRT -11` (RIG_ENAVAIL, feature not available). The adapter returns `None`, meaning "unknown". `None` is never read as "released". Any other negative `RPRT` stays an error.

## Command front: `RigCommandService` (#46, ADR-0008)

`borg.adapters.rig_service.RigCommandService(client, leases, resource)` accepts control commands only as a
[command envelope](CONTRACTS.md#command-envelope-v1-51). Before every call it runs `borg.identity.envelope.check()`.

- **Ops offered:** `get_freq`, `get_mode` and `get_ptt` (an unknown state is returned as `"unknown"`). `set_freq` and `set_mode` are offered only if the `RigctldClient` was built with `allow_tune=True`. Everything else is refused before the rig is contacted.
- **Never PTT:** PTT, CW/Morse, tune and transmit ops never reach the rig, whatever the receiver configuration.
- **Lease:** The principal must hold the current control lease on exactly this `radio:` resource, with the current fencing token. `seq` must strictly increase.
- **`stop`:** always accepted, even without a lease. It does nothing on the rig, because this adapter never keys.
- **Journal:** Each command leaves an entry (time, principal, op, outcome) with no arguments. The journal is bounded (`journal_max`, default 1000).
- **Foreign resource:** An envelope for another resource is refused before the replay check, so it does not use up a `seq`.
- **Training identity (#51):** with `sessions=…` (registered training sessions), an envelope with a `session_id` or `args.identity`, or from the trainee of a registered session, needs the trainee's session and an identity that passes `TrainingSession.check_identity()`; otherwise it is refused before the rig is contacted. Details: [IDENTITY](IDENTITY.md), I9. This adapter still never keys.

Tests: `tests/test_rig_service.py`, against the fake rigctld only.

## Command front: `RotCommandService` (#46)

`borg.adapters.rig_service.RotCommandService(client, leases, resource)` is the rotor counterpart of
`RigCommandService`. Both share the same envelope logic (base class `_EnvelopeService`):

- **Only op offered:** `get_position`, for a control lease on a `rotor:` resource.
- **Motion is never offered:** `move`, `set_position`, `park`, `goto`, `rotate` and `set_azimuth` are refused and never reach rotctld. Motion ops are forbidden by ADR-0008 in any case.
- **`stop`:** always accepted, even without a lease. It does nothing on the rotor, because this adapter never moves it.

## PoC 3: AX.25 / AFSK1200 offline, Dire Wolf `atest` (`src/borg/packet/ax25.py`)

`borg.packet.ax25` turns an AX.25 UI frame into Bell 202 AFSK1200 audio:

1. **FCS:** CRC-16/X.25, sent low byte first.
2. **HDLC:** bits LSB first, a zero inserted after five ones, `0x7E` flags.
3. **NRZI:** a 0 changes the tone, a 1 keeps it.
4. **AFSK:** phase-continuous, mark 1200 Hz and space 2200 Hz at 1200 baud.

The output is **PCM16 samples or a WAV file only**. The module has no audio output and no PTT. Nothing is transmitted.

Checks (`tests/test_ax25_afsk.py`):
- **Self-check:** the CRC reference value, address encoding, bit stuffing and frame layout. A small demodulator in the test file decodes the audio back and confirms the FCS.
- **Independent check:** `atest` from the distribution package `direwolf` decodes the WAV file into the expected TNC2 line, and a frame with a corrupted FCS is not accepted. This runs **on the hosted CI runner only** (ADR-0005). No Dire Wolf code is imported, and nothing is installed on the shared host. Locally the test is skipped.

Limits:
- This is a generator for test signals and has no receive path. Decoding of received audio, and APRS content, are not part of it.
- Only files are produced. Playing them over a radio would be a transmission and needs the TX acceptance (#5/#17) and a separate GO for each transmission.

### Receive direction: `borg.packet.demod` (#46)

`decode_samples(samples, rate)` and `decode_wav(path)` turn AFSK1200 audio back into AX.25 UI frames. `decode_samples_timed` and `decode_wav_timed` also return, for each frame, the sample index and the time in seconds at which its closing flag ended. Frames with identical content are all returned, since repeated beacons are normal. Duplicate handling is left to the caller (`PacketCapture`, 30-s window). Steps:

1. **Discrimination:** sliding one-bit I/Q correlators at 1200 Hz and 2200 Hz.
2. **Bit clock:** a digital PLL that locks to tone transitions. It also works with a non-integer number of samples per bit (44.1 kHz) and with a sender clock that is off by ±1 %.
3. **Framing:** NRZI decode, flag search, removal of stuffed zeros.
4. **FCS check:** frames with a wrong FCS are counted in `DecodeStats.bad_fcs` and never returned.

Checks (`tests/test_afsk_demod.py`):
- **Locally, against our own encoder:** two frames; noise, a quiet signal, a time offset, inverted polarity and DC; 9.6, 22.05, 24, 44.1 and 48 kHz; sender clock at ±1 %. A corrupted FCS gives no frame, and silence or noise gives nothing.
- **Independent source on the hosted CI runner:** Dire Wolf `gen_packets` (distribution package) writes WAV files at 44.1 and 48 kHz, which the demodulator decodes to the expected frames.

Limits:
- **Receive only:** samples and files only, no live audio device yet.
- **UI frames only:** with PID F0. APRS content is not parsed.
- **No fixed sensitivity:** there is no measured threshold for weak signals, and the receiver has not been compared with Dire Wolf on real recordings.

### Digipeater paths (#46)

`Frame.path` holds up to eight `Digi(call, ssid, repeated)` entries.
- **Encoding:** the encoder sets the last-address bit on the final address and the H bit for each repeated hop.
- **TNC2 line:** a `*` follows the last digipeater that has repeated, as in `Q0TEST>APZBRG,Q1DIGI*,WIDE2-1:…`.
- **Validation:** a hop marked repeated after an unrepeated one is refused.
- **Parsing:** `parse_ui` reads the path and refuses more than eight digipeaters, an address field without an end bit, and a destination marked as last.

Checked on the hosted CI runner both ways:
- **Their signal, our decoder:** Dire Wolf `gen_packets` writes frames with `WIDE1-1,WIDE2-1` and with a repeated hop, and our receiver decodes them.
- **Our signal, their decoder:** Dire Wolf `atest` decodes our frames to the same TNC2 lines.

This is about reading and writing paths only. BORG does not act as a digipeater and does not retransmit anything.

## PoC: recorded IQ source and NBFM (`src/borg/iq/`, #46)

`borg.iq` reads and writes raw interleaved IQ files as written by common SDR tools:
- `cu8`: unsigned 8 bit, as from rtl_sdr;
- `cs16`: signed 16 bit;
- `cf32`: float 32 bit.

The files carry no metadata. The sample rate and centre frequency come from the caller.

`iq_to_pcm16(iq, iq_rate, decim=…, deviation_hz=…)` turns narrowband FM into PCM16 audio for `borg.packet.demod`:
1. FIR low-pass decimation with anti-aliasing.
2. A quadrature discriminator.
3. A slow DC tracker, so that a mistuned carrier does not clip the audio.

This gives a chain from IQ file to AX.25 frame. `fm_modulate` exists only to make test IQ files: it writes no device and transmits nothing.

Checks (`tests/test_iq_fm.py`):
- **Formats:** round trip of all three, and the exact `cu8` byte layout.
- **Demodulator:** a tone survives FM modulation and demodulation; sign and scale are right; decimation suppresses aliases by at least 20 dB.
- **Chain:** from file to frame in all three formats with noise and ±600–900 Hz mistuning. A 6 kHz mistuning still decodes because of the DC tracker. Noise alone gives nothing.
- **On the hosted CI runner:** Dire Wolf `gen_packets` audio is FM-modulated into a `cu8` file and demodulated by BORG. Dire Wolf `atest` and the BORG decoder both decode the frame.

Limits:
- **Not SoapySDR:** this is not SoapySDR and not a live SDR. It is the file-based groundwork for it.
- **Pure Python:** it runs for files and tests, not in real time. `read_iq` refuses files with more than `MAX_SAMPLES` (4 M) samples unless `max_samples` asks for a prefix. That is about 40 s at 96 kHz, since every sample is held as a Python object. It also refuses `cf32` data that is NaN or infinite. Values beyond ±1 are accepted, since recordings with gain can exceed full scale and the discriminator only uses the phase.
- **No de-emphasis:** there is no de-emphasis and no squelch.
- **Simulation only:** no measurement with a real receiver.
