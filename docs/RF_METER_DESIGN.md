# BORG RF METER — design basis (#191, stage A)

Stage A design: no hardware, no measurement. This page covers block and switching diagram, band matrix, BOM status and the risk and power budget of criterion A in #191. The measurement math lives in [RF_METER.md](RF_METER.md); the BOM data lives in `hardware/rfmeter/bom.json`.

**What counts here.** Only these points are fixed, by the operator's text in #191 and its dh0kp comments:

- the target range of 1.8–500 MHz;
- the provisional split of 1.8–30, 30–200 and 200–500 MHz;
- the 10 W class for the first module, a 100 W extension only as an architecture goal, not as a promise;
- the targets for SWR, power, insertion loss and directivity;
- the AD7606 reservation;
- the PC817 limits.

Everything else on this page is a **design assumption (DA)**. That covers coupling factors, pad values, detector windows and the lower power limit. None of it is a measured value or a qualification. Stage B/C evidence (#191 B/C) replaces it or proves it wrong. Nothing here releases a gate, a transmission, a flash or a purchase.

## Block diagram

One module per band group. The radio is connected to exactly one module at a time. The module carries the RF; the base unit only sees DC voltages.

```
                 module (one of HF / VHF / UHF), shielded housing
            +-------------------------------------------------------+
 radio  N   |   through-line, 50 ohm, passive, always connected     |  N   load /
 ---------->|IN =========================================== OUT     |----> antenna
            |        |  coupler (FWD port)    | coupler (REV port)  |
            |        v                        v                     |
            |   [pad 10 dB DA]           [pad 10 dB DA]             |
            |        v                        v                     |
            |   [detector FWD]           [detector REV]             |
            |        |                        |    [ID divider]     |
            |        |                        |    [temp sensor]    |
            +--------|------------------------|-------|------|------+
                     | DC only: FWD, REV, ID, TEMP, supply, ground
                     v                        v       v      v
            +-------------------------------------------------------+
            | base unit: AD7606 V1 FWD, V2 REV, V3 ID, V4 TEMP,     |
            |            V5-V8 spare (not used)                     |
            |   -> ESP32-S3 (ESP-IDF HAL, #22; firmware owner #6)   |
            |   -> borg.rfmeter: calfile.select, measure(),         |
            |      envelope(), check_rating()                       |
            |   -> results with status, local display / telemetry   |
            |      (#49)                                            |
            |   no PTT line, no inhibit output, no rig control      |
            +-------------------------------------------------------+
```

- **Coupler.** HF uses a transformer-type coupler with ferrite cores (DA). VHF and UHF use a coupled line on an impedance-controlled board (DA). #191 asks for both types to be evaluated separately; there is no breadboard in the RF path.
- **Detector.** Logarithmic detectors are the main option, with AD8307 as the #39 candidate. Schottky detectors are the alternative, but only once identified and assessed (#191). Both are DA.
- **ADC.** The AD7606 samples conditioned detector voltages, not RF (#191, #144). Its range jumpers and logic levels wait for board QA (#144).
- **MCU.** The ESP32-S3 (DA: the pool type MCU-S3-N16R8) runs the existing stage A code. The calibration file is chosen by module ID and frequency.

## Switching logic

The **v1 design has no RF switch** (DA): band selection happens by plugging in the right module. Electronic "switching" only decides which calibration applies and whether a result may be anything other than `invalid`.

1. **Module.** The ID divider gives a voltage on V3. One window each means HF, VHF or UHF. Outside every window, or with nothing connected, the module is unknown.
2. **Frequency.** It comes from a proven source, CAT for #7, or is entered by hand and marked as manual (RF_METER.md, inputs).
3. **Path per band.** The band matrix below maps the frequency to the expected module:
   - 1.8–30 MHz to HF;
   - 30–200 MHz to VHF;
   - 200–500 MHz to UHF.
4. **Calibration.** `calfile.select()` takes the record of the identified module (DA: the calibration `device` names the module) that covers the frequency. If no record or two records cover it, there is no calibration.
5. **Result.** Only with a known module, a matching module for the frequency, exactly one calibration record and a known saturation state does `measure()` run normally. In every other case the result is `invalid` with a reason. That includes an unknown module, a module that does not match the frequency, an unknown frequency and a frequency outside the module.

**Fail-safe default path.**

- **RF side:** the through-line is passive and always connects IN to OUT. With the meter unpowered, unplugged or faulty, it is a piece of line with insertion loss (target ≤ 0.5 dB, #191). No switch state can open, short or misroute the transmitter's line.
- **Data side:** the default is `invalid`, never a guessed SWR of 1:1.
- **Later RF switch:** an RF relay in the TX path would add hot-switching and contact risks and needs its own ADR first. The scalar small-signal measurement port (#191) is not part of this design. It needs a hardware-secured switching path, kept off the through-line by default.

**Band edges.**

- **30 and 200 MHz:** no amateur band lies at these points, so no band sits between two modules.
- **Modules:** a module's calibrated range is set by its calibration file, not by this table.
- **Calibration:** overlaps are rejected by `calfile.select()`.

## Band matrix

The limits are the ADIF 3.1.4 band edges already in the repo (`src/borg/logbook/model.py`, `_BANDS`). They are the international envelope of each band, not the German allocation. What may legally be used within them is not decided here; #191 says "only as far as legally and operationally permitted". The narrower ranges in the repo are the rating example (144–146 MHz) and the first UHF consumer named in #191 (430–440 MHz). The bands are those listed in #191, 160 m to 70 cm.

**Columns:**

- **Coupling:** a DA. 30 dB nominal at the module's reference frequency: 144 MHz for VHF, 435 MHz for UHF.
  - The HF transformer coupler is assumed flat.
  - The coupled lines are assumed to change by 20·log10(f/f_ref) dB. This is the rule of thumb for an electrically short coupled line, to be measured.
- **Detector input:** FWD at 0.1 W and 10 W, after coupling plus a 10 dB pad (DA). At total reflection the REV detector sees the same level; at SWR 1.5 (return loss 14 dB) it sees 14 dB less.
- **Power range:** the design range for all modules is 0.1–10 W (DA).
  - The 10 W class comes from #191.
  - The lower end is for low-power radios (#23) and is a DA.
- **Uncertainty target:** the #191 proposal applies to every band. It is a target, not verified:
  - SWR ±0.15 for SWR 1–3;
  - power ±10 %;
  - directivity ≥ 25 dB;
  - insertion loss ≤ 0.5 dB.
- **Status:** "unverified" means no bench evidence exists for that band.

| Band | Limits MHz (ADIF) | Module / coupler | Coupling dB (DA) | Detector FWD input dBm at 0.1 / 10 W (DA) | Power range (DA) | Uncertainty target (#191) | Status |
|---|---|---|---|---|---|---|---|
| 160 m | 1.8–2.0 | HF / transformer | 30 | −20 / 0 | 0.1–10 W | SWR ±0.15, P ±10 %, D ≥ 25 dB, IL ≤ 0.5 dB | unverified; lowest frequency, ferrite directivity at 1.8 MHz is a risk, measure explicitly |
| 80 m | 3.5–4.0 | HF / transformer | 30 | −20 / 0 | 0.1–10 W | as above | unverified |
| 60 m | 5.06–5.45 | HF / transformer | 30 | −20 / 0 | 0.1–10 W | as above | unverified |
| 40 m | 7.0–7.3 | HF / transformer | 30 | −20 / 0 | 0.1–10 W | as above | unverified |
| 30 m | 10.1–10.15 | HF / transformer | 30 | −20 / 0 | 0.1–10 W | as above | unverified |
| 20 m | 14.0–14.35 | HF / transformer | 30 | −20 / 0 | 0.1–10 W | as above | unverified |
| 17 m | 18.068–18.168 | HF / transformer | 30 | −20 / 0 | 0.1–10 W | as above | unverified |
| 15 m | 21.0–21.45 | HF / transformer | 30 | −20 / 0 | 0.1–10 W | as above | unverified |
| 12 m | 24.89–24.99 | HF / transformer | 30 | −20 / 0 | 0.1–10 W | as above | unverified |
| 10 m | 28.0–29.7 | HF / transformer | 30 | −20 / 0 | 0.1–10 W | as above | unverified; top of the HF module, measure at the transition |
| 6 m | 50–54 | VHF / coupled line | 39.2–38.5 | −29 / −9 | 0.1–10 W | as above | unverified; low coupling, less headroom above the detector floor |
| 4 m | 70–71 | VHF / coupled line | 36.3–36.1 | −26 / −6 | 0.1–10 W | as above | unverified |
| 2 m | 144–148 | VHF / coupled line | 30.0–29.8 | −20 / 0 | 0.1–10 W | as above | unverified; first module (#7); rating example 144–146 MHz is `design` |
| 70 cm | 420–450 | UHF / coupled line | 30.3–29.7 | −20 / 0 | 0.1–10 W | as above | unverified; second module (#23, 430–440 MHz) |

Outside the bands the range is characterised as a measurement range only: 30 and 200 MHz at the transitions, plus 1.8 and 500 MHz (#191). At 500 MHz the UHF coupling would be 28.8 dB (DA). No unmeasured range is ever marked qualified.

**Detector window (DA):** about −60 to 0 dBm is planned as the usable input range per detector. This is to be checked against the data sheet and on the bench, including at the upper band end (#191). Below the window, a reading is at the floor and `measure()` gives `invalid` (FWD) or `uncertain` (REV). Above `p_max_w` of the calibration, it gives `invalid`.

## BOM status

`hardware/rfmeter/bom.json` lists each part with its role, quantity, unit and status. `tests/test_rfmeter_bom.py` checks it against `hardware/pool.json`.

**Statuses:**

| status | meaning |
|---|---|
| `in-stock` | the pool counts the lot physically (`arrived-unverified`, `qualified`, `reserved` or `in-use`) |
| `ordered` | the pool books it as `ordered` |
| `missing` | the pool does not have it |

The `claimed_for_191` field says whether the pool holds a claim by #191. In stock is neither qualified nor free.

**Current state:**

| status | parts |
|---|---|
| `in-stock` | AD7606: claimed for #191, provisional until QA. ESP32-S3: type present, no free unit, no claim for #191. CO601: LF diagnosis only, no claim. N cable connectors, RG58, PL-259 to N adapter and adapter set: arrived 2027-01-02 (#144), not counted or checked, no claim. |
| `ordered` | N chassis connectors (piece count pending) |
| `missing` | the three couplers, detectors, pads, terminations, module ID dividers, buffers, temperature sensors, housings, a known 50 ohm load, mismatch references and an RF reference instrument (#39 names a NanoVNA, not in the pool) |

**Rules:**

- **Unidentified assortments do not count.** Parts that an assortment (PASS-MIX, IC-MIX) might contain are counted only after inventory.
- **No purchase from this list.** A missing part is a gap to report in #39/#144 with alternatives, not a purchase (#191).

## Risk and power budget

### RF power per path (DA unless stated)

| Quantity | 10 W design class (#191) | 100 W (architecture goal only, not rated) |
|---|---|---|
| Line power | +40 dBm | +50 dBm |
| Coupled power at 30 dB, per coupled port | 10 mW (+10 dBm) | 100 mW (+20 dBm) |
| Dissipated in the 10 dB pad | about 9 mW | about 90 mW |
| Detector input | 0 dBm | +10 dBm |
| Through-line loss at 0.5 dB IL (#191 target) | about 1.1 W as heat in the module | about 11 W |

- **Worst cases.** The REV branch sees the same as the FWD branch at total reflection: an open or shorted output, or a missing load. At the top of the VHF module, 200 MHz, the coupling rises to about 27 dB (DA), so everything coupled is about 3 dB higher. The pad and termination resistors must carry the 100 W column before any 100 W rating is considered.
- **Maximum input power per path.** Only the rating document limits it (`borg.rfmeter.rating`). All three files are status `design`: stage A design assumptions, not measurements. `design` is the format's "verified: false"; `allowed()` and `check_rating()` then always say `measured` false, with a reason.
  - **VHF:** the 10 W design example for 144–146 MHz (`vhf-module.rating.example.json`).
  - **HF:** `hf-module.rating.design.json`, one entry pair per #191 band from 160 m to 10 m, band edges from `_BANDS`. CW, FM and DATA 10 W at duty 0.5 over 600 s; SSB and AM 5 W average, 10 W PEP. With the flat 30 dB coupler and the 10 dB pad, 10 W gives 0 dBm, the top of the detector window.
  - **UHF:** `uhf-module.rating.design.json`, 70 cm (420–450 MHz) only. At 450 MHz the coupling is 29.7 dB (DA), so 10 W would put +0.3 dBm on the detector, above the window. The limit is therefore 9 W (CW, FM, DATA) and 4.5 W average with 9 W PEP (SSB, AM).
  - **Both:** −10 to 50 °C with derating above 35 °C, taken over from the VHF example as DA. 0.1 W, the lower end of the design range, stays inside the window on every band.
  - **Outside the rated bands** (between amateur bands, 1.25 m, the HF/VHF and VHF/UHF transitions) `check_rating()` still denies ("no rating entry covers this frequency"). Readings above the limit or within the ±10 % uncertainty of it are flagged, never acted on. `tests/test_rfmeter_design_ratings.py` checks the files, the band edges against `_BANDS`, the detector window and these cases with synthetic readings only.
- **Supply.** The base unit is assumed to run from USB 5 V (DA), with no mains in the meter. The supply current of the detectors, the ADC and the MCU is still to be taken from the data sheets and the board QA. The module receives only low-voltage DC.

### Overload behaviour

| Event | What the meter does |
|---|---|
| Detector reading at or above the calibrated `p_max_w`, or saturation not proven absent | `measure()` / `envelope()` give `invalid` (RF_METER.md) |
| Power or PEP above the rating, or within the ±10 % uncertainty of it | `over_rating` or `rating_margin: uncertain`, `rating_ok` false: flags only |
| Power beyond the hardware's physical limit | The pad, termination, detector or through-line may be damaged. The meter cannot protect itself or the radio: there is no fuse or automatic disconnect in the RF path. The protection is the module label for its permitted power and frequency range (#191), plus the operator. |
| Module unplugged or unpowered | The RF line stays through-connected; all readings are `invalid` |
| Loss of the data link | No result; a missing result never counts as "OK" |

### What the meter never does

- It never keys, unkeys, inhibits or interlocks a transmitter. It never changes its power and never sends rig commands. `over_rating` and `rating_margin` are flags in a result, not an interlock (RF_METER.md).
- It never gives a TX release and never replaces a safety gate. A PTT inhibit belongs to #5/#17 only, fail-inactive, after the existing guard. It is not part of this design. The PC817 boards are for galvanically isolated digital status paths only, not for the analogue SWR measurement or unqualified protection functions (dh0kp, #191).
- It never reports SWR 1:1 as a reading, and never reports a peak as PEP without qualification (RF_METER.md).

### Risks

| Risk | Effect | Handling in stage A |
|---|---|---|
| Ferrite coupler directivity at 1.8 MHz and above 25 MHz | SWR band too wide, `uncertain` | measure at 1.8 MHz and the HF/VHF transition (B/C); the result then stays `uncertain`, it is not hidden |
| Coupled-line coupling falling toward 6 m | Less headroom above the detector floor at 0.1 W | the 6 m row carries the risk; the pad can be smaller on VHF (DA) |
| UHF connectors and adapters above 300 MHz | Mismatch that is not the antenna | N on the UHF path; adapters enter the error budget; F (75 ohm) adapters are never used |
| Heat in the through-line or ferrite at duty above the rating | Drift, damage | duty and temperature limits in the rating; temperature sensor per module (missing) |
| Ordered or unverified parts taken as usable | Wrong qualification | BOM status follows the pool; `in-stock` is not qualified |
| Design values read as measured | False acceptance | every value is marked DA or a #191 target; the rating stays `design` until bench evidence |

## Open (next steps)

- Bench evidence B/C per module after a separate lab release.
- Measured rating files per module (status `measured` with evidence) once the B/C bench evidence exists; until then all ratings stay `design`.
- The detector choice after the data sheet check.
- Pool claims in #144 for the MCU and the connectors.
- Gap reports for the missing parts in #39.
- Command Deck view (#49).
