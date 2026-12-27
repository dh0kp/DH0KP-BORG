# BORG node firmware (#22)

`borg-node/` is the firmware skeleton for ESP32 nodes, built with ESP-IDF (ADR-0012), no fork.

## What it does
**Wiring:** PTT and RXD assume the K1 Adapter V1.1 (`hardware/boards/examples/borg-01-k1-adapter-v1.1.pins.json`, ADR-0013, #123): BLAU directly on GPIO27, keyed by pulling LOW. **Do not use this firmware with the earlier driver proposal** (`borg-01-k1-proposal.pins.json`: a transistor or optocoupler driver with its own pull-down, active HIGH); there it would never key, and the polarity assumptions would be wrong.

- **Boot report:** After each boot it prints one `BORG BOOT` line on UART0 (115200 baud), with firmware and IDF version, chip model, revision, cores, flash size and reset reason. It then prints one `BORG PART` line per partition.
- **Heartbeat:** Every 2 s it prints one `BORG HB` line with a counter, the uptime in ms and the free heap. All values are integers.

- **PTT (#30, operator decision 2026-12-26 „every press = GO“):** GPIO27 is open-drain and only pulled low (keyed) or released. It is keyed only while the host sends `PTT K` lines on UART0 at least every second; without one the firmware releases after 1 s (`BORG PTT off reason=watchdog`), and after 16 s in any case (`reason=max`, then locked until `PTT U`). Boot and reset leave GPIO27 released. The host side is `tools/rx_monitor.py --tx-serial … --tx-device …` (`borg.radio_tx`).
- **Radio TXD sniffer:** UART1 receives only on GPIO35 (9600 8N1, no TX pin) and prints `BORG RXD … hex=…`.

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
- **No other outputs:** apart from GPIO27 open-drain for PTT, no GPIO is an output; no actuator.
- **No writes** to flash or eFuse outside NVS. NVS is written by a `PROV` line on the USB console (namespace `borg`: SSID, passphrase, telemetry key) and erased whole by `PROV CLEAR` or at boot when `nvs_flash_init` reports a full or newer-format partition. The Wi-Fi driver and the PHY calibration store nothing (ADR-0015).
- **No inbound network:** no socket is read; Wi-Fi only sends signed telemetry.

The log line says this too: `radio=off` (unprovisioned) or `radio=wifi`, and `gpio_out=ptt_od:27` (0.1.0: `gpio_out=none`). That text is fixed in the code: the log check confirms the string, not the property. The evidence for "no Wi-Fi before provisioning, only GPIO27 open-drain" is the source; a symbol check with `nm` was last run for 0.1.0 and not repeated for 0.3.x or 0.4.x. The ROM and the bootloader also drive pins at boot (strapping pins, GPIO1/3 for the console) independently of the app, so nothing may be connected to those pins.

## Build
The build runs in the official ESP-IDF container, pinned by digest. The repository is mounted read-only. The container has no network and no devices, and nothing is flashed.

```
BORG_IDF_IMAGE=docker.io/espressif/idf@sha256:<digest> bahn-schwer tools/build_firmware.sh [OUT_DIR]
```

- **Partition table:** comes from the build profile `hardware/builds/borg-node-esp32-classic-ota.json`, i.e. `hardware/boards/examples/esp32-classic-4m-ota.partitions.csv`.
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
Flashing is covered by the operator's general flash approval of 2026-12-26 ([#23](https://github.com/dh0kp/DH0KP-BORG/issues/23#issuecomment-8100441686); before that each flash needed its own GO) and needs a lab allocation with the purpose of writing (JAR-JAR #15). **Before writing, check the four files against the SHA-256 in the table below** (`sha256sum -c`); a different file is not flashed. Exactly the four files of the flash layout below are written: bootloader (0x1000), partition table (0x8000), OTA data (0xd000) and app (0x10000), nothing else and no full erase. eFuses, secure boot and flash encryption are never touched.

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
