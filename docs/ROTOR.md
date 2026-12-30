# Rotor: simulation and azimuth controller (#8)

Status: **stage A (ADR-0016), simulation only.** `src/borg/rotor/` holds a rotor model, a controller and a closed loop. `tests/test_rotor_sim.py` holds the scenario tests.
This is **no hardware acceptance**. No rotor was surveyed, connected or moved. There is no Modbus driver, no relay driver and no actuator code. A direct motor connection still needs the suitability check of #8 (GUARD.md H4–H6).

## Pieces
| Module | Role |
|---|---|
| `borg.rotor.sim` | `RotorSim`: deterministic model. The caller gives the time (`advance_to(t)`), and the model integrates in fixed 10 ms sub-steps. Its only motor input is `set_drive(None/CW/CCW)`. |
| `borg.rotor.controller` | `RotorController`: target azimuth → actual azimuth. It moves only through `MotorGuard.move()` and `stop()` and sends the heartbeat. |
| `borg.rotor.loop` | `SimLoop`: one step is one firmware period (F1): input scan → `MotorGuard.tick()` → controller → motor input = `MotorGuard.drive` → invariant check → model step. |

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
- Later use: automatic signal optimisation (#14) can set targets through this controller. Its motion still needs the local enable and stays under MotorGuard.
