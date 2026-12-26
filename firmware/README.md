# BORG node firmware (#22)

`borg-node/` is the firmware skeleton for ESP32 nodes, built with ESP-IDF (ADR-0012), no fork.

## What it does
**Wiring:** PTT and RXD assume the K1 Adapter V1.1 (`hardware/boards/examples/borg-01-k1-adapter-v1.1.pins.json`, ADR-0013, #123): BLAU directly on GPIO27, keyed by pulling LOW. **Do not use this firmware with the earlier driver proposal** (`borg-01-k1-proposal.pins.json`: a transistor or optocoupler driver with its own pull-down, active HIGH); there it would never key, and the polarity assumptions would be wrong.

- **Boot report:** After each boot it prints one `BORG BOOT` line on UART0 (115200 baud), with firmware and IDF version, chip model, revision, cores, flash size and reset reason. It then prints one `BORG PART` line per partition.
- **Heartbeat:** Every 2 s it prints one `BORG HB` line with a counter, the uptime in ms and the free heap. All values are integers.

- **PTT (#30, operator decision 2026-12-26 „every press = GO“):** GPIO27 is open-drain and only pulled low (keyed) or released. It is keyed only while the host sends `PTT K` lines on UART0 at least every second; without one the firmware releases after 1 s (`BORG PTT off reason=watchdog`), and after 16 s in any case (`reason=max`, then locked until `PTT U`). Boot and reset leave GPIO27 released. The host side is `tools/rx_monitor.py --tx-serial … --tx-device …` (`borg.radio_tx`).
- **Radio TXD sniffer:** UART1 receives only on GPIO35 (9600 8N1, no TX pin) and prints `BORG RXD … hex=…`.

## What it never does
- **No radio:** Wi-Fi is never initialised (`esp_wifi` is not linked) and Bluetooth is off (`CONFIG_BT_ENABLED=n`). The skeleton therefore emits no radio signal.
- **No other outputs:** apart from GPIO27 open-drain for PTT, no GPIO is an output; no actuator.
- **No writes:** It writes no flash, NVS or eFuse.
- **No network.**

The log line says this too: `radio=off gpio_out=ptt_od:27` (0.1.0: `gpio_out=none`). That text is fixed in the code: the log check confirms the string, not the property. The evidence for "no radio, only GPIO27 open-drain" is the source and the symbol check below. The ROM and the bootloader also drive pins at boot (strapping pins, GPIO1/3 for the console) independently of the app, so nothing may be connected to those pins.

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
Flashing is covered by the operator's general flash approval of 2026-12-26 (#23; before that each flash needed its own GO) and needs a lab allocation with the purpose of writing (JAR-JAR #15). **Before writing, check the four files against the SHA-256 in the table below** (`sha256sum -c`); a different file is not flashed. Exactly the four files of the flash layout below are written: bootloader (0x1000), partition table (0x8000), OTA data (0xd000) and app (0x10000), nothing else and no full erase. eFuses, secure boot and flash encryption are never touched.

## Build record (2026-12-26, local, not CI)

This is a software build only. It is not evidence that the image boots on BORG-01.

- **Image:** `docker.io/espressif/idf:v5.5.7`, pinned as `docker.io/espressif/idf@sha256:aa17bee083eb2dddc80b9e42303da1b37c2339cec539fcb38ebf32c5c3e5cafe`. It was pulled once with user rights and is used only to build; it is not redistributed.
- **Licence:** checked. Registry entry `espressif-esp-idf` is `approved-for-simulation` (ADR-0005): Apache-2.0, verified against the LICENSE file of the pinned tree (#124).
- **Compiler:** xtensa-esp-elf esp-14.4.0_20261030 (from the image).
- **Result:** `Project build complete`.
  - `borg-node.bin` is 136 640 bytes. That leaves a large reserve in the smallest app slot (0x1E0000), and `check_sizes.py` passed.
  - `esptool image_info` reports 6 segments, checksum valid, validation hash valid.
- **Symbols:** in `borg-node.elf` there is no `esp_wifi_init`, no `esp_bt_controller_init`, no `gpio_set_level`/`gpio_config` and no `esp_efuse_write*` (checked with `xtensa-esp32-elf-nm`). The only GPIO symbol is the bootloader's internal `bootloader_flash_gpio_config` for the SPI flash pins.
- **Linked archives** (from `borg-node.map`): app_update, bootloader_support, c, cxx, efuse, esp_app_format, esp_common, esp_driver_gpio, esp_hw_support, esp_mm, esp_partition, esp_rom, esp_security, esp_system, esp_timer, freertos, gcc, hal, heap, log, main, mbedcrypto, newlib, pthread, soc, spi_flash, xt_hal, xtensa. No `esp_phy`, `esp_wifi`, `bt`, `libphy`, `librtc`, `libpp`, `libnet80211`, `libcoexist` or `libbtdm_app`. `libxt_hal.a` is the precompiled Xtensa HAL shipped with ESP-IDF; its licence comes with the ESP-IDF tree and is not checked separately.
- **Flash layout** (`flash_args`: `--flash_mode dio --flash_freq 40m --flash_size 4MB`):

| Offset | File | SHA-256 |
|--------|------|---------|
| 0x1000 | bootloader/bootloader.bin | 0f8ddc2235aa5c54462eb44e90954b394a0617a618be9827e5e5033ba8dc117d |
| 0x8000 | partition_table/partition-table.bin | 02950cdff530958049631ea5715df4c3580ab7bfa59681b239b352772241b0c8 |
| 0xd000 | ota_data_initial.bin | 7d2c7ac4888bfd75cd5f56e8d61f69595121183afc81556c876732fd3782c62f |
| 0x10000 | borg-node.bin | 8e049c11d048c76b2361cca21f1360f354c832ce1195bba8e3cb5ffff8a04be1 |

**Not byte-reproducible yet:** a second build from the same sources gave the same partition table and OTA data, but a different bootloader and app (probably the build date and time in the image, not yet checked). `CONFIG_APP_REPRODUCIBLE_BUILD` follows in a separate change. The one flash on BORG-01 uses exactly the files with the hashes above.

**Build profile:** `tools/build_firmware.sh` runs `tools/check_build.py` on `hardware/builds/borg-node-esp32-classic-ota.json` before the container starts. It also refuses to build when `sdkconfig.defaults` does not name the profile's partition table.
