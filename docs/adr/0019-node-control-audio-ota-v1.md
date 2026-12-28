# ADR-0019: Node control, audio and OTA over Wi-Fi, v1

Status: proposed (#23, operator decision 2026-12-28: BORG-01 is run completely over the ESP32-S3: Wi-Fi, PTT, audio, OTA; the station computer is only needed for the first USB flash).

## Context
ADR-0015 (telemetry v1) lets the node read no network socket. The operator decision in #23 asks for a Wi-Fi audio and control channel and for updates without a cable. This ADR replaces the "reads no socket" rule of ADR-0015 with the narrow, signed channel below. Everything else in ADR-0015 stays.

## Decision
All keys are the 32-byte node key provisioned over USB (ADR-0015), except the OTA signature, which is asymmetric (docs/NODE.md N12).

### Identities
- `node`: `borg-xxxxxx` (from telemetry). `nboot`: the node's random boot id, 8 hex, as in the telemetry `boot=` field.
- `hboot`: a random 32-bit id the host draws at start. `seq`: per (`hboot`) strictly increasing, starting at 1.

### Control datagram, host → node, UDP port 47802 (text, one line, at most 400 bytes)
`BORG/1C node=<node> nboot=<8 hex> hboot=<8 hex> seq=<n> cmd=<cmd>[ <args>] mac=<64 hex>`
- `mac` = HMAC-SHA256(key, everything before ` mac=`), lowercase hex.
- The node accepts a datagram only if: it parses, `node` is its own id, `nboot` is its current boot id, the MAC is right, and `seq` is newer than the last accepted `seq` of this `hboot`. A new `hboot` replaces the old one only while PTT is released; the node keeps exactly one host session.
- Commands:
  - `cmd=sub`: the sender's address and source port become the audio peer for 3 s (renewed by every `sub`). Host sends it every 1 s while it wants audio.
  - `cmd=ptt_k`: like `PTT K` on the console: key, or keep keyed. Without a newer `ptt_k` within 1000 ms the node releases. 16 s maximum, then locked until `ptt_u`. Same task and the same pin as the console PTT.
  - `cmd=ptt_u`: release at once.
  - `cmd=ota port=<1..65535> size=<n> sha=<64 hex>`: fetch an image, see OTA.
- Wi-Fi down, socket error or a new boot: PTT released, audio peer dropped.
- Every press = GO (ADR-0014) stays: the host sends `ptt_k` only while an operator holds the button.

### Audio datagram, both directions (binary, little endian)
| offset | size | field |
|-------:|-----:|-------|
| 0 | 2 | `BA` |
| 2 | 1 | type: `R` node→host (radio audio received), `T` host→node (to the radio's mic) |
| 3 | 1 | version 1 |
| 4 | 4 | `nboot` (u32) |
| 8 | 4 | `hboot` (u32; for `R` the current host session, 0 if none) |
| 12 | 4 | seq (u32, per direction and session, strictly increasing) |
| 16 | 2 | sample rate in Hz (u16; 48000) |
| 18 | 2 | n = samples (u16, 1..480) |
| 20 | 2n | PCM S16LE mono |
| 20+2n | 16 | first 16 bytes of HMAC-SHA256(key, bytes 0..20+2n) |
- `R`: sent by the node to the audio peer only, 10 ms (480 samples) per datagram.
- `T`: the node accepts only from the current session (`hboot`), `nboot` its own, MAC right, seq newer. **The node plays `T` audio only while PTT is keyed; otherwise it sends silence to the card** (a radio with VOX must never be keyed by audio alone).
- Gaps are filled with silence; nothing is resent.

### OTA (pull over TCP, signed, with rollback)
- On `cmd=ota`, while PTT is released, the node releases PTT, refuses `ptt_k` until it is done, connects TCP to the sender's address and `port`, and reads exactly `size` bytes into the passive OTA slot.
- File layout: `<ESP app image> || trailer`. The trailer has a fixed length of 118 bytes: `BORGSIG1` (8) || board profile id (32 bytes, ASCII, NUL padded) || u32 LE length of the app image || u16 LE signature length (1..72) || DER ECDSA P-256 signature, zero padded to 72 bytes. The signature is over SHA-256(app image || board id field || length field). So the app image is the first `size − 118` bytes.
- The node accepts the image only if: total SHA-256 equals `sha`, the board id is its own build profile, the ECDSA signature verifies with the public key built into the firmware, and `esp_ota_end` validates the app image. Then it sets the boot partition and restarts.
- Rollback: `CONFIG_BOOTLOADER_APP_ROLLBACK_ENABLE`. A new image marks itself valid only after Wi-Fi is up and 30 s have passed without a fault; a reset before that boots the old image.
- The private signing key exists only on the host (`~/.config/borg/ota-signing.pem`, mode 0600); never in this repository. The public key is in the repository.
- No eFuse, no secure boot, no flash encryption (excluded by the flash approval).

## Consequences
- The node now reads one UDP socket. An attacker in the same network without the key can do nothing but drop or delay packets; delay and loss release PTT through the watchdog.
- The open Wi-Fi network leaks audio (signed, not encrypted), as telemetry does today.
- Not proven: any of this on hardware. Stage A until bench evidence.
