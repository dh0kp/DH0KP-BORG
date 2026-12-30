# Clone edge trace (#246)

Firmware 0.7.6 records the edges on BLAU and BRAUN during a clone handshake. The record runs from the first request burst for 1.5 s, which covers all seven magic bytes with their gaps and the radio's one-second answer window. The host decodes the record as UART 8N1 at 9600 baud. With it the first faulty step can be named: request missing or garbled, answer present but not read, or real silence.

It replaces the 0.7.4 line picture (`BORG CLONE wave`). That picture covered only 1.25 ms of the first byte.

## What the node does

- **Recording:** in clone mode the first `cl_tx` burst arms a GPIO interrupt on both edges of GPIO17 (BLAU, request to the radio) and GPIO18 (BRAUN, radio TXD). The interrupt stores the time in µs and the new level, up to 1024 edges.
- **Output:** nothing is printed while it records. Afterwards, or at the end of clone mode, the node prints:

  ```text
  BORG CLONE edges n=<edges> ovf=<0|1> window_us=1500000 blau0=<level> braun0=<level>
  BORG CLONE edges part=<i>/<parts> d=<c><dt>,...
  ```

  `c` is `B`/`b` for BLAU rising/falling and `R`/`r` for BRAUN. `dt` is the time in µs since the previous edge.
- **Pins are only read:** no pull, no output and no level change. The interrupt is off outside the window. There is one record per clone session, and none at boot.

## Byte gap (fixed in 0.7.6)

CHIRP writes each magic byte separately and then sleeps 10 ms (`time.sleep(0.01)`). The node did the same with `vTaskDelay(pdMS_TO_TICKS(10))`. At 100 Hz FreeRTOS that is one tick, and the delay returns at the next tick boundary, anywhere from 0 to 10 ms. The gaps were therefore shorter than CHIRP's, and of random length.

From 0.7.6 the node waits one tick more, so each gap is 10 to 20 ms. The 0.7.4 line picture busy-waited after the first byte and printed its result before the gap. That stretched the first gap, and that code is gone too.

The trace shows the real gaps in `gaps_us`.

## What the host does

`tools/clone_trace.py` (module `borg.clone_trace`) reads any text that contains these lines and prints:
- the request bytes, with their gaps,
- the answer bytes,
- the latency from the end of the last request byte to the first answer byte,
- framing errors,
- the first step of the CHIRP order (`chirp/drivers/uv5r.py`, `_do_ident`) that is not met: request present, request equal to the expected magic, answer present, answer equal to ACK `06`.

The offline tests (`tests/test_clone_trace.py`) cover:
- both CHIRP sequences `50 BB FF 20 12 07 25` and `50 BB FF 01 25 98 4D`,
- silence, a single `00`, an echo, an ACK, a late answer and an answer cut off by the end of the window,
- a full and a short ident,
- framing error, interrupt jitter of ±15 µs, overflow and lost parts.

## Bench procedure (stage B, operator release required for each setup)

Each run needs the operator's release for that setup, per #246 "Freigabegrenze": dummy load, VOX off, audio and PTT control separated. Clone mode reads only, and nothing writes to the EEPROM.

1. Flash 0.7.6 by OTA. Check that the boot ID changes and that `node_listen` shows 0 lost frames.
2. Start the recording: `timeout 60 python3 tools/node_listen.py --seconds 50 > trace.txt`.
3. Meanwhile press "Kennung lesen" in the monitor once.
4. Decode: `python3 tools/clone_trace.py trace.txt`.

Read the result as follows:

| Result | Meaning, next step (#246 table) |
|---|---|
| BLAU empty or `request differs` | The request does not reach the plug pad as sent. Check the TX path and timing. |
| Request correct, BRAUN with bytes, host `rx_bytes=0` | The radio answers and the S3 drops it. Check RX routing, threshold and read window. |
| Request correct, BRAUN without edges | Silence at the S3 pad. Go on with P0.1 (level of BLAU without electronics) and P0.3 (independent cross-check). |
| `06` seen | Continue with ident and ACK. Success needs two separate runs (#246, acceptance). |

## Limits

- **Pads read as digital levels only.** The decoder sees 0 and 1, never the voltage in between. A level that never crosses the input threshold looks like silence. The oscilloscope (P0.1) is needed for that.
- **Interrupt latency of a few µs.** The bit is sampled in the middle (52 µs margin), so this does not matter at 9600 baud.
- **Only the first attempt.** The 1.5 s window holds the first attempt and the start of the second. A second clone session records again.
- **Stage A until a bench trace exists.** A simulated trace is not hardware evidence.
