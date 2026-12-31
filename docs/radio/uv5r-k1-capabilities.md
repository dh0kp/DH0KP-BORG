# UV-5R family: what the K1 serial interface can do (#207, section B)

Status: **research, stage A** (ADR-0016), with stage B bench results on the operator's unit (dummy load). Bench-verified are only the read-only ident, the version block and the full image read (30.12.2026, #246) and the upload of an unchanged image (31.12.2026, #6). A write with changed content, channel edits, live control and RF are not bench-verified. Writing this page used no radio, serial port or RF.
Data: `contracts/radio/uv5r-k1-capabilities.v1.json` (checked by `tests/test_radio_capabilities.py`).

## Scope
- **Device:** Baofeng UV-5R family as covered by CHIRP's `uv5r.py` (`BaofengUV5R`, a `CloneModeRadio`, 9600 baud). The operator's unit is a **UV-5R++**. The read-only ident on the bench gave the version `HN5RV011` (30.12.2026, #246). "UV-5R++" is a seller name, not a CHIRP model. The model name alone does not prove protocol or level compatibility.
- **Firmware variants named in CHIRP** (at the pinned commit, `BASETYPE_*` lists): UV-5R prefixes `BFS`, `BFB`, `N5R-2`/`N5R2`, `N5RV`, `BTS`, `D5R2` and more; BF-F8HP `BFP3V3 F`, `N5R-3`/`N5R3`, `F5R3`, `BFT`; UV-82X3 `HN5RV01`. CHIRP's driver warns that the maker keeps changing firmware in ways that are hard to track.
- **Out of scope:** opening the radio, internal keypad/display/RF-chip access, firmware flashing. The one public "full control" UV-5R project found removed the MCU and drove the RF chip over I²C (hackaday-2013: [Hackaday 2013](https://hackaday.com/2013/02/28/hacking-a-ham-radio/)). That is an internal modification.

## Sources
| Id | Source | Applies to | Kind |
|---|---|---|---|
| chirp-uv5r | [CHIRP `uv5r.py` @ fcfe966d](https://github.com/kk7ds/chirp/blob/fcfe966d4b2f2bcea3174370fb58afa0f3b89449/chirp/drivers/uv5r.py) | UV-5R driver and subclasses (BF-F8HP, UV-82, UV-6 ...) | derived from code |
| chirp-common | [CHIRP `chirp_common.py` @ fcfe966d](https://github.com/kk7ds/chirp/blob/fcfe966d4b2f2bcea3174370fb58afa0f3b89449/chirp/chirp_common.py) | `CloneModeRadio` vs `LiveRadio` base classes | derived from code |
| chirp-supported | [CHIRP supported radios](https://chirpmyradio.com/projects/chirp/wiki/Supported_Radios) | UV-5R, BF-F8HP, UV-82 listed without a "live mode" entry (TH-D72, TS-480 have one) | documented |
| chirp-list-2014 | [chirp_users, "UV-5r Serial Protocol & Commands", 19 Apr 2014](https://lists.chirpmyradio.com/hyperkitty/list/users%40lists.chirpmyradio.com/thread/I423JCFORNEAORGT6WDIM5A4KVBMJGV4/) | UV-5R, firmware not named. Reply by the CHIRP UV-5R driver maintainer: no remote control from the serial port, only clone (download/upload of channels and settings) | statement |
| chirp-issue-5193 | [CHIRP issue #5193](https://chirpmyradio.com/issues/5193) | UV-5RA, BFB-307: upload stopped about a third of the way, radio rebooted and kept its previous settings | user report |
| miklor-technical | [miklor.com UV technical](https://www.miklor.com/COM/UV_Technical.php) | Plug pinout: RX data (to the radio) on the 3.5 mm sleeve together with mic− and PTT; TX data on the 2.5 mm ring | community documentation |

Also seen, no new capability: [bogde/uv5rtool](https://github.com/bogde/uv5rtool) (dump/upload only, tested on BFB297/BFB298), [casebeer/baoclone](https://github.com/casebeer/baoclone) (clone tool). No Hamlib backend for any Baofeng handheld was found. No CHIRP issue asking for or describing UV-5R live/CAT control was found.

## Matrix
Statuses: `documented`, `implemented-simulated` (in BORG, tested against a fake radio), `bench-verified` (a recorded bench run on the operator's unit exists and is linked in the row; it covers only what that run did), `not-supported-per-sources`, `not-evidenced` (no source either way).

| Function | Class | Status | Sources | Notes |
|---|---|---|---|---|
| Ident (magic, 8/12-byte ident) | clone read | bench-verified | chirp-uv5r `_do_ident`, `src/borg/radio_clone.py` | Read only. Bench 30.12.2026, two separate runs over BORG: [#246](https://github.com/dh0kp/DH0KP-BORG/issues/246#issuecomment-8234964670). |
| Firmware version block | clone read | bench-verified | chirp-uv5r `_get_radio_firmware_version`, `radio_clone.py` | Block 0x1EC0. Bench 30.12.2026, `HN5RV011`, read twice: [#246](https://github.com/dh0kp/DH0KP-BORG/issues/246#issuecomment-8234964670). |
| Full image read | clone read | bench-verified | chirp-uv5r `_do_download`, `radio_clone.py` | Main 0x0000–0x17FF, aux 0x1EC0–0x1FFF. Bench 30.12.2026, 104 blocks: [#246](https://github.com/dh0kp/DH0KP-BORG/issues/246#issuecomment-8235812759); a second unchanged read gave the same sha256: [#252](https://github.com/dh0kp/DH0KP-BORG/issues/252#issuecomment-8236661045). |
| Image decode to channel list | clone read | implemented-simulated | `src/borg/radio_image.py` | Offline, `live: false`. |
| Unchanged image upload | configuration write | bench-verified | chirp-uv5r `_do_upload`, `radio_clone.py` `upload_unchanged` (#273), monitor path (#282) | Only an image byte-identical to the radio's memory. Bench 31.12.2026, dummy load: 382 blocks written and acknowledged, verify read byte-identical: [#6](https://github.com/dh0kp/DH0KP-BORG/issues/6#issuecomment-8250632103). Changes nothing in the radio. |
| Image write with changed content | configuration write | documented | chirp-uv5r `_do_upload`, chirp-issue-5193 | Not in BORG, not bench-tested. Separate operator release only. |
| Channel memories (RX/TX, offset, tones, bandwidth, power, name, skip) | configuration write | documented | chirp-uv5r | Via clone write. |
| Stored VFO/MR mode, MR A/B channel, VFO A/B frequency | configuration write | documented | chirp-uv5r (work mode settings) | Stored values. Whether the radio applies them without a power cycle: not evidenced. |
| Squelch level setting | configuration write | documented | chirp-uv5r (`squelch`) | Stored value. |
| Active channel / VFO read | live read | not-supported-per-sources | chirp-list-2014, chirp-common, chirp-supported | An image shows stored values, not a confirmed live state. |
| Active channel / VFO change | live control | not-supported-per-sources | same | Only as a configuration write. |
| RX frequency read / change | live | not-supported-per-sources | chirp-list-2014, chirp-common | |
| Squelch, power, band, mode live | live control | not-supported-per-sources | chirp-list-2014, chirp-common | |
| RSSI / S-meter | live read | not-evidenced | – | No source names one. |
| Carrier / squelch status | live read | not-evidenced | – | BORG can only infer activity from RX audio. |
| TX state read-only | live read | not-evidenced | – | |
| PTT over UART | tx | not-supported-per-sources | chirp-uv5r, chirp-list-2014, miklor-technical | No PTT command anywhere. The data input shares the contact with PTT, so line activity can key the radio electrically (see `radio_clone.py`, ADR-0019 amendment 1). Never to be tried. |

**Separation.** *Live control* (normal operation, independent readback, no clone): nothing evidenced for any variant found. *Configuration change*: clone write of the whole image, documented in CHIRP. BORG implements only the write of an unchanged image (bench-verified, it changes nothing); a write with changed content is not implemented in BORG. *Not supported / not evidenced*: everything in the live rows. The negative finding rests on CHIRP's driver design and one 2014 maintainer statement. It does not cover every firmware sold since, so it is not a proof of "impossible" for the UV-5R++.

## Model identification is ambiguous (#252)
For a raw 0x1948 image, CHIRP's `model_match` (chirp-uv5r at the pinned commit) checks the firmware field for a **substring** from each class's `_basetype`. `chirp.directory.get_radio_by_image` then takes the first class that matches, in registration order.

The operator's unit reads `HN5RV011` (bench 30.12.2026, #246). That string fits three registered models:

| Model | Matching substring | Handshake magics |
|---|---|---|
| UV-5R (`BaofengUV5RGeneric`) | `N5RV` | `UV5R_MODEL_291`, `UV5R_MODEL_ORIG` |
| BF-F8HP | `N5RV` | include `UV5R_MODEL_291` |
| Radioddity UV-82X3 | `HN5RV01` | `UV5R_MODEL_UV82` |

A plain `BFB298` fits only the UV-5R.

The unit answered the `UV5R_MODEL_291` magic. Whether it also answers `UV5R_MODEL_UV82` has not been tested.

`borg.radio_image.candidates()` lists every class that fits, with the substring, the class's magics and, if a magic is given, whether it agrees with the handshake. `decode()` never picks silently: when more than one model fits, it narrows by the answered magic if one is given, and otherwise refuses with the list. The model must then be named explicitly. The CLI shows the same with `tools/radio_image.py IMAGE --candidates [--magic HEX]`.

A firmware string alone proves neither a third RF stage nor separate PTTs nor extra TX ranges (#252).

### Test window: one change per step (#252)
`tools/radio_image.py FIRST.img --sequence NEXT.img …` compares images in the order they were read. It needs no CHIRP. For each step it reports:
- every changed byte, with its offset, its radio address and old and new value as bits, MSB first;
- the changed bit numbers (7 is the MSB, which is the first field in CHIRP's bitwise notation);
- whether the image equals an earlier one, which shows a change was fully undone.

The monitor names its images with a UTC timestamp, so sorting the file names gives the read order. The images stay on the host. Only addresses, bits and field names are published.

Bench 30.12.2026 with `HN5RV011`:

| Change | Result |
|---|---|
| none (a second read) | the same sha256, so the read is reproducible |
| VFO A frequency −25 kHz | 2 bytes at 0x0F0C–0x0F0D, BCD digits 5–6 of `vfoa.freq` |
| VFO A power HIGH → LOW (the menu offers two levels) | bit 7 of 0x0F1F, `vfoa.txpower`; `txpower3` unchanged |

Each change, once undone, gave the original sha256 again.

## Clone mode side effects (sourced only)
- CHIRP tells the user to switch the radio off, plug in the cable, switch on (volume possibly at 100 %) and tune to a channel without activity before download or upload (chirp-uv5r `get_prompts`). This implies that RX activity can disturb the clone; it does not say what the radio does with RX audio during clone.
- An aborted upload made one UV-5RA (BFB-307) reboot with its previous settings (chirp-issue-5193, user report).
- Whether normal operation stops during clone, whether RX audio stays on K1, how long the radio stays in clone mode after the last byte, and whether a power cycle is needed after download or upload: **not evidenced**.

## Fallback
CHIRP channel plan (read, decode, diff and, after a separate release, write) + manual channel selection on the radio + the existing K1 audio and guarded PTT path (#23, #5). BORG shows the radio's state as configuration only, never as live telemetry, and offers no fake CAT (#207 C).

## Open bench questions (stage C, need a recorded bench GO)
1. Exact ident and firmware string of the UV-5R++ (read-only ident, #6). Answered: version `HN5RV011` (bench 30.12.2026, #246).
2. During and after a read-only download: does the radio keep receiving, is RX audio present on K1, does the display change, does it return to normal by itself or need a power cycle? Duration.
3. Does the downloaded image reflect the channel or VFO frequency set on the keypad just before (that is, does the radio store its current state)? This would be a configuration snapshot, still not live control.
4. After a controlled write (separate release, diff, backup, readback): which settings take effect without a power cycle?
5. Electrical: does the clone traffic on the shared data/PTT contact key the transmitter under the node's open-drain setup? Check with TX isolated into a dummy load and no free radiation.

## Unchanged upload (#6, operator decision 2026-12-31)

The operator released one upload test: the unchanged image written back over K1, with a dummy load (stage B). `radio_clone.upload_unchanged(link, image)` is the only write in the module:

- In one clone session it does the handshake and a full read as `download()` does. The radio's ident must equal the image's first 8 bytes, and the memory read must equal the image byte for byte. On any difference it raises `CloneError` and writes nothing.
- It then sends CHIRP's write frames `X addr_hi addr_lo 0x10` + 16 bytes for the default main ranges only (image offsets 0x0008–0x0CF8, 0x0D08–0x0DF8, 0x0E08–0x1808). The gaps at radio 0x0CF0–0x0CFF and 0x0DF0–0x0DFF are never written, and the aux block (settings, band limits, version) is not written at all.
- Each block must be answered with 0x06; the first missing ack stops the upload. Every byte written equals the byte already in the radio, so an abort leaves the memory as it was.
- Verify afterwards with a fresh download: its sha256 must equal the image's.

This is stage A code with a simulated radio in `tests/test_radio_clone.py`. Nothing here changes the radio's settings or frequencies. The bench run of 31.12.2026 is below.

### From the monitor

`tools/rx_monitor.py --k1-clone` offers the upload next to "Speicher sichern". It adds two endpoints, an image list and the upload; their paths are in `tools/rx_monitor.py` and are not repeated on the public site. Without `--k1-clone` both answer 403.

- The image list (GET) lists the newest 10 saved images in the private image directory as file name, the sha8 from the name and the size. It never returns content, and it leaves out symlinks and names that do not match.
- The upload (POST, the file name as the `file` parameter) returns 403 without the release, then 409 while a transmission runs or another clone action holds the lock. It returns 400 when the name does not fully match `\d{8}T\d{6}Z-[0-9a-f]{8}\.img`. It also returns 400 when the image directory or the file is a symlink (opened with `O_NOFOLLOW`), when the file is not a regular file, when it does not have exactly 0x1948 bytes, or when its sha256 does not start with the sha8 in its name.
- It then calls `upload_unchanged`. Only after a successful upload, and a pause of 3 s (`VERIFY_PAUSE_S`, an assumption, not measured), it reads the radio again with a fresh `download()` in a second clone session. That verify image is saved like "Speicher sichern" does, as evidence of the memory after the write; `verify_file` names it.
- The JSON answer has `file`, `ok`, `written_blocks`, `sha256` (of the image), `verify_sha256`, `verify_ok`, `verify_file` and `error`. `ok` is true only when the upload succeeded and `verify_sha256` equals `sha256` (HTTP 200, otherwise 409). If the upload is refused or stops, `written_blocks` is null; how many blocks went out before is in `error`. The node log shows the steps and one line `HOST CLONE Upload {…}`.
- The page asks with `confirm()`, naming the file, before it posts, and shows the result: blocks written and whether the verify read is byte-identical.

### Bench test (stage B, operator at the radio)

1. Connect the dummy load to the radio's antenna socket. Start the monitor with `--k1-clone`.
2. Press "Speicher sichern" and wait for the `HOST CLONE Abbild` line with `"ok": true`.
3. Choose that image (newest first) in the selector and press "Unverändert zurückschreiben (nur bytegleich, Dummy-Load!)". Confirm the dialog.
4. Expect `verify_ok` true, `written_blocks` 382 and the same sha256 for image and verify image. Record the hardware revision, the result line and the node log in #6.

**Result 31.12.2026** (operator at the radio, dummy load, [#6](https://github.com/dh0kp/DH0KP-BORG/issues/6#issuecomment-8250632103)): `ok` true, `written_blocks` 382, the node's UART counters show `frame_err` 0. The verify read took 104 blocks in 19.0 s with none requested again, and its sha256 equals the image's. Nothing changed on the radio. A second press right after got 409 busy, the clone lock. This verifies only the unchanged upload; it says nothing about a write with changed content, channel edits, live control or RF.

If the radio was changed on the keypad between steps 2 and 3, the upload writes nothing and reports the number of differing bytes. If the verify read gets no answer (for example, the radio is still busy after the write), press "Speicher sichern" again and compare its sha256 with the image.
