# BORG node firmware (#22)

`borg-node/` is the firmware skeleton for ESP32 nodes, built with ESP-IDF (ADR-0012), no fork.

## Boards and build profiles (#23)
Since the operator's cutover of 2026-12-28 ([#23](https://github.com/dh0kp/DH0KP-BORG/issues/23#issuecomment-8163679703)) BORG-01 is an **ESP32-S3 N16R8**; the former classic board went back to the pool (#144), its build profile stays. One source tree, one firmware; the build profile picks target, partition table and pins:

| Build profile | Board profile | Target | PTT (open-drain) | Radio TXD (UART1 RX only) | Flash layout |
|---|---|---|---|---|---|
| `borg-node-esp32s3-n16r8-ota` (BORG-01 now) | `ESP32-S3-N16R8` | esp32s3 | GPIO17 | GPIO18 | bootloader **0x0**, table 0x8000, otadata 0xd000, app 0x10000; 16 MB |
| `borg-node-esp32-classic-ota` (classic boards) | `ESP32-CLASSIC-4M-UFL` | esp32 | GPIO27 | GPIO35 | bootloader 0x1000, table 0x8000, otadata 0xd000, app 0x10000; 4 MB |

- **Pins:** `main/Kconfig.projbuild` (`BORG_PTT_GPIO`, `BORG_RXD_GPIO`, defaults = classic); `sdkconfig.defaults.esp32s3`, which ESP-IDF reads after `sdkconfig.defaults` for that target, sets 17/18, 16 MB flash, the S3 partition table and octal PSRAM. The build profile names its pin assignment (`pins`); `borg.build_profile.sdkconfig_problems` and `tools/build_firmware.sh` refuse a build whose sdkconfig defaults disagree with the profile's partition table or pins, and `tools/check_fw_log.py LOG BUILD.json` expects `gpio_out=ptt_od:<the profile's PTT GPIO>` and the board's chip model.
- **S3 console:** UART0 only (GPIO43/44, the USB-UART bridge "COM"); no secondary console on the native USB pins (GPIO19/20), which are reserved for the USB sound card as UAC host (not implemented yet).
- **S3 pins that are forbidden:** GPIO26–32 (flash), GPIO33–37 (octal PSRAM; the classic RXD pin 35 is one of them), GPIO19/20 (native USB), GPIO43/44 (console).
- **Not verified for the S3:** the reset state of GPIO17 and GPIO18 (pulls) and the levels on the K1 lines, the breakout labels, PSRAM mode, VBUS/5 V at the OTG port. The operator's wiring report is not an electrical acceptance; the radio stays off or K1 isolated until it is checked (#23).

## What it does
**Wiring:** PTT and RXD assume the K1 Adapter V1.1 (`hardware/boards/examples/borg-01-k1-adapter-v1.1.pins.json`, ADR-0013, #123): BLAU directly on GPIO27, keyed by pulling LOW. **Do not use this firmware with the earlier driver proposal** (`borg-01-k1-proposal.pins.json`: a transistor or optocoupler driver with its own pull-down, active HIGH); there it would never key, and the polarity assumptions would be wrong.

- **Boot report:** After each boot it prints one `BORG BOOT` line on UART0 (921600 baud from firmware 0.7.0, ADR-0019 amendment 3; 115200 before; the ROM boot messages stay at 115200), with firmware and IDF version, chip model, revision, cores, flash size and reset reason. It then prints one `BORG PART` line per partition.
- **Heartbeat:** Every 2 s it prints one `BORG HB` line with a counter, the uptime in ms and the free heap. All values are integers.

- **PTT (#30, operator decision 2026-12-26 „every press = GO“):** GPIO27 is open-drain and only pulled low (keyed) or released. It is keyed only while the host sends `PTT K` lines on UART0 at least every second; without one the firmware releases after 1 s (`BORG PTT off reason=watchdog`), and after the maximum `PTT_MAX_MS` in any case (`reason=max`, then locked until `PTT U`): 16 s up to firmware 0.6.7, 185 s from 0.6.8 (ADR-0014 amendment 3, #23; the host ends first, after 180 s). The radio's own TOT is set by the operator on the radio; ADR-0013 condition 2 allows at most 180 s since the operator's decision of 2026-12-29 (#23, 15 s before). From 0.6.10 the node also releases and locks a Wi-Fi keying after 25 s of T audio without signal (`reason=nosignal`, ADR-0014 amendment 4; the host ends after 20 s first). Boot and reset leave GPIO27 released. The host side is `tools/rx_monitor.py --tx-serial … --tx-device …` (`borg.radio_tx`).
- **Radio TXD sniffer:** UART1 receives on the RXD pin (GPIO35 classic, GPIO18 S3; 9600 8N1) and prints `BORG RXD … hex=…`. It gets a TX pin only in clone mode (from 0.6.11, ADR-0019 amendment 1, #6): then UART1 TX is routed to the PTT pin, open drain up to 0.7.4 and push-pull from 0.7.5 (ADR-0019 amendment 4, only while clone mode runs), PTT is locked, and the radio's bytes go signed to the session host as `BORG/1X`.

## Wi-Fi agent, stage 1 (#22, firmware 0.4.4)
- **Off until provisioned:** without settings in NVS the firmware does not start Wi-Fi (`BORG WIFI state=unprovisioned`, `radio=off`).
- **Provisioning only over USB:** `python3 tools/node_provision.py --port /dev/ttyUSB0` asks the operator for SSID and passphrase. The passphrase is not echoed and not stored on the host. It creates a random telemetry key in `~/.config/borg/node.key` (mode 600) and sends `PROV <ssid hex> <psk hex> <key hex>` on the console. The node stores this in NVS namespace `borg` and restarts. `--clear` (`PROV CLEAR`) erases the whole NVS partition: the factory reset of N6. Every `PROV` line first releases PTT and locks it until `PTT U`. The Wi-Fi driver keeps its copy in RAM only. The firmware prints only lengths, never the passphrase or the key. Nothing of this goes into the repository. If the passphrase is empty, too short or too long, the tool says so and sends nothing. An open network only with `--open` (0.4.4): the line then carries `-` in place of the passphrase, the node connects without encryption and says `auth=open`. Then anyone in range can read the telemetry and can pose as that network; the node still reads no socket.
- **Telemetry only:** station mode with reconnect backoff 1 to 32 s. Every BORG line (HB, PTT, RXD) also goes out as a UDP broadcast on port 47801, signed with HMAC-SHA256: `BORG/1 node=… boot=… seq=… <line> mac=…`. Receive it with `python3 tools/node_listen.py`. The receiver checks the signature and drops replays (`borg.node.telemetry`).
- **Nothing is controlled over Wi-Fi:** no socket is read. PTT stays on the USB console path with its 1 s watchdog. Without USB, no `PTT K` comes, so the firmware does not key. **A power bank does not remove the risk of ADR-0013:** if the ESP32 loses power (empty bank, pulled cable, a bank that switches off at low current), BLAU keys the radio up to its TOT, as with a host failure (ADR-0015).
- **Rules:** wire format, provisioning (re-provisioning only after `PROV CLEAR`, WPA2 or an explicitly open network) and limits (replays after a receiver restart, no encryption of the datagrams, NVS in clear text, timing with Wi-Fi not measured) are in ADR-0015.
- **Core registry:** on the host, `tools/node_bridge.py` turns the accepted telemetry into register and heartbeat for a telemetry-only module in the core (ADR-0017); the node itself is unchanged.
- **Not yet:** commands and PTT over Wi-Fi (that needs an ADR, the guard #5 and the operator's decision #30), and audio over Wi-Fi (I2S/ADC/DAC, which needs new wiring).

## What it never does
- **No Bluetooth** (`CONFIG_BT_ENABLED=n`). **Wi-Fi only after provisioning** (see above); unprovisioned the ESP32 itself emits no radio signal. (It still keys the connected transmitter over GPIO27 on `PTT K`, see above.)
- **No other outputs:** apart from the PTT pin (GPIO27 classic, GPIO17 S3; open drain, push-pull only while clone mode runs from 0.7.5), no GPIO is an output; no actuator.
- **No writes** to flash or eFuse outside NVS. NVS is written by a `PROV` line on the USB console (namespace `borg`: SSID, passphrase, telemetry key) and erased whole by `PROV CLEAR` or at boot when `nvs_flash_init` reports a full or newer-format partition. The Wi-Fi driver and the PHY calibration store nothing (ADR-0015).
- **No inbound network:** no socket is read; Wi-Fi only sends signed telemetry.

The log line says this too: `radio=off` (unprovisioned) or `radio=wifi`, and `gpio_out=ptt_od:27` (0.1.0: `gpio_out=none`). That text is fixed in the code: the log check confirms the string, not the property. The evidence for "no Wi-Fi before provisioning, only GPIO27 open-drain" is the source; a symbol check with `nm` was last run for 0.1.0 and not repeated for 0.3.x or 0.4.x. The ROM and the bootloader also drive pins at boot (strapping pins, GPIO1/3 for the console) independently of the app, so nothing may be connected to those pins.

## Build
The build runs in the official ESP-IDF container, pinned by digest. The repository is mounted read-only. The container has no network and no devices, and nothing is flashed.

```
BORG_BUILD_PROFILE=hardware/builds/borg-node-esp32s3-n16r8-ota.json \
BORG_IDF_IMAGE=docker.io/espressif/idf@sha256:<digest> bahn-schwer tools/build_firmware.sh [OUT_DIR]
```

- **Build profile:** `BORG_BUILD_PROFILE` (a `hardware/builds/*.json` of this repository); without it the classic profile is built. The target is passed to `idf.py` from the profile.
- **Partition table:** comes from the build profile, e.g. `hardware/boards/examples/esp32-s3-16m-ota.partitions.csv` for the S3.
- **sdkconfig:** `sdkconfig` and the build files go to `OUT_DIR`, not into the repository.

## Check a captured UART log
```
python3 tools/check_fw_log.py LOG
```

The check looks at the **last** boot in the log and compares it with the board profile and the partition table:
- chip revision and cores match the board profile (both read from the chip). Chip model and flash size are compared too, but they only show the build configuration: `model` is a constant for target esp32, and `esp_flash_get_size` returns the size from the image header, not the physical chip. The physical flash identity is checked with `esptool flash_id` before the flash;
- `radio=off` and `gpio_out` is `none` or `ptt_od:27` (fixed text, see above);
- reset reason only POWERON=1 or EXT=2; no `rst:0x`, Guru Meditation, Brownout, abort, Backtrace or Rebooting line after the last boot;
- partitions by name, type, subtype, offset and size; duplicate and extra partitions are problems, the pseudo partitions for bootloader and partition table (type 2 and 3) are skipped;
- missing or unreadable board profile fields are problems;
- at least 3 heartbeats, with no gap in the counter and 2 s ± 20 % apart.

Exit codes: 0 pass, 1 problems found, 2 unreadable input.

**What a pass shows:** that the board boots and reports. It is **not** evidence for RF, PTT, the guard, Wi-Fi or any pin.

## Flashing
For the S3 the flash layout starts at **0x0** (bootloader), not 0x1000; write exactly the four files of its build record with `esptool --chip esp32s3 … write_flash --flash_mode dio --flash_freq 80m --flash_size 16MB 0x0 … 0x8000 … 0xd000 … 0x10000 …`. Before writing, the board is identified by its stable local `/dev/serial/by-id` path from the lab allocation and by `esptool flash_id` (ESP32-S3, 16 MB); two S3 boards of the same type hang on the station computer, and the other one is not BORG's. Serial numbers and MACs stay local.

Flashing is covered by the operator's general flash approval of 2026-12-26 ([#23](https://github.com/dh0kp/DH0KP-BORG/issues/23#issuecomment-8100441686); before that each flash needed its own GO) and needs a lab allocation with the purpose of writing (JAR-JAR #15). **Before writing, check the four files against the SHA-256 in the table below** (`sha256sum -c`); a different file is not flashed. Exactly the four files of the flash layout below are written: bootloader (0x1000), partition table (0x8000), OTA data (0xd000) and app (0x10000), nothing else and no full erase. eFuses, secure boot and flash encryption are never touched.

## Build records, firmware 0.6.3 to 0.7.2 (2026-12-29/30, #23 and #6, PRs #206, #208, #216, #223, #227, #228 and #231)
Bench builds from the unmerged branch `fix/23-uac-ptx-fifo`, one per step of the audio and TX work in #23. Only the ESP32-S3 profile (`borg-node-esp32s3-n16r8-ota`) was built; no classic build was completed for these versions. Built in the pinned image (`--network=none`). Bootloader, partition table and otadata are identical to 0.6.1 and 0.6.2 (hashes in the 0.6.1 record). The signed OTA file is the app image followed by the 118-byte trailer (ADR-0019); its first bytes were checked to be identical to the app listed here.

| Version | Change | `borg-node.bin` (0x10000) size | App SHA-256 | Signed OTA file SHA-256 |
|---------|--------|------|-------------|-------------------------|
| 0.6.3 | USB FIFO biased to periodic OUT, playback endpoint MPS 200 | 920 448 | 8d10e316a1202d82b58f4ce6544e1424c97ace43601a26edd8d2e9a1baa88b10 | 3c4c703a5ff82c2e93b8712074828ac2d2b6e475eb939adcf505c6a388509f83 |
| 0.6.4 | 8 x 10 UAC ISOC URBs for capture | 920 464 | e1e2b42be37731ddd33fece06a5b32017c5d05dc008e0858208db72bd646171c | c8d124a5ee86866f7d08f645c6e9e286cd4b9b5eb6053f2b5f99b282ee3030d6 |
| 0.6.5 | `BORG UACDIAG` counters (patch to `uac_host.c`) | 920 688 | 02049acf88fa818290298563a5e707b7b6952498b14fab154368118b2269ed72 | cd3150d31b0f2159ce520c25870c1130ced5e8eda5eb867877504004b8a6d894 |
| 0.6.6 | USB host and UAC driver on core 1, priority 9 | 920 688 | f8a3429c70c2bea1b2be8daedbd222f557ab0e88fcaac8d28bb80a8d1608667b | 854f148a454523030635a17ada41783dbb11f9333f7c8495433e56555ad6a1dc |
| 0.6.7 | Wi-Fi without modem sleep | 921 072 | 2f23f35b185b33484c96bfa320dc4bf6f230eb5776e18d71ccc64c1c1fa94e39 | fddc316de014edb0170024a6966219d638530cca718ccad14c93dd39294fd81a |
| 0.6.8 | `PTT_MAX_MS` 185 000 (was 16 000) | 921 072 | 2e979d25b339db1f48086a4038bfd7fe495924ebff26cf9feb0bba585681acb2 | not produced (superseded by 0.6.10) |
| 0.6.10 | no signal for 25 s releases a Wi-Fi keying (`PTT_NOSIGNAL_MS`, 32-bit timestamp) | 921 344 | 873e538df801974558f9a78e815e35349f9211929c975f5ad2dd5ba923812eea | 7b1876683606b44b0d15a6be80e47ecbc7a45cdd35f2a06ef46705a1d012d6bc |
| 0.6.11 | clone mode on the K1 data line (#6, PR #208; UART TX open drain on the PTT pin, PTT locked) | 924 000 | 7da8b6837852c178acee7c41b2f449a63ad999078c2b9e68bae3d051c99c3f7d | 9688dd4337eeb12cb25e742bb800bc2baa69b3c76511665a477290e3795e1d8d |
| 0.6.12 | watchdog release latched until PTT U (#23); clone mode reports tx_bytes/rx_bytes at its end (#6) | 924 144 | 180e2bcc89408400e554174b1d54ec7aeba2c4bc2a4c48fc274f2f9e83016a1d | c2bb3378b5c360a686cb98db8759b0d8b2a749334a4655570d6f915bd9be3a49 |
| 0.6.13 | RX pull-up on the RXD pin only in clone mode, `rxd_level` in `BORG CLONE state=on` (#6; loop test BLAU–BRAUN) | 924 224 | 65c79040521b3881c22659a8b740b21220fec51fad2cd22e0a434f1cfe757b93 | a010eb44fe82aff52639d3fee59542fbf155b3e8e94bc06cde998d981230bdb7 |
| 0.7.0 | console 921600 baud; USB audio frames T/K/U (`conframe.c`), 16 kHz upsampled to 48 kHz; one path per keying; nosignal also for USB audio (#23, ADR-0019 amendment 3) | 925 920 | afa4041bc9c8421b928cc5a6d2f895abe1ff68b026afdf5cee042570b7351023 | 841527ad80805b450eed60d941c81ec358f525d35d14f88e95941f35a2321a49 |
| 0.7.1 | a U frame releases whatever its seq; a text `PTT K` does not refresh a keying over Wi-Fi or USB frames (review #227) | 925 936 | 712f311081c9b6731336e1b131a7a45d030867399ccf723fd5e4da9b9eb22a6e | 8739a6428d6b1bb89837e7bc9aa34d6f8a20978b6ce20272c1e5816c8acdc996 |
| 0.7.2 | one `BORG USBA` line after each transmission over USB frames: frames, samples, CRC errors, bad and cut frames, duplicates and late frames (bench evidence, #23) | 926 160 | eea0a50ab5d4c6823f228d505c5c0615b2d1d357339b56f003e55662410b0e13 | 96b33ff60c3a41ffb825f5f3cc7978485e7ee7d442fe3e482c92a83b2a409f3a |
| 0.7.3 | clone diagnostics: bytes forwarded at once (no wait for 32 bytes), `baud=` in `state=on`, `frame_err=`/`brk=`/`ovf=` in `state=off` (#6, PR #241) | 926 448 | cebb6b2e0b5fdb553865efd8633ef502a51a9aa1532f50a951da9b9741b1a6e4 | 568ae1efee17c8741bb016a8638260d0af98a0964c830b7bdd78c40b8a0ca61f |
| 0.7.4 | `BORG CLONE wave`: BLAU/BRAUN line picture of the first byte of the first two clone bursts (#6, PR #242) | 926 720 | 656a91a189bbb76fc2061fd72726d576b7bca1f53d294ed76c8edaabdf0df177 | ba74ff4aa154acac6c697712b938a33a78e0f1f701a9c1036326ca1cd095cc89 |
| 0.7.5 | BLAU push-pull while clone mode runs, open drain outside it (#6, ADR-0019 amendment 4, operator GO) | 926 720 | 143c0592b4fbe3b1affe1d3e7e13b4a5289089e1511b6687f7d0be528c8ae47e | 5cae6edfa8048e2728575ea7470ada7c4c9c15b38fece601fe419c3a07b16e28 |
| 0.7.6 | `BORG CLONE edges`: edge trace of BLAU/BRAUN over the first 1.5 s of a clone session, replaces `BORG CLONE wave` (#246, docs/radio/CLONE_TRACE.md) | 928 896 | f2de745236dfda6ae8604e05ba4b4e0f0ab569a2d1dbd3e240281af270220ea5 | b55c2e61cef5f10ff4d32b56b5980643b3e4f3b555addd25bf11b5a9f6c7994a |
| 0.7.7 | Audio state lines also as Wi-Fi telemetry; RX capture stream reopened after 3 s without frames, at most every 10 s (#23) | 929 392 | 09cdbb75c3cb278dd5b7a3301df3044b4f78d01ea66114ae4b5ff03df8a1a7af | 51993ae1b93b624fc47e319fe259fbfedd2d85634967b0290a699041bd5b2cc7 |
| 0.7.8 | Heartbeat carries the sound-card state: `aud=` (r capture, t playback, - none), `afr=` RX frames, `are=` stall reopens (#23) | 929 616 | 9272df62a385974c6c0f4657b292b6668d755bfdb48d85bc20c1debcb9a0cec9 | 31b9ddddccf223432ef34f2954c1d244b1486d688e9e22a4d0a8b04bc3ee0c97 |

**Bench:** 0.6.3 to 0.6.7 went onto BORG-01 (S3) one after the other by OTA over Wi-Fi as the signed files above; with 0.6.3 the operator keyed over the tailnet. These images were unreviewed and unmerged when they ran. Bench logs per version are still to be posted in #23; this record only fixes which files they were. 0.6.8 and 0.6.10 are built and were not put on the node. 0.6.9 was a bench build of the clone-mode branch (#6) on BORG-01 from about 06:30 (app 1b8384a44961c632ac2444961ae13cec796b20d470b9356cae657f76d35dcdb8, OTA 1dc1db2e54ac6b05a13c8ecc7e268d0197ee9dda2d16692ffe73c30fddca6b9b; its second gpio_set_direction cut UART TX from the pin, so clone mode could never send). 0.6.11 as recorded here is on BORG-01 by OTA since 29.12. about 08:40 and became valid (two earlier builds of 0.6.11 ran there before the review fixes); its clone mode is unused, and the monitor offers it only with --k1-clone. This is no acceptance. 0.6.12 is built and not yet on the node.

## Build record, firmware 0.6.2 (2026-12-29, ADR-0019, #203)
Change from 0.6.1: the node acks every `sub` in a session with the signed `BORG/1S` line. Bootloader, partition table and otadata are identical to 0.6.1. Built in the pinned image (`--network=none`), `Project build complete` for both profiles.

| Build | Offset | File | Size | SHA-256 |
|-------|--------|------|------|---------|
| ESP32-S3 (`borg-node-esp32s3-n16r8-ota`) | 0x10000 | borg-node.bin | 920 448 | 1626d1115a559106b6e4342433ce879d07f430d33fd6593eaf15ff08b9e8b3dc |
| ESP32 classic (`borg-node-esp32-classic-ota`) | 0x10000 | borg-node.bin | 828 080 | ccf7b94750be2d27a56dc7804128d3309c1354ddd2a40d13a2ad49541d0ea0ec |

**Bench:** On 2026-12-29 at 03:33, 0.6.2 went onto BORG-01 (S3) by OTA over Wi-Fi from the 0.6.1 image, as a signed file with SHA-256 `0d8828f66ff6e9fc3d5fc0529d8dfdf4daaab7bf47231397f8cac5219aeb1280`. The node reported `BORG OTA state=valid`. A host session without a sound card got 14 acks in 15 s, with one session and 0 rejected. The classic build is not flashed.

## Build record, firmware 0.6.1 (2026-12-29, ADR-0019)
Control, PTT, audio (USB Audio Class) and OTA over Wi-Fi, with a session nonce drawn by the node. Built in the pinned image (`--network=none`), `Project build complete` for both profiles.

**ESP32-S3, `hardware/builds/borg-node-esp32s3-n16r8-ota.json`** (PSRAM off, USB host with UAC and hubs, OTA rollback in the bootloader); `borg-node.bin` 920 448 bytes:

| Offset | File | SHA-256 |
|--------|------|---------|
| 0x0 | bootloader/bootloader.bin | ec48a0bc67e0f41478ba51b68311594416e91ffed1bad084ab6c9e3c1dfc916e |
| 0x8000 | partition_table/partition-table.bin | 3c3d4c8858fe7f3c28514e5a378f818bfab3e8c46166500530d2ef3445b9b063 |
| 0xd000 | ota_data_initial.bin | 7d2c7ac4888bfd75cd5f56e8d61f69595121183afc81556c876732fd3782c62f |
| 0x10000 | borg-node.bin | c3419ad9f3857167edeeea2c20e2c3ebb5adc3007ee128d3d96e4e7e577776c2 |

**ESP32 classic, `hardware/builds/borg-node-esp32-classic-ota.json`** (control, PTT and OTA over Wi-Fi; no USB audio, no rollback in the bootloader); `borg-node.bin` 828 064 bytes:

| Offset | File | SHA-256 |
|--------|------|---------|
| 0x1000 | bootloader/bootloader.bin | 49c3e924d7363fe529b7f2ef6b1490eaeb307d6fa747e9611af2d58071dab2ce |
| 0x8000 | partition_table/partition-table.bin | 02950cdff530958049631ea5715df4c3580ab7bfa59681b239b352772241b0c8 |
| 0xd000 | ota_data_initial.bin | 7d2c7ac4888bfd75cd5f56e8d61f69595121183afc81556c876732fd3782c62f |
| 0x10000 | borg-node.bin | 4cb0ac7ad1990e13e3bf23ddddbfb290cd84599f9817dff3f2d73e37553ff69b |

**Bench so far:**
- 0.6.0, the predecessor without the session nonce, was flashed on BORG-01 (S3) on 2026-12-29 at 00:14. The bootloader hash is the same as above. The boot log shows `fw=0.6.0`, `USB state=host mode=uac`, `AUDIO state=waiting`, PTT released, not provisioned (#23).
- 0.6.1 was flashed on BORG-01 over USB (2026-12-29, about 02:30); its OTA over Wi-Fi, the negative tests and the rollback are in #23. The classic build is not flashed.

## Build record and bench, firmware 0.5.1 for the ESP32-S3 (2026-12-28)
Like 0.5.0 below, but **PSRAM off** (`CONFIG_SPIRAM=n`) and version 0.5.1. `Project build complete`; `borg-node.bin` is 791 344 bytes. Bootloader, partition table and otadata are identical to 0.5.0.

| Offset | File | SHA-256 |
|--------|------|---------|
| 0x0 | bootloader/bootloader.bin | c8bb2eeb52bacabb5e70783a722e0974465d5ea898054444047115053de23b7e |
| 0x8000 | partition_table/partition-table.bin | 3c3d4c8858fe7f3c28514e5a378f818bfab3e8c46166500530d2ef3445b9b063 |
| 0xd000 | ota_data_initial.bin | 7d2c7ac4888bfd75cd5f56e8d61f69595121183afc81556c876732fd3782c62f |
| 0x10000 | borg-node.bin | d20dd3deff97798e09c153b262ab768ca4426918be9f2a55309fc69e9aaf7c6f |

**Bench, BORG-01 (ESP32-S3), 2026-12-28 23:20–23:40, lab allocation Nr. 8 (port of the BORG board, purpose flashing):**
- **Before writing:** `esptool --no-stub flash_id` gives ESP32-S3 (QFN56) rev v0.2, embedded PSRAM 8 MB, 40 MHz crystal, flash 1c/7118, 16 MB, quad. `sha256sum -c` of the files is OK. The distribution esptool 4.7.0 has no S3 stub, so it was written with `--no-stub` (each region is erased on its own; no full erase). eFuses untouched.
- **0.5.0** (four files from 0x0): each write `Hash of data verified`. The boot fails: the octal PSRAM is found (vendor AP, 64 Mbit, good-die pass), but `esp_psram: SPI SRAM memory test fail. 220807/262144 writes failed`, `cpu_start: External RAM failed memory test!`, then `rst:0xc (RTC_SW_CPU_RST)` in a loop. The app never started, so the PTT pin stayed in its reset state.
- **0.5.1** (app only at 0x10000, `Hash of data verified`): passive boot log, read only, nothing sent: `BORG WIFI state=unprovisioned`, `BORG BOOT fw=0.5.1 … model=9 rev=2 cores=2 … flash=16777216 reset=1 radio=off gpio_out=ptt_od:17 rxd=18@9600`, six partitions as in the table, `BORG PTT state=released`, `BORG RXD state=listening`, seven heartbeats 2 s apart. `tools/check_fw_log.py LOG hardware/builds/borg-node-esp32s3-n16r8-ota.json`: no problems.
- **Open:** the cause of the PSRAM failure (board QA; the second S3 of the lot was not touched), Wi-Fi, PTT and RXD on the S3, USB host. This is boot evidence only, no acceptance.

## Build record, firmware 0.5.0 for the ESP32-S3 (2026-12-28, local, not CI)
Build profile `borg-node-esp32s3-n16r8-ota`, same image and licence as below. `Project build complete`; `borg-node.bin` is 801 600 bytes, the smallest app slot 0x600000. A software build only, built once (reproducibility not repeated for this target). The sdkconfig of the build has `CONFIG_IDF_TARGET="esp32s3"`, `CONFIG_BORG_PTT_GPIO=17`, `CONFIG_BORG_RXD_GPIO=18`, `CONFIG_ESPTOOLPY_FLASHSIZE="16MB"`, `CONFIG_SPIRAM_MODE_OCT=y`, `CONFIG_ESP_CONSOLE_SECONDARY_NONE=y`, and `CONFIG_ESP_WIFI_NVS_ENABLED` not set. **Not flashed yet.**

`flash_args`: `--flash_mode dio --flash_freq 80m --flash_size 16MB`

| Offset | File | SHA-256 |
|--------|------|---------|
| 0x0 | bootloader/bootloader.bin | c8bb2eeb52bacabb5e70783a722e0974465d5ea898054444047115053de23b7e |
| 0x8000 | partition_table/partition-table.bin | 3c3d4c8858fe7f3c28514e5a378f818bfab3e8c46166500530d2ef3445b9b063 |
| 0xd000 | ota_data_initial.bin | 7d2c7ac4888bfd75cd5f56e8d61f69595121183afc81556c876732fd3782c62f |
| 0x10000 | borg-node.bin | 1aee6538dfa935b48c384c8d8ffaa1f33f8715957e127e917cc54d51a5354236 |

## Build record, firmware 0.5.0 for the classic ESP32 (2026-12-28, local, not CI)
Default build profile `borg-node-esp32-classic-ota`, built from the same tree as the S3 record above to check that the classic path is unchanged. `Project build complete`; `borg-node.bin` is 792 704 bytes; sdkconfig `CONFIG_IDF_TARGET="esp32"`, `CONFIG_BORG_PTT_GPIO=27`, `CONFIG_BORG_RXD_GPIO=35`, 4 MB, classic partition table. Bootloader, partition table and otadata are byte-identical to 0.4.3/0.4.4; only the app differs (version). Not flashed; the former BORG-01 classic board is back in the pool (#144).

| Offset | File | SHA-256 |
|--------|------|---------|
| 0x10000 | borg-node.bin | 72ce781cbe078a777d0fc6c9f774748124bebf011e3d5dede422f3184b65082f |

## Build record, firmware 0.3.1 (2026-12-26, local, not CI)

A software build only; on its own not evidence that the image works on BORG-01.

- **Image:** `docker.io/espressif/idf:v5.5.7`, pinned as `docker.io/espressif/idf@sha256:aa17bee083eb2dddc80b9e42303da1b37c2339cec539fcb38ebf32c5c3e5cafe`. It was pulled once with user rights, is used only to build and is not redistributed.
- **Licence:** registry entry `espressif-esp-idf` is `approved-for-simulation` (ADR-0005), Apache-2.0 (#124).
- **Result:** `Project build complete`. `borg-node.bin` is 181 328 bytes; the smallest app slot is 0x1E0000.
- **Reproducible:** for 0.3.0 two builds from the same sources (`CONFIG_APP_REPRODUCIBLE_BUILD=y`) gave byte-identical files. 0.3.1 (PTT task stack 4096, version) was built once; bootloader, partition table and OTA data are identical to 0.3.0, only the app differs.
- **Symbols:** not checked again with `nm` for 0.3.x. The map file lists `gpio_config` and `gpio_set_level` (PTT on GPIO27). The `esp_efuse_write*` sections that appear in it come from the linked efuse component; no BORG source calls them, and whether the linker kept them is not checked. No Wi-Fi or Bluetooth init is called in the sources.
- **Flash layout** (`flash_args`: `--flash_mode dio --flash_freq 40m --flash_size 4MB`):

| Offset | File | SHA-256 |
|--------|------|---------|
| 0x1000 | bootloader/bootloader.bin | 49c3e924d7363fe529b7f2ef6b1490eaeb307d6fa747e9611af2d58071dab2ce |
| 0x8000 | partition_table/partition-table.bin | 02950cdff530958049631ea5715df4c3580ab7bfa59681b239b352772241b0c8 |
| 0xd000 | ota_data_initial.bin | 7d2c7ac4888bfd75cd5f56e8d61f69595121183afc81556c876732fd3782c62f |
| 0x10000 | borg-node.bin | 6bdb86d6bb2c77e8b8d27b115991696d814be3a51a011c076e524ebbb67e96ae |

## Build record, firmware 0.4.4 (2026-12-27, local, not CI)
Same image, licence and flash layout as 0.4.3 below; only `wifi.c` changed (explicit open network). `Project build complete`; `borg-node.bin` is 792 704 bytes. A software build only, built once; the sdkconfig of the build has `CONFIG_ESP_WIFI_NVS_ENABLED` and `CONFIG_ESP_PHY_CALIBRATION_AND_DATA_STORAGE` not set. Bootloader, partition table and otadata are unchanged from 0.4.3.

| Offset | File | SHA-256 |
|--------|------|---------|
| 0x10000 | borg-node.bin | f0d584004f1bd2ac4c13a497f19089ac85d72deea05b84c188923f581d91ea2a |

## Build record, firmware 0.4.3 (2026-12-27, local, not CI)
Same image, licence and flash layout as 0.3.1 above. `Project build complete`; `borg-node.bin` is 792 480 bytes (with Wi-Fi, lwIP and mbedTLS). A software build only, built once; the sdkconfig of the build has `CONFIG_ESP_WIFI_NVS_ENABLED` and `CONFIG_ESP_PHY_CALIBRATION_AND_DATA_STORAGE` not set. (0.4.2, app 25a8ff03…, and 0.4.1, app 850df999…, were never flashed.)

| Offset | File | SHA-256 |
|--------|------|---------|
| 0x1000 | bootloader/bootloader.bin | 49c3e924d7363fe529b7f2ef6b1490eaeb307d6fa747e9611af2d58071dab2ce |
| 0x8000 | partition_table/partition-table.bin | 02950cdff530958049631ea5715df4c3580ab7bfa59681b239b352772241b0c8 |
| 0xd000 | ota_data_initial.bin | 7d2c7ac4888bfd75cd5f56e8d61f69595121183afc81556c876732fd3782c62f |
| 0x10000 | borg-node.bin | 06b8deb40f608a681dc2b8da6f252c221cdc7ec52e3fca9635fab79fc8e10947 |

**Bench, BORG-01, 2026-12-26 ~21:35, earlier build 0.4.0 (app 2533837f…, before the review of #130; it still had the `nvs_close` fault on an unprovisioned boot):** flashed under the general flash approval with a lab allocation for flashing. Before writing: `sha256sum -c` of the four files OK, chip identity checked (ESP32-D0WD-V3 rev v3.1, 4 MB). Each write: `Hash of data verified`. Passive boot log: `BORG WIFI state=unprovisioned`, `BORG BOOT fw=0.4.0 … radio=off gpio_out=ptt_od:27 rxd=35@9600`, `BORG PTT state=released`, `BORG RXD state=listening`, `BORG HB`; `check_fw_log` without findings. **Bench, BORG-01, 2026-12-27 10:20, 0.4.3 (app 06b8deb4…):** flashed with allocation Nr. 7 and the same checks, `Hash of data verified`; passive boot log `fw 0.4.3`, `BORG WIFI state=unprovisioned`, `radio=off`, `check_fw_log` without findings (#22). Provisioning failed on the host side before anything was sent: the operator's network is open, which 0.4.3 refuses; hence 0.4.4. **Not yet tested:** provisioning, Wi-Fi association, received telemetry.

**On BORG-01:** the first TX flash of 2026-12-26 used a development build, then also called 0.3.0 (app 40fed931…, before the RXD line was made one `printf`), see the bench report in #23. It is not this head; the version was raised to 0.3.1 so that the names differ. Since 21:35 BORG-01 runs the earlier 0.4.0 test build of the Wi-Fi branch (#22), not 0.4.3. 0.4.0 lets the Wi-Fi driver store its copy of SSID and passphrase in NVS; `PROV CLEAR` since 0.4.2 erases that too. The 0.1.0 skeleton build (app 8e049c11…) was not reproducible.

**Build profile:** `tools/build_firmware.sh` runs `tools/check_build.py` on `hardware/builds/borg-node-esp32-classic-ota.json` before the container starts. It also refuses to build when `sdkconfig.defaults` does not name the profile's partition table.
