# ADR-0010: Board profiles and hardware-free pin checks
Status: proposed (#22, #23). Checked locally and in CI. No firmware uses a profile yet.

## Context
The operator defined the reference profile ESP32-CLASSIC-4M-UFL (#22, #23). Its rules come from the read-only evidence of BORG-01:
- GPIO12 decides the flash voltage at reset;
- GPIO6–11 belong to the flash;
- PSRAM is unknown;
- strapping pins influence the boot.

A wrong pin choice can make a board fail to boot. Worse, it can key the transmitter or move a motor during a reset. Boards of other families (ESP32-S3, Heltec, PoE) have different rules, so one universal pin map is not possible.

## Decision
1. **One file per board family:** a profile under `hardware/boards/<id>.v1.json` (contract `borg.board-profile` v1). It holds:
   - the existing GPIOs,
   - pin classes, each with a `rule` and a `reason`,
   - chip and flash data,
   - the evidence: its kind and source, and what it does **not** prove.

   It never holds a MAC, a USB serial number or a local device path.
2. **Rules are a closed list:** `forbidden`, `needs_check`, `no_safety_output`, `input_only`, `adc1`, `adc2`, `dac`. A new rule needs a new contract version.
3. **Pin assignments are checked without hardware:** `borg.board.check` and `tools/check_pins.py` check them against a profile. An assignment is valid only without errors.
4. **Safety, which cannot be overridden:** a signal of safety class `tx` or `actuator` is an output that states its `inactive_level`, and it never sits on a `needs_check` or `no_safety_output` pin, not even with `strap_checked`. The pin floats at reset, so external hardware holds the inactive level; the H requirements of GUARD.md apply.
5. **Unknown means the cautious reading:** a missing `wifi` flag counts as Wi-Fi on, and an unknown PSRAM reserves its pins. Every output must state its `safety_class`; a missing one is an error, not `none`. A profile needs `id`, `chip`, `flash` and `evidence` with a `kind` and a non-empty `not_proven` list; `check` refuses an invalid profile itself. The direction of a signal is taken as declared, so a PTT line declared as an input is not recognised; that remains for the review of an assignment.
6. **A passing check is no acceptance:** the pinout of a real breakout, electrical levels and wiring need bench evidence (AGENTS.md).

## Consequences
- **Firmware and HQF (#22)** can take their pin registry from a checked assignment. A board manifest's `board_profile` can name the profile id.
- **Boot activity of GPIO5/14/15** is recorded from common reports, not from Espressif documentation. It only adds restrictions and never permits anything.
- **Other board families** each need their own profile with their own evidence. None is derived from BORG-01.
