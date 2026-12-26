<!-- SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors -->
<!-- SPDX-License-Identifier: CC-BY-SA-4.0 -->
# ADR-0013: K1 Adapter V1.1 – accepted exception: direct PTT wiring without a fail-safe stage
Status: accepted by the operator (dh0kp), 2026-12-26 (#6, #123). Time-limited: until a switching stage or a host-independent ESP32 supply is fitted.

## Context
- **The rule:** AGENTS.md requires local fail-safe behaviour. A network or server failure must not trigger a transmission; default to RX/stop.
- **The wiring:** the operator's wiring plan for the K1 Adapter V1.1 connects BLAU (3.5 mm sleeve, PTT / radio RXD) **directly** to ESP32 IO27, without any component.
- **The risk:** the ESP32 is powered over USB from a host. If the host fails, reboots or shuts down, the USB port is switched off or the cable is pulled, the ESP32 has no power. Its protection diodes then probably pull BLAU low, and the radio transmits.
  - No firmware can prevent this.
  - Only the radio's time-out timer (TOT) ends the transmission.
  - The review of #123 found this. The operator was asked in a separate question whether to fit a switching stage (recommended), accept the risk with TOT, or leave BLAU disconnected.

## Decision
The operator accepts the risk for V1.1, under these binding conditions (the operating rule of `hardware/adapters/borg-k1-adapter-v1.1.md`):
1. **VOX OFF** in the radio menu.
2. **TOT short**, at most 15 s, so a transmission caused by a powerless ESP32 ends after that time.
3. **Dummy load** instead of the antenna whenever BLAU is connected and the radio is on, until #30 allows otherwise.
4. **Order:** ESP32 powered first, radio on last; radio off first. **Never unattended:** the radio is switched off when nobody watches it.
5. **No firmware PTT and no UART TX on IO27** without the separate operator TX GO (#30) and the guard (#5).

## Consequences
- **Status:** the adapter is documented as **not fail-safe**, in the wiring data, the pin file and `hardware/README.md`. A passing pin check (`inactive_level: high`) does not mean fail-safe here: the radio's pull-up holds IO27 high only while the ESP32 has power.
- **Scope:** this exception covers only BORG K1 Adapter V1.1 on BORG-01. It is no precedent for other nodes, and it does not change the TX gates (#5, #30) or any release gate.
- **End of the exception:** a later adapter version with a switching stage that stays off without power (e.g. an NPN transistor with a base pull-down), or with an ESP32 supply that does not depend on the host. At that point this ADR is superseded.
