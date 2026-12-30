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
  - `cmd=ota port=<1..65535> size=<n> sha=<64 hex>`: fetch an image, see OTA. Refused while keyed or in clone mode.
  - **Clone mode (firmware 0.6.11, #6; amendment 1 below):**
    - `cmd=cl_on`: accepted only while PTT is released and no OTA runs.
    - `cmd=cl_tx gap=<0..50> hex=<2..128 hex>`: 1 to 64 bytes to the radio's data input, with `gap` ms after each byte (0: back to back). The host sends at most 32 per line. Refused outside clone mode.
    - `cmd=cl_off`: back to PTT.
- Wi-Fi down, socket error or a new boot: PTT released (a lock after the maximum (16 s up to firmware 0.6.7, 185 s from 0.6.8) or during OTA stays), session and audio peer dropped.
- Every press = GO (ADR-0014) stays: the host sends `ptt_k` only while an operator holds the button.

### Clone datagram, node → host (text, one line; firmware 0.6.11, #6)
`BORG/1X node=<node> nboot=<8 hex> hboot=<8 hex> snonce=<8 hex> seq=<n> hex=<2..128 hex> mac=<64 hex>`
- Bytes the radio sent on its TXD while the node is in clone mode. They go only to the session host, and the MAC is as for `BORG/1C`. `seq` is a per-boot counter of the node, and the host accepts only a newer one. Outside clone mode the bytes stay `BORG RXD` telemetry lines.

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

## Amendment 1 (2026-12-29): clone mode on the K1 data line (#6)
- **The pin:** The radio's data input shares BLAU with PTT. On `cl_on` the PTT task releases PTT and hands the pin to UART1 TX at 9600 8N1. Before that the pin is set to open drain, so it never drives BLAU and the radio's pull-up holds it high when idle. Every start bit pulls BLAU low, as a programming cable does.
- **Locks:**
  - While clone mode runs, `ptt_k` cannot key, and `ota` is refused.
  - The pin goes back to the released PTT output on `cl_off`, after 10 s without a clone command, and on link loss (`netctl_link_down`).
- **Use:** The host reads only (`borg.radio_clone`): the handshake, the ident block, the version block and (#207) the whole memory as CHIRP's raw image, stored on the host only. Writing to the radio's memory is not part of this amendment.
- **Scope:** This is the transport for #207 (CHIRP assimilation and K1 control): the clone channel over Wi-Fi and the read-only ident. #207 builds the CHIRP adapter, the full image read and the capability matrix on top of it, with no second radio path.
- **Release:**
  - The clone handshake sends bytes on BLAU. ADR-0013 and the K1 adapter page allow UART TX on BLAU only with the operator's TX GO and the guard (#5), and ADR-0014 condition 5 leaves this path out of the monitor release. So the release, the dummy-load rule and the tailnet question are the operator's decision, to be recorded in #6.
  - Until then the monitor offers the handshake only when started with `--k1-clone`, and the deploy template does not set it. Without the flag `POST /radio/ident` answers 403 and the page hides the button.
  - The firmware's `cl_*` commands need the signed session, as `ptt_k` does.

## Amendment 2 (2026-12-29): watchdog release is latched (firmware 0.6.12, #23)

- **Seen:** On 29.12.2026 at 12:52, while the operator held 1750 Hz from the tailnet page, BORG-01 released PTT several times with `reason=watchdog` (no `ptt_k` for 1 s) and keyed again on the next `ptt_k`. On air that is a chopped transmission. Whether the host stalled or Wi-Fi dropped the packets is not yet evidenced.
- **Decision:** A watchdog release now locks the node like `max` and `nosignal`: a later `ptt_k` does not key again until a `ptt_u` (button released) unlocks it. A gap therefore ends the transmission cleanly instead of re-keying.
- **Diagnosis:** The host counts keepalives that leave later than 0.5 s (`k_gaps`, `max_k_gap_s` in `/tx/status`) and logs them as a host stall. A watchdog release with no host gap points to the network.
- **Clone mode** reports `tx_bytes` (bytes the UART driver accepted) and `rx_bytes` (bytes received) when it ends (#6). `tx_bytes` > 0 does not prove the bytes reached GPIO17: in 0.6.9 the pin was cut from UART TX while the driver still accepted bytes. Only a level measurement or a loopback on the pin shows the output; `tx_bytes` = 0 does show that nothing was handed to the UART.
- **k_gaps** counts per transmission (reset when one starts), so a hold test reads cleanly.

## Amendment 3 (2026-12-30, proposed): TX audio over USB first, Wi-Fi as fallback (#23)

- **Context:** The operator asked that the transmit signal use USB whenever the node is plugged into the station computer, and Wi-Fi only without USB. The aim is to stop the choppy and garbled transmissions over Wi-Fi seen on 29.12.2026. On 30.12.2026 the operator confirmed that BORG-01 is connected over USB to the station computer through the board's USB-UART bridge (the console, UART0). The native USB port stays the host port for the sound card.
- **Transport:**
  - The console UART0 runs at **921 600 baud 8N1** from the firmware that brings this amendment. The ROM boot messages keep 115 200 baud, and flashing is unchanged (esptool sets its own rate).
  - The text lines `PTT K` and `PTT U` keep their meaning (ADR-0014).
- **Audio frame, host → node, binary, little endian.** It never starts with an ASCII byte, so text lines and frames can share the line:

| offset | size | field |
|-------:|-----:|-------|
| 0 | 2 | `0xA5 0x5A` (sync) |
| 2 | 1 | version 1 |
| 3 | 1 | type `T` |
| 4 | 4 | seq (u32, strictly increasing since the node's boot; a lower seq is dropped) |
| 8 | 2 | n = samples (u16, 1..320) |
| 10 | 2n | PCM S16LE mono, **16 000 Hz** |
| 10+2n | 2 | CRC-16/CCITT-FALSE over bytes 2..10+2n |

  - 16 kHz mono S16 is 256 kbit/s. At 921 600 baud (about 92 kB/s) the frames use about 35 % of the line, leaving room for the 5 Hz `PTT K` keepalives and the node's log lines in the other direction.
  - 16 kHz covers FM voice (about 3 kHz audio bandwidth) and the 1750 Hz tone with margin. The node upsamples to 48 kHz for the card (linear interpolation; a better filter is an optional improvement).
  - No MAC: the console is a local wire, as for `PTT K` and provisioning (ADR-0015). A frame with a wrong CRC is dropped and counted.
- **Same rules as `T` over Wi-Fi:** the node plays frames only while PTT is keyed. The watchdog (1 s without `PTT K`, latched until `PTT U`), `PTT_MAX_MS` and the no-signal release apply unchanged, whichever path keyed. One keying uses one path: while keyed over USB, Wi-Fi `T` is ignored, and the other way round.
- **Host selection:**
  - The monitor gets the node's console device with a lab allocation (JAR-JAR #15) and checks it: a `BORG HB` line, or the node's answer to a status line, within 2 s.
  - If the check passes, PTT and TX audio go over USB, otherwise over Wi-Fi as today. The page shows the path in use.
  - If USB fails during a transmission, the host does not switch paths in mid-transmission. The node's watchdog releases, and the next press uses the path that works.
- **Not in this amendment:** RX audio over USB (radio → host). The R datagrams stay on Wi-Fi. The operator's complaint was about the transmit side.
- **Stage:** A (code and tests). Bench checks need the lab allocation and are stage B with a dummy load or D with the TX release. Every keying still needs the single GO for each transmission (operator rule: every press is a GO).
