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

- **Context:** The operator asked that the transmit signal use USB whenever the node is plugged into the station computer, and Wi-Fi only without USB ([#23 comment](https://github.com/dh0kp/DH0KP-BORG/issues/23#issuecomment-8217639970)). The aim is to stop the choppy and garbled transmissions seen over Wi-Fi on 29.12.2026. BORG-01 is connected through the board's USB-UART bridge, the console UART0. The native USB port stays the host port for the sound card. **Nothing here is bench-validated yet.** The line load below is calculated, not measured, and that UART0 RX keeps up with about 32 kB/s without flow control is still unproven.

### Line rate
- Firmware 0.7.0 and later run the console at **921 600 baud 8N1**. Up to 0.6.x it ran at 115 200 baud. The ROM boot messages keep 115 200 baud.
- Flashing is unchanged, because esptool sets its own rate.
- Every host tool that opens the console (`borg.radio_tx.SerialLink`, used by `tools/rx_monitor.py --tx-serial` and `tools/node_provision.py`) gets a `baud` setting:
  - Default `auto`: try 921 600 first. Without a line starting with `BORG ` within 2 s, try 115 200, for older firmware.
  - Audio frames are sent only at 921 600 baud. At 115 200 only the text lines of ADR-0014 are used, so PTT works over USB but audio stays on Wi-Fi.

### Opening the console
- On many ESP32 boards DTR and RTS drive EN and IO0 (auto reset). Linux raises both when a tty is opened, before the program can clear them. So opening the console can reset the node; on BORG-01 (CH343 bridge) it does, as seen at the bench on 29.12.2026 (`tools/node_provision.py` waits for the boot for that reason).
- A reset is safe: boot leaves PTT released (ADR-0014). But it ends a Wi-Fi session and any transmission.
- The host clears DTR and RTS right after opening, as `SerialLink` does today. It opens the console once when the monitor starts, not for each press.
- Its 2-s check passes only if no new boot (`BORG BOOT`, or a new `boot=` in the telemetry) follows the opening, so a check that reset the node is never taken as a working path. If the check saw such a boot, the host checks once more 5 s later on the console it keeps open, without opening it again; a second failure leaves Wi-Fi in use until the monitor restarts.

### Frames, host → node (binary, little endian)
| offset | size | field |
|-------:|-----:|-------|
| 0 | 2 | `0xA5 0x5A` (sync) |
| 2 | 1 | version 1 |
| 3 | 1 | type: `T` audio, `K` key/keepalive, `U` release |
| 4 | 2 | seq (u16, see below) |
| 6 | 2 | n = samples (u16; `T`: 1..320, `K`/`U`: 0) |
| 8 | 2n | `T` only: PCM S16LE mono, **16 000 Hz** |
| 8+2n | 4 | CRC-32 (IEEE, as zlib.crc32) over bytes 2..8+2n |

- **Load:** 16 kHz mono S16 is 32 kB/s. At 921 600 baud (about 92 kB/s) that is about 35 % of the line, leaving room for the keepalives and for the node's log lines going the other way.
- **Sample rate:** 16 kHz covers FM voice (about 3 kHz audio) and the 1750 Hz tone. The node upsamples to 48 kHz for the card by linear interpolation; a better filter is an optional improvement.
- **No MAC:** the console is a local wire, as for `PTT K` and provisioning (ADR-0015).

### Framing rules on the node
The node reads the console with four states:
- **LINE**, at the start of a line. A `0xA5` begins a frame. Any other byte begins a text line.
- **TEXT:** bytes up to `\n` form a text line, handled as today (`PTT K`, `PTT U`, `PROV …`). A line cut off for 20 ms without `\n` is dropped and counted (`cut_line`); the state returns to LINE, so a broken line never swallows the next frame.
- **FRAME:** after sync, version, type and `n`, exactly 2n + 4 more bytes are read. **No byte inside a frame is ever read as text.** A complete frame with the right CRC is used; the state returns to LINE.
  - **Timeout:** if no byte arrives for 20 ms inside a frame (an unplugged cable, a host crash, lost bytes), the partial frame is dropped and counted (`cut_frame`), and the state returns to LINE. A cut frame therefore never swallows the next text line.
  - At 921 600 baud the bytes of one frame follow each other within microseconds. The host writes a frame in one piece, so 20 ms of silence inside a frame never happens in normal operation.
- **HUNT:** entered on a wrong second sync byte, an unknown version or type, `n` out of range, or a CRC error. The frame is dropped and counted (`crc_err`, `bad_frame`).
  - In HUNT **no text line is accepted**. The node discards bytes until it finds `0xA5 0x5A` and tries a frame from there, starting at the byte after the old sync. Bytes are not skipped by the bad `n`.
  - HUNT also ends after 20 ms without a byte on the line (UART idle): the state returns to LINE.
  - **How the node measures the 20 ms:** it polls the console every 10 ms (one FreeRTOS tick). The 20 ms check runs only on a poll that finds no byte, against the time of the last poll that found bytes. A poll that comes late and finds bytes in the UART buffer is no gap, because the bytes arrived in time and the task was late. The Python reference (`borg.node.usbframe.FrameParser.feed`) does the same: an empty read is the quiet poll.
  - While the host sends frames it sends **K and U only as frames, never as text**, so a lost text line cannot hide in audio.
- A wrongly accepted frame needs the sync, a valid header and a matching CRC-32, about 2^-32 per try. Even then a `K` keys only a node that is not locked (watchdog, max and nosignal still lock until U). The watchdog releases 1 s after the last good `K` in any case.

### Sequence numbers
- A u16 per keying.
- The host starts at 0 with the first frame of a press and counts every frame, whatever its type.
- The node resets its expectation when PTT goes from released to keyed over USB, and when a `U` frame or line arrives.
- **Reset points**, after which the node is in the state "no frame seen yet":
  - PTT goes from released to keyed over USB,
  - a `U` frame or `PTT U` line arrives,
  - any release (watchdog, max, nosignal, link),
  - boot.
- In the state "no frame seen yet" the first frame is accepted whatever its seq and sets `last`.
- After that a frame is accepted only with seq > last, compared mod 2^16 with a window of 2^15: seq − last mod 2^16 must be between 1 and 32 767. A frame with an equal seq is a duplicate, one with a lower seq is late; both are dropped and counted.
- At 50 audio frames plus 5 keepalives a second, a transmission of at most `PTT_MAX_MS` = 185 000 ms (ADR-0014 amendment 3) needs about 10 200 numbers, so no wrap happens within a keying. The window of 2^15 would last about 595 s at that rate; a later raise of `PTT_MAX_MS` above that needs this rule revisited.
- A host restart without a node boot starts a new press at 0. The node has reset at the last U, or at the watchdog release, which also clears the expectation.

### Same rules as `T` over Wi-Fi
- The node plays frames only while PTT is keyed.
- The watchdog (1 s without `K`, latched until `U`), `PTT_MAX_MS` and the no-signal release apply unchanged, whichever path keyed.
- One keying uses one path: while keyed over USB, Wi-Fi `T` and `ptt_k` are ignored, and the other way round. **A release works on every path:** a Wi-Fi `ptt_u`, a `U` frame, a `PTT U` line, link loss and every local release end the keying, whichever path keyed. A `U` frame is never dropped by the seq rule (firmware 0.7.1). A text `PTT K` while keyed over Wi-Fi or USB frames is ignored like any key from another path.
- **Line end (firmware 0.7.0):** only `\n` ends a text line; `\r` is ignored wherever it is. Before 0.7.0 a lone `\r` ended a line too. The host tools send `\n`.

### Host selection
- The monitor uses the node's console only with a lab allocation (JAR-JAR #15) and the 2-s check above at 921 600 baud.
- **The check as built (`borg.node.txpath.check_console`, `tools/rx_monitor.py --tx-usb TTY` with `--tx-node`):** the node prints its heartbeat every 2 s on the console and over Wi-Fi, so the window is 3 s, not 2 s, to see at least one. It passes only if a console heartbeat `BORG HB n=N` matches the last heartbeat number of the node over Wi-Fi within 2. This shows that the console belongs to the same node, not to another board on the bench. A `BORG BOOT` on the console or a new boot over Wi-Fi in the window counts as a boot; then the one second look follows after 5 s.
- If the check passes, PTT and TX audio go over USB, otherwise over Wi-Fi as today. The page shows the path in use.
- **Release on every path, host side too:** `PathLink` sends each `PTT U` over the path that keyed and also over the other one. A failure of the other path is ignored, because a path that is down cannot be keyed either.
- If USB fails during a transmission, the host does not switch paths in mid-transmission. The node's watchdog releases, and the next press uses the path that works.

### Not in this amendment
- RX audio over USB (radio → host). The R datagrams stay on Wi-Fi, since the complaint was about the transmit side.

### Kind of each requirement (ADR-0016)
- **Legal requirement:** a valid TX release for every transmission (licence conditions; ADR-0013, #30).
- **Operator contract:**
  - USB first, Wi-Fi as fallback ([#23 comment](https://github.com/dh0kp/DH0KP-BORG/issues/23#issuecomment-8217639970)).
  - Every press is a GO.
  - The watchdog, `PTT_MAX_MS` and nosignal limits (ADR-0014 amendments 3 and 4, operator decisions in #23).
  - The lab allocation for USB devices (JAR-JAR #15).
- **Voluntary quality standards:**
  - 921 600 baud and 16 kHz S16.
  - CRC-32 and the framing states.
  - The seq rules and counters.
  - Clearing DTR and RTS, and the 2-s check.
  - One path per keying.

### Stage
- A: code and tests.
- B: bench checks with a dummy load and the lab allocation.
- C: not planned here. No measurement without free radiation is part of this amendment; an audio level check into a dummy load would be one.
- D: on air with the TX release. Every keying still needs the single GO for each transmission (operator rule: every press is a GO).

## Amendment 4 (2026-12-30): clone mode drives BLAU push-pull (#6)
- **Change:** From firmware 0.7.5 the pin is push-pull while clone mode runs. It is set high first and then handed to UART1 TX, so BLAU is driven to 3.3 V between bits instead of resting at the radio's pull-up. Amendment 1's "never drives BLAU" holds outside clone mode only.
- **Why:** On the bench (30.12.2026) BLAU rested at 1.25 V, the radio's own pull-up, so with open drain every high bit had that level. A programming cable drives the line actively to 3.3 V or 5 V. Operator GO for the A/B test on 30.12.2026.
- **Condition:** BLAU idles at no more than 3.3 V (operator measured 1.25 V). With a radio whose line sits higher, push-pull must not be used.
- **Unchanged:**
  - Outside clone mode the pin is open drain and released, as in the PTT design (ADR-0013); `clone_detach` restores it on `cl_off`, after 10 s without a clone command and on link loss.
  - High is the released state, so driving it high never keys. Every start bit still pulls BLAU low, as before and as a cable does.
  - PTT is locked while clone mode runs.
- **Evidence:** at the radio's plug BLAU reads just under 3 V (meter average) during the handshake with 0.7.5. The radio (BFB298) still did not answer; push-pull alone did not explain the missing ACK. Whether push-pull stays is the operator's decision after the next bench runs (#6).
- **Stage:** B, dummy load, read only.
