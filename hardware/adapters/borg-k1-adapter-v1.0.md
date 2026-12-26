<!-- SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors -->
<!-- SPDX-License-Identifier: CERN-OHL-S-2.0 -->
# BORG K1 Adapter V1.0: controller-side wiring (#6, #23)

**Status: design, not measured.** The wire colours and signal names come from the operator handover of 2026-12-26, with the operator's correction of the same day: GELB (RADIO_VOUT) is connected. The circuits and the GPIO choice are the BORG lane's design. Nothing here has been measured on the bench, and nothing here is a physical acceptance. Machine-readable versions:
- wiring: [`borg-k1-adapter-v1.0.json`](borg-k1-adapter-v1.0.json);
- pin assignment: [`../boards/examples/borg-01-k1-adapter-v1.0.pins.json`](../boards/examples/borg-01-k1-adapter-v1.0.pins.json), checked with `tools/check_pins.py` against the board profile ESP32-CLASSIC-4M-UFL.

## Wiring plan by wire colour

| Wire | Signal (radio side) | Stage | ESP32 | Breakout terminal |
|------|---------------------|-------|-------|-------------------|
| GELB | RADIO_VOUT | E: voltage sense (divider) | GPIO36 (VP, ADC1_CH0, input only) | terminal labelled 36 / VP ¹ |
| GRÜN | TX_AUDIO (mic input) | B: TX audio | GPIO25 (DAC1) | terminal labelled 25 / IO25 ¹ |
| WEISS/GELB | PTT / RADIO_RXD | A: PTT, optocoupler collector via TX inhibit switch | GPIO27 drives the LED only | **no ESP32 terminal** |
| ROT | RX_AUDIO (speaker output) | C: RX audio | GPIO34 (ADC1_CH6) | terminal labelled 34 / IO34 ¹ |
| BRAUN | RADIO_TXD (serial out of the radio) | D: serial read | GPIO35 (input only) | terminal labelled 35 / IO35 ¹ |
| BLAU | RADIO_GND | common ground | GND | GND ¹ |
| WEISS/GRÜN | reserve | **do not connect**, insulate | – | – |
| WEISS/BRAUN | reserve | **do not connect**, insulate | – | – |
| Shield drain (bare copper) | – | **leave open**, insulate | – | – |

¹ **Not verified:** the breakout's terminal labels are not in the repository. The board profile lists "breakout pinout" as not proven. Before wiring, the operator compares each label with the ESP32 GPIO number (photo or continuity to the module pin) and enters the label here.

Stages A–E sit on a small adapter board between the K1 cable and the breakout. No wire of the K1 cable goes directly to an ESP32 pin.

## Stage A: PTT (WEISS/GELB to BLAU)

```
3V3 ── (nothing)                     radio side
GPIO27 ──R1 330 Ω──►|── LED of optocoupler (e.g. PC817), cathode ── GND
GPIO27 ──R2 10 kΩ── GND              (pull-down, holds PTT off)
WEISS/GELB ── S1 TX INHIBIT (default open) ── collector ┐ phototransistor
BLAU ───────────────────────────────────────── emitter ┘
```

- **Keying:** PTT is active only while GPIO27 drives the LED (about 6 mA at 3.3 V). The phototransistor then connects WEISS/GELB to BLAU.
- **Why an optocoupler:** the radio's PTT line voltage and current are unknown. An optocoupler means no ESP32 pin ever touches the radio's PTT line, and the stage tolerates line voltages up to its rating (PC817 V_CEO 35 V).
- **Off at boot, reset and power loss:**
  - At reset GPIO27 is a floating input. R2 holds it low.
  - The worst case is a weak internal pull-up (about 45 kΩ) against R2. That gives 3.3 V × 10/55 ≈ 0.6 V, below the LED forward voltage of about 1.1 V, so the LED stays dark.
  - Without power the LED cannot light.
- **S1 TX INHIBIT:** a manual switch in series with the collector, open by default. With S1 open, no software can key the radio. This is the local hardware inhibit of the guard contract (#5).
- **Firmware:**
  - GPIO27 is configured as an output only when the guard grants TX (#5, #17). It goes back to low or input when the grant ends, when the host link or watchdog times out, and on any error.
  - The skeleton firmware of #22 does not configure it at all.
- **Open:**
  - An independent hardware time limit for PTT (a monostable in the LED path) is not part of V1.0. It is tracked in #5.
  - Polarity: the collector must go to the side that is positive at idle. Measure it first (checklist step 2); if it is not positive, stop and clarify.

## Stage B: TX audio (DAC1 to GRÜN)

```
GPIO25 ──C1 1 µF──R3 10 kΩ──┬──C2 1 µF── GRÜN (mic input)
                             R4 100 Ω (or 10 kΩ trimmer as divider)
                             │
                            GND ── BLAU
```

- **Coupling:** C1 blocks the DAC's DC (mid-scale about 1.65 V). C2 blocks the electret bias the radio puts on its mic input.
- **Level:** R3/R4 attenuate about 1:100, so 1 Vpp from the DAC gives about 10 mVpp, roughly the level of an electret mic.
- **Adjustment:** set the final level with a trimmer on the bench, against a dummy load, under a TX GO only (#30).
- **No keying:** audio on GRÜN cannot key the radio, because keying happens only through stage A.

## Stage C: RX audio (ROT to ADC1)

```
ROT ──C3 10 µF──R5 22 kΩ──┬──R7 1 kΩ── GPIO34
                           ├──R6a 47 kΩ── 3V3
                           ├──R6b 47 kΩ── GND      (bias 1.65 V)
                           └──C4 4.7 nF── GND      (low-pass with R5, about 1.5 kHz-3 kHz region, adjust)
GPIO34: clamp diodes to 3V3 and GND (e.g. BAT54S)
```

- **Coupling:** C3 blocks any DC offset of the speaker amplifier.
- **Level:** R5 against the bias network attenuates, and the signal is centred at 1.65 V. Use ADC1 with 11 dB attenuation.
- **Protection:** R7 plus the clamp diodes protect the pin against peaks.
- **Volume:** the volume knob sets the level. Measure it at the setting used (checklist step 3) and adjust R5 so the signal stays within about 0.3–2.7 V.
- **Mute:** inserting the K1 plug normally mutes the internal speaker. Check this.

## Stage D: radio serial output (BRAUN to GPIO35)

```
BRAUN ──R8 1 kΩ── GPIO35   (clamp diodes to 3V3/GND, or a divider if BRAUN is above 3.3 V)
```

- **Read only:** GPIO35 is input only, so the ESP32 can never drive this line. It is read with a UART RX through the GPIO matrix.
- **High level unknown:** if measurement (checklist step 4) shows more than 3.3 V, replace R8 with a divider (e.g. 1 kΩ / 2.2 kΩ).

## Stage E: radio voltage sense (GELB to GPIO36)

```
GELB ──R9 100 kΩ──┬──R11 1 kΩ── GPIO36 (VP)
                  R10 22 kΩ        clamp diodes to 3V3 and GND
                  │
                 GND ── BLAU
```

- **Sense only:** RADIO_VOUT is measured, never used as supply. Its voltage, its source and how much current it can deliver are unknown. A UV-5R battery is a 2-cell pack, up to about 8.4 V when full.
- **Level:** the divider gives 8.4 V → 1.51 V and 12 V → 2.16 V, so the pin stays below 3.3 V even for a higher voltage than expected. The current drawn is under 0.1 mA.
- **Use:** it shows whether the radio is on and what state its supply is in (telemetry for #5/#23), but it never authorises TX.
- **Measure first** (checklist step 2): if GELB carries more than 14 V, scale R9 up before connecting.
- **Powering from it:** taking power from RADIO_VOUT would be a separate design with its own operator decision.

## Shared PTT / RADIO_RXD line and programming

WEISS/GELB is both the radio's PTT input and its serial input. A UART TX on this line pulls it low with every start bit, so in normal operation it could key the transmitter. Therefore:
- V1.0 has **no** UART TX path to the radio. WEISS/GELB connects only to the optocoupler.
- Writing to the radio (channel programming) stays with the original programming cable. A separate design needs its own operator GO: radio in programming mode, dummy load fitted (never just the antenna removed).

## Checklist before commissioning

**No step of this checklist keys the radio.** Steps 1, 5 and 6 are done with the radio switched **off**. Steps 2–4 only receive, with the radio on. Keying happens only in the separate section below.

1. **Plug continuity (radio off, nothing connected).** Measure each 2.5 mm and 3.5 mm contact (tip, ring, sleeve) to its wire colour and record the result. Check that no two wires are shorted and that the shield drain touches no wire.
2. **Idle DC (radio off, then on and receiving; plug in; ESP32 not connected).** Measure WEISS/GELB, GRÜN, ROT, BRAUN and GELB against BLAU with a voltmeter only, never an ammeter or a short.
   - **WEISS/GELB** must be positive against BLAU. If it is not, **stop and clarify**. Do not swap the optocoupler: a PC817 blocks only about 6 V in reverse.
   - **GELB:** record the voltage with the radio off and on.
3. **RX audio:** on ROT, at the volume used, record the AC level in Vpp and the DC offset.
4. **BRAUN:** its high level.
5. **PTT stays inactive (radio off).** Connect the adapter to the ESP32, keep the radio **off**, and measure the optocoupler's collector–emitter with an ohmmeter or diode test. It must stay open (high resistance):
   - during power-up;
   - while EN/RESET is held and after it is released;
   - while flashing (only with a flash GO);
   - after USB is unplugged;
   - with the skeleton firmware running.
6. **S1 open:** with S1 open, collector to WEISS/GELB is open even when the LED is lit on purpose (radio off, LED driven from a bench supply through R1).

Record steps 1–6 in an HQF bench report (#22, `borg.hqf-report`).

## Needs a separate operator TX GO (#30): tests that key the radio

The following tests are **not** part of commissioning. Each one needs:
- the evidence from steps 1–6;
- a dummy load on the antenna socket. **Never** key without a load: removing the antenna is not a substitute, and keying without a load can damage the power amplifier;
- the operator's GO for exactly that test.

- **PTT current:** put an ammeter between WEISS/GELB and BLAU. This short **keys the radio**. The current must be within the phototransistor's rating.
- **PTT through stage A:** close S1 and let the firmware drive GPIO27 under a guard grant (#5).
- **TX audio level:** adjust the R4 trimmer.
