<!-- SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors -->
<!-- SPDX-License-Identifier: CC-BY-SA-4.0 -->
# BORG K1 Adapter V1.1 (direct wiring)

**Status: design, not measured.** Nothing here is a physical acceptance. Machine-readable form: [borg-k1-adapter-v1.1.wiring.json](../boards/examples/borg-k1-adapter-v1.1.wiring.json), pins: [borg-01-k1-adapter-v1.1.pins.json](../boards/examples/borg-01-k1-adapter-v1.1.pins.json).

- **Source:** the operator's wiring plan of 2026-12-26 gives the contacts, wire colours and the sound card and breakout ends. The breakout terminals are chosen by the BORG lane.
- **Build:** direct wiring, by operator decision. No resistors, capacitors or switching stage. Protection and level stages may follow later as an optimisation.
- **Not fail-safe, accepted exception:** a host failure can key the radio (below). The operator accepted that on 2026-12-26 under binding conditions: [ADR-0013](../../docs/adr/0013-k1-adapter-direct-ptt-exception.md).
- **Audio:** goes through a USB sound card on the host, not through the ESP32. The ESP32 carries only PTT/serial and the radio's serial output.
- **Supersedes:** V1.0 (audio over ESP32 ADC/DAC, optocoupler PTT), which was never built.

## Wiring by wire colour

| Wire | Radio contact | Signal | Goes to |
|---|---|---|---|
| GELB | 3.5 mm tip | +V | **open**, insulate the end |
| GRÜN | 3.5 mm ring | MIC+ | sound card SPK OUT L |
| BLAU | 3.5 mm sleeve | PTT / radio RXD | breakout **IO27** |
| ROT | 2.5 mm tip | SPK+ | sound card MIC IN L |
| BRAUN | 2.5 mm ring | radio TXD | breakout **IO35** |
| WEISS/GRÜN | 2.5 mm sleeve | GND | sound card SPK OUT GND |
| WEISS/GELB | 2.5 mm sleeve | GND | sound card MIC IN GND |
| WEISS/BRAUN | 2.5 mm sleeve | GND | breakout **GND** |

- Sound card SPK OUT R and MIC IN R stay free.
- **Ground star point:** the 2.5 mm sleeve. All three white wires go there. The 3.5 mm sleeve must never be connected to ground permanently: that is PTT.
- **Breakout labels** are not verified. The terminal is meant by its GPIO number (often printed as `27`, `G27` or `IO27`).

## Why these pins
- **IO27** is no strapping pin and is not used by the console. At boot and reset it stays high-impedance (flashing: per data sheet, not checked), so the radio's own pull-up keeps BLAU high and the radio does not key.
- **IO35** is input only. The ESP32 can never drive the radio's serial output.
- **Not to be used:** IO0, 2, 5, 12, 15 (strapping), IO1/IO3 (USB console), IO6–11 (flash).

## What direct wiring means
- **PTT:** IO27 driven low keys the radio. Idle is IO27 high-impedance or high.
- **Serial to the radio:** UART TX on IO27 with normal polarity. Every start bit pulls BLAU low, so it keys the radio unless the radio is in programming mode. Reading the radio's memory also needs this. **Only with an operator GO.**
- **No defect expected** from the plan as drawn, provided BLAU and BRAUN are at most 3.3 V (measure first, below). The ESP32's absolute maximum on a pin is 3.6 V.
- **PTT inactive:**
  - **By hardware:** ESP32 boot and reset (IO27 floats), and radio off. Flashing: per data sheet, not checked.
  - **Needs firmware:** network loss while the ESP32 keeps its power, firmware crash or hang. That needs a watchdog with reset (#5); the skeleton firmware never touches IO27.
  - **Not inactive:** an ESP32 **without power** while the radio is on: its protection diodes probably pull BLAU low, and the radio transmits until it is switched off. **This includes an unexpected host failure:** the ESP32 is powered over USB from a host, so a host shutdown, reboot, a USB port switched off or a pulled cable keys the radio. No firmware can prevent that. In V1.1 only the radio's own time-out timer limits it.
- **Operating rule:**
  - VOX OFF in the radio menu.
  - **TOT** (radio menu TOT, at most 180 s since the operator's decision of 2026-12-29, [#23](https://github.com/dh0kp/DH0KP-BORG/issues/23#issuecomment-8175353329); 15 s before), so that an unpowered ESP32 can key for at most that long. The operator sets it on the radio and accepted the larger risk. BORG ends earlier: after 20 s without signal, after 180 s on the host, and after 185 s on the node (ADR-0014 amendments 3 and 4).
  - ESP32 powered first, radio on last; radio off first. **Never unattended:** switch the radio off when nobody watches it.
  - No firmware PTT and no UART TX on IO27 without the operator TX GO (#30) and the guard (#5).
  - These conditions are binding by [ADR-0013](../../docs/adr/0013-k1-adapter-direct-ptt-exception.md).
  - **Antenna:** allowed for attended operation with BLAU connected (ADR-0013 condition 3, confirmed by the operator with the corrected risk: a host failure transmits up to the TOT on the channel's transmit frequency, possibly opening a repeater). Every deliberate keying needs a dummy load and the TX GO (#30).
  - **Removing this risk** needs a later change: a switching stage that stays off without power (as in the stage proposal of V1.0), or a supply of the ESP32 that does not depend on the host.
- **Audio levels:** set only by volume. Sound card output very low (too much overmodulates and splatters when transmitting). Radio volume low, so the sound card's mic input is not overdriven.
- **Licence:** this page CC-BY-SA-4.0, the wiring and pin data in `hardware/boards/examples/` GPL-3.0-or-later (LICENSING.md, #3).
- **Ground loop:** if the ESP32 hangs on one host by USB and the sound card on another, both grounds meet at the star point. That may hum, but is no safety problem.

## Checklist before the first test

**No step of this checklist keys the radio.** Voltmeter and ohmmeter only, never an ammeter or a short on BLAU. **Whenever the radio is on: dummy load on the antenna socket.**

0. **VOX off and TOT at most 15 s.** (Raised to at most 180 s by the operator on 2026-12-29, #23.) TOT is the only limit on a transmission caused by a powerless ESP32 (ADR-0013). It is the operator's setting on the radio. **VOX off:** In the radio menu, VOX = OFF. GRÜN carries the sound card output: with VOX on, any sound from the host (a system sound, noise, a click at boot) keys the radio without PTT, guard or watchdog. Check again after every reset of the radio.

1. **Continuity (radio off, nothing connected).** Each 2.5 mm and 3.5 mm contact to its wire colour. No two wires shorted; GELB touches nothing.
2. **Levels (radio on, receiving, dummy load; plug in; breakout and sound card not connected).** Against the 2.5 mm sleeve. Careful with the probes: a slipped probe between BLAU and ground keys the radio.
   - **BLAU:** idle DC. **At most 3.3 V**, otherwise do not connect it to IO27 and stop.
   - **BRAUN:** idle DC. **At most 3.3 V**, otherwise do not connect it to IO35 and stop.
   - **ROT:** DC about 0 V. If it sits at several volts, stop: the output may be bridged.
   - **GRÜN:** DC (mic bias of the radio). Record it; it then sits on the sound card output.
   - **GELB:** record the voltage; it stays open.
   - **Sound card, separately:** DC on MIC IN L against its GND with nothing connected ("plug-in power"). That voltage lands on ROT. If the sound card output (SPK OUT L) shows DC with nothing connected, it is DC-coupled: record it.
   - **Stop, do not connect,** if SPK OUT L is DC-coupled and GRÜN carries bias: the radio's bias would drive into the sound card output. And if ROT is not at about 0 V (above): the sound card's plug-in power would then meet a DC-coupled speaker output.
3. **Radio off.** Connect the breakout (IO27, IO35, GND) and the sound card. ESP32 powered and running the skeleton firmware.
4. **Radio on (dummy load).** It must not transmit. Watch the TX indicator.
5. **Reset does not key (radio on, dummy load).** Press EN/RESET; the radio must not transmit. Flashing is not part of this step: that IO27 stays high-impedance while flashing is taken from the data sheet, not checked, and any flash needs its own GO.
6. **Receive (dummy load):** with the sound card, record received audio at a low radio volume. With a dummy load only strong nearby signals arrive; that is enough for the level check. With the firmware, watch IO35 for serial output (input only).

Record steps 1–6 in an HQF bench report (#22, `borg.hqf-report`).

## Needs a separate operator TX GO (#30)
Each of these keys the radio and needs the evidence from steps 1–6, a dummy load on the antenna socket and the operator's GO for exactly that test. **Never** key without a load: removing the antenna is not a substitute, and keying without a load can damage the power amplifier.
- PTT by firmware (IO27 low) under a guard grant (#5).
- TX audio level from the sound card.
- Any UART TX to the radio, programming included.
