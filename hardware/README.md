# Hardware registry

The following generic equipment inventory is planned or available; electrical details and exact revisions require confirmation. Do not infer tested support.

See [registry.json](registry.json).

**Hardware pool (#144):** [pool.json](pool.json) is the versioned material register (`borg.hardware-pool` 0.1): every lot with its count per state (ordered, arrived-unverified, qualified, reserved, in-use, consumed, defective, returned) and the claims on it. `python3 tools/check_pool.py` checks it (read only): state counts add up, claims name an issue and are provisional while nothing has arrived, and no MAC, IP, device path or serial number is in the file. Requests go to #144; an entry here is not a reservation, and ordered material is not usable. The process (request, allocation, conflicts, arrival, return) is in [docs/HARDWARE_POOL.md](../docs/HARDWARE_POOL.md). Add device dossiers below this directory with: model/revision, block diagram, documented interfaces, signal levels, protection, reversible connection approach, test procedure, measurements, risks, source URLs and provenance. Never include private endpoints or serial numbers.

Sources for investigation:
- [TS-700A/G service manual](https://www.k9rod.net/TS-700A_G%20Service%20Manual.pdf)
- [TS-700 German manual](https://www.radiomanual.info/schemi/KENW_VU/TS-700_user_DE.pdf)
- [Heltec V3](https://heltec.org/project/wifi-lora-32-v3)
- [ESP32 APRS hardware](https://esp32idf-aprs.readthedocs.io/en/latest/en/hardware.html)
- [Waveshare relay module](https://docs.waveshare.com/ESP32-S3-Relay-6CH)
- [Waveshare Ethernet/PoE relay](https://www.waveshare.com/product/modbus-poe-eth-relay.htm)

## Board profiles and pin checks (`hardware/boards/`, #22)

A board profile is the machine-readable description of a board family. The contract is `borg.board-profile` v1, see [ADR-0010](../docs/adr/0010-board-profiles-and-pin-checks.md). It lists the GPIOs and classes of pins, each with a rule.

The first profile is [ESP32-CLASSIC-4M-UFL](boards/esp32-classic-4m-ufl.v1.json):
- **Chip and flash:** taken from the read-only evidence of BORG-01 (#23).
- **Pin classes:** follow the operator's profile rules:

| Pins | Rule |
|---|---|
| GPIO6–11 (flash) | reserved |
| GPIO12 (VDD_SDIO strap) | reserved |
| GPIO16/17 (PSRAM unknown) | reserved |
| GPIO1/3 (UART0, diagnostics) | reserved |
| GPIO0/2/5/15 | strapping pins, only after an explicit check |
| GPIO1/3/5/14/15 | active during boot |
| GPIO34–39 | input only |
| ADC2 | not usable with Wi-Fi |

`tools/check_pins.py PROFILE ASSIGNMENT` checks a pin assignment without hardware:
- **Every output states its `safety_class`** (`none`, `tx` or `actuator`). A missing class is an error, so the safety rule cannot be skipped by leaving it out.
- **Safety rule:** a `tx` (PTT) or `actuator` signal is refused on any strapping pin and on any pin that is active during boot. It must also be an output and state its `inactive_level`, which external hardware has to hold while the pin floats at reset.
- **Example:** the [K1 proposal from #23](boards/examples/borg-01-k1-proposal.pins.json) passes: AF in on GPIO34, AF out on GPIO25 (DAC1), PTT on GPIO27. The reserve GPIO16 named there is refused while PSRAM is unknown.

- **K1 Adapter V1.1** (operator wiring plan 2026-12-26, direct wiring): [wiring by wire colour, rules and checklist](adapters/borg-k1-adapter-v1.1.md), [pins](boards/examples/borg-01-k1-adapter-v1.1.pins.json). Audio goes through a USB sound card on the host; the ESP32 gets only PTT/serial on GPIO27 and the radio's serial output on input-only GPIO35. **Not fail-safe, accepted exception [ADR-0013](../docs/adr/0013-k1-adapter-direct-ptt-exception.md):** without a switching stage an ESP32 without power (host failure, USB off) probably keys the radio; the passing pin check does not cover that, because the radio's own pull-up holds GPIO27 high only while the ESP32 has power.

**A passing check is not an acceptance.** The profile is datasheet knowledge plus read-only chip evidence. The breakout's pinout, the electrical levels and the K1 wiring are unmeasured.

## Partition tables (`hardware/boards/examples/*.partitions.csv`, #22)

`tools/check_partitions.py PROFILE.json TABLE.csv [APP_IMAGE_BYTES]` checks an ESP-IDF partition table (CSV) against a board profile. It reads text only; nothing is flashed or read from a device.

**Checks:**
- **Placement:**
  - every entry has an explicit offset and size;
  - no entry overlaps another, all fit within the profile's `flash.size_mib`, and none starts below 0x9000 (bootloader and partition table).
- **Alignment:** app partitions on 0x10000, all others on 0x1000.
- **OTA A/B:** exactly one `otadata` of 0x2000, `ota_0` and `ota_1` present, all OTA slots the same size.
- **Budget:** an optional app image size must fit every app slot with a 10 % reserve.

**Limits:**
- Numeric custom types and subtypes are not supported.
- `esp32-classic-4m-ota.partitions.csv` is a proposal with two 1.875 MiB OTA slots. Whether real BORG firmware fits and boots from it is **open**. Only a build and a bench test with its own GO can show that; passing this check is no hardware acceptance.

## Build profiles (`hardware/builds/`, #22)

A build profile (`borg.build-profile` v1) names one firmware build: its target, board profile, partition table, PSRAM need and, once built, its app image size. `tools/check_build.py BUILD.json …` reads files only and checks the profile against the board and the table:
- **Board:** the board profile exists, and `target` matches its chip, e.g. `esp32` for ESP32-D0WD-V3.
- **PSRAM:** `psram: required` passes only if the board profile says `psram: present`. Today it says `unknown`, so such a build is refused; there is no PSRAM assumption.
- **Partitions:** the table passes `tools/check_partitions.py` for that board, including the app image with a 10 % reserve.

Without `app_image_bytes` the budget is reported as `unknown`, because nothing has been built. Every committed build profile is checked in CI. Passing is no hardware acceptance. How a real build uses the profile is proposed in [ADR-0012](../docs/adr/0012-esp32-toolchain-and-build-profiles.md).
