# Rotor: simulation and azimuth controller (#8)

Status: **stage A (ADR-0016), simulation only.** `src/borg/rotor/` holds a rotor model, a controller and a closed loop. `tests/test_rotor_sim.py` holds the scenario tests, `tests/test_rotor_search.py` those of the azimuth search (#14).
This is **no hardware acceptance**. No rotor was surveyed, connected or moved. There is no Modbus driver, no relay driver and no actuator code. A direct motor connection still needs the suitability check of #8 (GUARD.md H4–H6).

## Pieces
| Module | Role |
|---|---|
| `borg.rotor.sim` | `RotorSim`: deterministic model. The caller gives the time (`advance_to(t)`), and the model integrates in fixed 10 ms sub-steps. Its only motor input is `set_drive(None/CW/CCW)`. |
| `borg.rotor.controller` | `RotorController`: target azimuth → actual azimuth. It moves only through `MotorGuard.move()` and `stop()` and sends the heartbeat. |
| `borg.rotor.loop` | `SimLoop`: one step is one firmware period (F1): input scan → `MotorGuard.tick()` → controller → motor input = `MotorGuard.drive` → invariant check → model step. |
| `borg.rotor.search` | `RotorSearch` (#14): azimuth search on a measured signal above the controller, with the simulated signal `SimSignal`. See "Search". |

`borg.guard.MotorGuard` is unchanged. It stays the only place that decides whether the motor runs.

## Model (`RotorSimConfig`)
- Mechanical azimuth: CW increases it. The usable range is `min_az_deg..max_az_deg`: 0..360, or for example 0..450 with overlap. That is the same idea as rotctld's `min_az` and `max_az`.
- Rate `rate_dps` with spin-up (`spinup_s`) and run-down (`coast_s`). An optional brake engages `brake_delay_s` after the power goes off and stops the rotor within `brake_stop_s`.
- Limit switches sit `switch_overtravel_deg` beyond the range, or anywhere with `ccw_switch_deg` and `cw_switch_deg`. With `switch_cuts_power` the switch cuts the motor in its direction, like the original stops (H4). The mechanical stops sit `hard_overtravel_deg` beyond the range.
- E-stop contact `estop_pressed`: it cuts the motor directly (H4), and the loop also reports it to the guard.
- Position sensor: quantised to `resolution_deg`, with Gaussian noise `noise_deg` from a fixed `seed`. Faults: `freeze_sensor()` (the reading sticks), `sensor_failed` (no reading at all).
- Load: `rate_scale` below 1 means a heavy or iced rotor, and 0 means a jammed one.
- Diagnostic counters: commands against an active switch, power against the current motion, and sub-steps spent against a mechanical stop.

## Controller (`ControllerConfig`)
- **Target:** a compass azimuth 0..360, or a mechanical target with `set_mech_target`. The controller picks the mechanical candidate `az + k·360` inside `min_az..max_az` that is nearest to the position. It never passes an end, so it takes the shortest *allowed* path. Example: on 0..360, a move from 350 to 10 turns 340° CCW.
- **Refused targets** (`Reject`, with a reason, and nothing moves): not a number, out of range, an unacknowledged fault, no position reading, guard not enabled, limit switch active in the needed direction, or an expected travel time at or above the guard's `motion_timeout_s`.
- **Dead band:** `deadband_deg`. A target inside it gives no move.
- **Run-down:** the controller stops `stop_lead_deg` before the target and waits `settle_s`. It then checks the position and makes at most `max_corrections` short correction moves. Otherwise it reports `NOT_SETTLED`.
- **Direction change:** stop first. The guard enforces `reverse_dead_time_s`, also after boot. The controller keeps asking until the guard accepts, or reports `START_DENIED` after `start_timeout_s`.
- **Travel timeout per move:** expected time × `timeout_factor` + `timeout_margin_s`, giving `MOVE_TIMEOUT`. The guard's `motion_timeout_s` is the backstop and gives `GUARD_STOPPED`.
- **Progress watch:** after `start_grace_s`, the position must advance by at least `progress_min_deg` in the commanded direction every `progress_window_s`. Otherwise the controller reports `STALLED` (frozen sensor or jammed rotor) or `WRONG_DIRECTION` (for example a reversed sensor).
- **Guard stops:** if `drive` no longer matches the command, the controller reports `ESTOP`, `LIMIT` or `GUARD_STOPPED`. The last case covers link loss, a timeout and an interlock, and the guard event goes into the reason.
- **Heartbeat:** sent on every `update()`. If the controller stops running, the guard's link watchdog stops the motor. When the controller comes back it does not restart anything: it reports `GUARD_STOPPED`, and the guard needs a new local enable.
- **Faults:** every fault stops the motor and latches until `acknowledge()`. States are in `CtrlState`, faults in `Fault`. The event log is `controller.events` and the guard's log is `guard.events`.
- **Sources:** the controller uses the non-local source `rotor-controller`. Only the local operator can enable the guard or clear a lockout (GUARD.md rule 2).

## Scenarios (tests/test_rotor_sim.py)
Each scenario checks two invariants on every step: the motor is powered only while `MotorGuard.drive != None` and in that direction, and it is never driven towards an active limit switch. It also checks that the motor is never powered against the current motion and that a mechanical stop is never reached.

| Scenario | Expectation |
|---|---|
| Normal moves CW and CCW, 350→10 without overlap, with brake | at the target within the dead band; one direction per move |
| Target inside the dead band | no move |
| Direction change during a move | stop, then a gap of at least the dead time, then the other direction; also the dead time after boot |
| Limit switch in the travel direction (with and without the hardware cut) | stop at the switch, fault `LIMIT`, that direction refused, the other one free; unknown limits after boot count as active |
| E-stop during a move | motor off in the same step, guard `LOCKOUT`, a release alone does not clear it |
| Heartbeat loss (controller hangs) | guard `link-lost` within `link_timeout_s` plus one step; no restart on return |
| Frozen sensor, failed sensor, jammed rotor, reversed sensor | `STALLED`, `ENCODER_LOST`, `STALLED`, `WRONG_DIRECTION`, each with a stop |
| Rotor too slow | controller `MOVE_TIMEOUT`; with a large controller margin the guard's `motion-timeout` acts |
| Overlap 0..450 | nearest allowed mechanical target, a move across north, an explicit mechanical target |
| Target outside | refused with a reason, nothing moves |
| Boot and reset during a move | motor stopped at once and stays stopped; the target is forgotten |

## Assumptions: placeholders until the operator's survey
Rotor type, supply voltage, rate (6°/s, that is 60 s per turn), spin-up (0.3 s), run-down (0.5 s), brake, limit switch positions, the range (0..360 or 450), the position sensor (0.5° resolution, noise) and every controller value are **placeholders**. They are not measured values. The operator's survey (#8) replaces them. Then `motion_timeout_s` follows the measured full-turn time (GUARD.md, at most 1.5×, a voluntary quality standard), and `stop_lead_deg` and `settle_s` follow the measured run-down.

Classification (ADR-0016): stop before reversing, limits, e-stop and the link watchdog are the guard rules of GUARD.md (operator contract #5). The dead band, the corrections and the progress watch are voluntary quality standards of this repo.

## Limits
- One axis (azimuth), no elevation. Rigid body without backlash, wind load or cable twist.
- The inputs are scanned once per step (0.1 s). Between a switch closing and the next scan, only the hardware cut (H4) protects the end. The test without the cut shows that the run-down then reaches slightly past the switch.
- The sensor is linear and ideal apart from quantisation, noise, freezing and failure. There is no drift, no non-linearity of a potentiometer and no ADC.
- No rotctld or Modbus connection. `borg.adapters.hamlib.RotctldClient` stays read-only, and motion stays not released.
- Automatic signal optimisation (#14) sets its targets through this controller (see "Search" below). Its motion still needs the local enable and stays under MotorGuard.

## Search (#14, `borg.rotor.search`)
Status: **stage A, simulation only.** The search runs against `SimSignal`, a simulated antenna and source. No real receiver, antenna or rotor was used. A simulated search is no acceptance.

### Pieces
| Piece | Role |
|---|---|
| `locator_heading(own, other)` | Great-circle azimuth (0..360) and distance in km between two locator centres. It reuses `borg.contest.locator` and `borg.logbook.geometry.azimuth_deg`. Same centre gives `ValueError`, a bad locator `LocatorError`. |
| `AntennaPattern` | Placeholder Yagi pattern in dB over the angle off boresight: main lobe `-12·(θ/hpbw)²` (−3 dB at hpbw/2), side lobes at `-sidelobe_db` with nulls every hpbw, back lobes at `-front_back_db` beyond 90°, floor `-floor_db`. |
| `SimSignal` | Source at compass azimuth X with level `source_dbm` over `noise_floor_dbm`. RSSI is the power sum of signal and noise floor plus Gaussian noise `noise_db`, optional sine fading (`fade_db`, `fade_period_s`) and impulse outliers (`outlier_prob`, `outlier_db`). SNR = RSSI − noise floor. One generator with a fixed `seed`. `measure_fn(sim)` reads the true antenna azimuth of the model. |
| `RotorSearch` | State machine above `RotorController`. It moves only through `set_mech_target()` and `stop()`, so MotorGuard decides every motion. Call `update(now)` once per period before the loop step; `run(loop, search, max_s)` does that for a `SimLoop`. |

### Measurement strategy (`SearchConfig`)
1. **Start direction:** a compass azimuth, normally from `locator_heading()`. Of the mechanical candidates `az + k·360` inside the range, the search takes the one with the widest window, then the nearest to the position. The window is `±window_deg` (60°) around it, clipped to `min_az..max_az`. A window never crosses an end: on a 0..360 rotor, a start at 5° gives the window 0..65, and a source at 355° is "not found", not reached by a full turn. With overlap (0..450) a start at 350° gives 290..410 and crosses north.
2. **Coarse grid:** first the start direction, then CCW in `coarse_step_deg` (15°) steps to the lower edge, then from start + step CW to the upper edge.
3. **At every position:** the controller reports at-target, then `settle_s` (1 s) wait, then a measurement window of `samples` (9) readings every `sample_interval_s` (0.2 s). The value is the median (default) or the mean. Any motor drive during settling or measuring aborts the search.
4. **Decision after the coarse grid:** "not found" if the best value is below `min_level` (12, meant as SNR dB), or if it rises less than `min_prominence_db` (6 dB) above the median of the grid.
5. **Fine grid:** positions `best ± k·fine_step_deg` (5°) inside one coarse step and inside the window, swept from the nearer end.
6. **Estimate:** a least-squares parabola over all coarse and fine values within one coarse step of the best position, using the sensor positions. Its vertex, limited to the span of those points, is the best azimuth. A best position within half a fine step of the window edge gives "not found" (`peak-at-window-edge`): the maximum may be outside.
7. **End:** move to the best azimuth, optionally measure there once more (`verify_final`), state `FOUND`. With "not found" the rotor returns to the start direction and the state is `NOT_FOUND`. It never moves to a guessed edge.

**Protocol:** `search.protocol` holds one `Measurement` per window: phase, commanded mechanical azimuth, sensor position, start and end time, all samples and the value. `search.events` holds the state changes. The same seed and the same inputs give the same protocol (tested).

### Safety
- **Release:** `start()` needs `release(LOCAL, now)` first. The release is used by one start, expires after `release_timeout_s` (30 s) and is dropped by a refused start. Other sources (network, API, controller) are refused. The search never enables MotorGuard; the guard needs its own local enable (GUARD.md rule 2).
- **Manual override:** `search.stop()` or `RotorController.stop()` stops the motor in the same period and ends the search (`operator-stop`). A manual target given to the controller ends the search (`manual-override`). The search then leaves the controller to the operator and issues nothing more.
- **Abort:** a controller fault (e-stop, limit, stall, encoder loss, …), a guard state other than ENABLED or MOVING (lockout, link loss, enable timeout), a lost position or signal reading, a refused target, `max_moves` (40) or `max_duration_s` (240 s) stop the controller and end the search as `ABORTED`. A controller fault stays latched until the operator acknowledges it.
- **No restart:** an ended search does nothing on `update()`. A new run needs a new local release.

### Scenarios (tests/test_rotor_search.py)
| Scenario | Expectation |
|---|---|
| Locator vectors (Ed Williams, Aviation Formulary: LAX→JFK 66°, 2144 nm; Wikipedia "Great-circle navigation": Valparaíso→Shanghai −94.41°, 168.56°), north, south, east | azimuth within ±1°, distance within 1 % |
| Sources at several positions, seeds 1–3; across north with overlap; window clipped at the end; fading and outliers; mean instead of median | `FOUND`, estimate and rotor within 4° of the source, rotor inside the window while searching |
| Same seed twice, other seed | identical protocol and events; different samples |
| Source behind the window, just outside it, too weak, flat signal, behind the end of a 0..360 rotor | `NOT_FOUND` with reason, rotor back at the start direction and standing |
| No release, network release, expired release, guard not enabled, second start | refused, nothing moves |
| Operator stop (search or controller), manual target while moving or measuring | `ABORTED` at once; with a manual target the controller's move goes on alone |
| E-stop, limit switch inside the window, heartbeat loss, sensor failure, no signal reading | `ABORTED`, rotor standing, no restart when the controller returns |
| Move limit, time limit | `ABORTED`, rotor standing |

Every scenario also checks the invariants of the rotor scenarios: the motor is powered only while `MotorGuard.drive != None` and in that direction, never towards an active limit, never against a mechanical stop.

### Assumptions and limits
- Every value in `SearchConfig`, `AntennaPattern` and `SimSignal` is a **placeholder**: window, steps, settle time, window length, thresholds, limits, pattern, levels, noise and fading. The thresholds `min_level` and `min_prominence_db` need measurements with the real receiver; with RSSI instead of SNR, `min_level` must be set in dBm or switched off.
- Classification (ADR-0016): the local release, the manual override, the abort on faults and the limits are this repo's operator rules for automatic motion on top of the guard rules of GUARD.md (operator contract #5). The strategy, thresholds and tolerances are voluntary quality standards.
- A strong source outside the window can show up through a side or back lobe. The level threshold catches it only when the main-lobe level is known roughly; the search cannot tell lobes apart otherwise.
- The signal is sampled only while the rotor stands. Propagation, multipath, polarisation and elevation are not modelled. Fading is a slow sine, outliers are single impulses.
- Real RSSI/SNR is not part of this step. It comes later from a receiver path (for example rig_service or hamlib `get_level`) behind the same `measure(now)` callable. The search itself does not transmit and does not need TX.
