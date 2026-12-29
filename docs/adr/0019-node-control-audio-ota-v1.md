# ADR-0019: Node control, audio and OTA over Wi-Fi, v1

Status: proposed (#23, operator decision 2026-12-28: BORG-01 is run completely over the ESP32-S3: Wi-Fi, PTT, audio, OTA; the station computer is only needed for the first USB flash).

## Context
ADR-0015 (telemetry v1) lets the node read no network socket. The operator decision in #23 asks for a Wi-Fi audio and control channel and for updates without a cable. This ADR replaces the "reads no socket" rule of ADR-0015 with the narrow, signed channel below. Everything else in ADR-0015 stays.

## Decision
All keys are the 32-byte node key provisioned over USB (ADR-0015), except the OTA signature, which is asymmetric (docs/NODE.md N12).

### Identities
- `node`: `borg-xxxxxx` (from telemetry). `nboot`: the node's random boot id, 8 hex, as in the telemetry `boot=` field.
- `hboot`: a random 32-bit id the host draws at start.
- `snonce`: a random, non-zero 32-bit session nonce **drawn by the node** each time a session opens. `seq`: per session strictly increasing, starting at 1.

### Control datagram, host → node, UDP port 47802 (text, one line, at most 400 bytes)
`BORG/1C node=<node> nboot=<8 hex> hboot=<8 hex> snonce=<8 hex> seq=<n> cmd=<cmd>[ <args>] mac=<64 hex>`
- `mac` = HMAC-SHA256(key, everything before ` mac=`), lowercase hex, canonical form only (no leading zeros in `seq`).
- **Opening a session:** `cmd=sub` with `snonce=00000000` (any `seq`). Accepted only while PTT is released and no OTA runs. The node draws a new `snonce`, makes the sender the audio peer and answers to the sender, signed: `BORG/1S node=<node> nboot=<8 hex> hboot=<8 hex> snonce=<8 hex> mac=<64 hex>`. The node keeps exactly one session; the new one replaces the old.
- **Ack (firmware 0.6.2):** the node answers every accepted in-session `sub` with the same signed `BORG/1S` line (same `snonce`). A host that subscribes sends `sub` every 1 s and opens a new session when neither an ack nor R audio came for 3 s; a late ack of a session it dropped never reopens that session. This covers a short Wi-Fi loss, which ends the node's session without a long gap in its telemetry (review of #203). Limits: an ack is not bound to a `seq`, so a device in the LAN that replays an earlier ack of the same session with a forged source address can make the host believe a dead session is alive. That stays safe, because the node refuses `ptt_k` with a stale `snonce` and its watchdog releases PTT; binding the `seq` into the ack would close the gap. Nodes with 0.6.1 or older do not ack: without R audio the host opens a new session with them every 3 s, as before.
- **In a session**, the node accepts a datagram only if: it parses, `node` is its own id, `nboot` is its current boot id, the MAC is right, `hboot` and `snonce` are those of the current session, and `seq` is newer than the last accepted one.
- **Replay:** a recorded session is worthless later, because its `snonce` is never drawn again (2^-32 per session). Replaying an old opening `sub` only opens a session whose nonce goes to the replayer, who cannot use it without the key; the real host loses its session (denial of service) and opens a new one.
- Commands:
  - `cmd=sub`: the sender's address and source port become the audio peer for 3 s (renewed by every `sub`). Host sends it every 1 s while it wants audio.
  - `cmd=ptt_k`: like `PTT K` on the console: key, or keep keyed. Without a newer `ptt_k` within 1000 ms the node releases. After the maximum (16 s up to firmware 0.6.7, 185 s from 0.6.8) it releases and stays locked until `ptt_u`. Same task and the same pin as the console PTT.
  - `cmd=ptt_u`: release at once.
  - `cmd=ota port=<1..65535> size=<n> sha=<64 hex>`: fetch an image, see OTA.
- Wi-Fi down, socket error or a new boot: PTT released (a lock after the maximum (16 s up to firmware 0.6.7, 185 s from 0.6.8) or during OTA stays), session and audio peer dropped.
- Every press = GO (ADR-0014) stays: the host sends `ptt_k` only while an operator holds the button.

### Audio datagram, both directions (binary, little endian)
| offset | size | field |
|-------:|-----:|-------|
| 0 | 2 | `BA` |
| 2 | 1 | type: `R` node→host (radio audio received), `T` host→node (to the radio's mic) |
| 3 | 1 | version 1 |
| 4 | 4 | `nboot` (u32) |
| 8 | 4 | `snonce` of the current session (u32) |
| 12 | 4 | seq (u32, per direction and session, strictly increasing) |
| 16 | 2 | sample rate in Hz (u16; 48000) |
| 18 | 2 | n = samples (u16, 1..480) |
| 20 | 2n | PCM S16LE mono |
| 20+2n | 16 | first 16 bytes of HMAC-SHA256(key, bytes 0..20+2n) |
- `R`: sent by the node to the audio peer only, 10 ms (480 samples) per datagram.
- `T`: the node accepts only with the current `snonce`, `nboot` its own, MAC right, seq newer. **The node plays `T` audio only while PTT is keyed.** While PTT is released the card's playback interface is suspended (alt setting 0; driver ring buffer and endpoint flushed) and is resumed only at key-up, so no audio reaches the mic of a released radio (VOX).
- Gaps are filled with silence; nothing is resent.

### OTA (pull over TCP, signed, with rollback)
- On `cmd=ota`, while PTT is released, the node releases PTT, refuses `ptt_k` until it is done, connects TCP to the sender's address and `port`, and reads exactly `size` bytes into the passive OTA slot.
- File layout: `<ESP app image> || trailer`. The trailer has a fixed length of 118 bytes: `BORGSIG1` (8) || board profile id (32 bytes, ASCII, NUL padded) || u32 LE length of the app image || u16 LE signature length (1..72) || DER ECDSA P-256 signature, zero padded to 72 bytes. The signature is over SHA-256(app image || board id field || length field). So the app image is the first `size − 118` bytes.
- The node accepts the image only if: total SHA-256 equals `sha`, the board id is its own build profile, the ECDSA signature verifies with the public key built into the firmware, and `esp_ota_end` validates the app image. Then it sets the boot partition and restarts.
- Rollback: `CONFIG_BOOTLOADER_APP_ROLLBACK_ENABLE` (S3 build). A new image marks itself valid only after Wi-Fi has been up, with the control socket listening, for 30 s without a break; a reset before that boots the old image. This proves that the new image can be reached for the next update, nothing more.
- The private signing key exists only on the host (`~/.config/borg/ota-signing.pem`, mode 0600); never in this repository. The public key is in the repository.
- No eFuse, no secure boot, no flash encryption (excluded by the flash approval).

## Consequences
- The node now reads one UDP socket. An attacker in the same network without the key can drop, delay or replay packets. Delay and loss release PTT through the watchdog; replays are refused by `nboot`, `snonce` and `seq`; a replayed opening `sub` can take the session away from the real host (denial of service), but cannot key.
- The open Wi-Fi network leaks audio (signed, not encrypted), as telemetry does today.
- Not proven: any of this on hardware. Stage A until bench evidence.
