<!-- SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors -->
<!-- SPDX-License-Identifier: CC-BY-SA-4.0 -->
# TS-700G (BORG-002): VOX port measurement plan (#7)

**Status: plan, stage A.** No pin of this radio is measured. The descriptor [borg-002-ts700g-vox.port.json](../../hardware/radios/borg-002-ts700g-vox.port.json) marks every signal `unverified`, and the bridge 8–9 `reported`. A signal becomes `verified` only with a measurement entry: date, instrument, set-up and value. `tests/test_radio_port.py` enforces this. The service manual is not copied here; values come from measurements on this unit.

## Goal
The goal is a reversible way into the radio for RX audio, TX audio and standby/PTT through the VOX connector, using an own digital VOX adapter on the common firmware base (#22). The original function of the radio stays intact.

## Stages (ADR-0016)
| Step | Stage | What it needs |
|---|---|---|
| Inspect the connector, count pins, photograph | A/B, radio off | nothing on the connector |
| Continuity and resistance to chassis, radio off | B | ohmmeter, operator contract: no voltage applied |
| DC levels per pin in RX, radio on, no antenna, dummy load connected | B | high-impedance voltmeter (≥ 10 MΩ), one probe at a time |
| AC levels in RX: audio on a pin while receiving a known signal | B/C | oscilloscope or sound card through a capacitor, radio not keyed |
| Standby/PTT: which pin keys the radio, current and voltage of the line | C, into a dummy load only | dummy load on the antenna socket, power meter; a single supervised key-up with the operator's GO |
| TX audio in: level that gives normal deviation or drive | C | dummy load, deviation or power meter; legal requirement: no free radiation |

Legal requirement: a key-up is a transmission of an amateur station; on a dummy load it causes no free radiation. Operator contract: every key-up has a single GO from the operator. Voluntary quality standard: two measurements per value, logged with set-up.

## Measurement record (per signal)
For each signal record:
- `pin`;
- `quantity`, for example DC V, AC mVpp or mA;
- `value`;
- `condition`, for example RX squelch open, or standby;
- `instrument`;
- `date`;
- `by`.

Only then does the signal's status change to `verified`. A value outside what an adapter can take (above 5 V on a logic line, above 50 mA on the keying line) is logged and stops the adapter design for that signal until it is reviewed.

## Not in this plan
- Any modification inside the radio.
- Any wiring before the pins are verified.
- The bridge 8–9: kept as reported until it is checked on this unit.
- Repeater shift and 1750 Hz tone: see #11.
