# Guard: fail-safe TX/PTT and actuator contract (#5)

Status: simulation only. `src/borg/guard.py` is a reference state machine with tests in `tests/test_guard.py`.
It is no physical validation, and no RF transmission or motor movement was performed.

## TX/PTT
```mermaid
stateDiagram-v2
  [*] --> INHIBITED: boot / reset (LOCKOUT is kept)
  INHIBITED --> ARMED: authorize(local)
  ARMED --> KEYED: request_ptt and link alive and no HW inhibit
  KEYED --> ARMED: release_ptt / interlock
  KEYED --> INHIBITED: link lost / HW inhibit / arm time-out / revoke
  KEYED --> LOCKOUT: TX time-out
  ARMED --> INHIBITED: arm time-out / revoke / HW inhibit
  LOCKOUT --> INHIBITED: local_clear_lockout(local)
```

## Actuator (rotor)
```mermaid
stateDiagram-v2
  [*] --> STOPPED: boot / reset (LOCKOUT is kept)
  STOPPED --> ENABLED: enable(local) and e-stop released
  ENABLED --> MOVING: move(dir) and link alive and limit free and dead time elapsed and no interlock
  MOVING --> ENABLED: stop / limit / reverse request / interlock
  MOVING --> STOPPED: link lost / motion time-out
  ENABLED --> STOPPED: enable time-out / disable
  STOPPED --> LOCKOUT: e-stop pressed (from any state)
  LOCKOUT --> STOPPED: e-stop released and local_clear_lockout(local)
```
Closed-loop simulation of a rotor behind this guard (controller, limits, overlap, sensor faults): docs/ROTOR.md (#8, stage A).

## Rules
1. Default after boot, reset or brown-out: PTT released, motor stopped. A reset also counts as a link loss.
   After a reset, HW inhibit, limit switches and e-stop are *unknown and treated as active* until their input levels are read again (`set_hw_inhibit`, `set_limit`, `set_estop`). The reverse dead time applies to both directions, because the motor may still be running down.
2. Only a local source (`"local"`: physical control at the node) can authorize TX, enable the motor or clear a lockout. Network and API sources can at most request PTT or motion inside a valid local authorization.
3. Faults (link watchdog, time-outs, hardware inhibit, limit switch, e-stop) switch the output off at once. Clearing a fault never switches it on again.
4. A TX time-out latches a lockout by default. An e-stop always does. A lockout survives reset. Firmware must keep it in reset-surviving storage (RTC/NVS) or treat every cold boot as locked out. A motor lockout is cleared locally, and only once the e-stop input reads released.
5. Direction change: stop first, then wait the dead time (`reverse_dead_time_s`). Both directions are never driven at once.
6. Mutual interlock (`couple(tx, motor)`): no keying while the rotor moves and no motion while keyed. Output properties re-check inhibits and interlocks on every read, so they react without waiting for a `tick()`. If both would ever be active at once, both read off.
7. A clock that runs backwards counts as a fault and fails safe.

Default timeouts (`TxConfig`, `MotorConfig`) are placeholders, not measured values. Each station sets and documents them for its legal and technical situation.

## Timeouts and their reasons (#5)
The defaults are placeholders. This table gives the reason for each timeout and the relation it must keep. `borg.guard.timeout_findings(tx, motor, tick_s=…, radio_tot_s=…, motor_full_turn_s=…)` checks the relations, but it does not make a value legal or measured.

| Timeout | Default | Why it exists | Must hold |
|---|---:|---|---|
| `link_timeout_s` (TX and motor) | 2 s | A lost control link must stop TX and motion; the host or network failing never keeps an output on. | Shortest timeout of the guard; `tick_s` ≤ ¼ of it (F1). |
| `tx_timeout_s` | 120 s | Ends a keying that nobody ends, also a stuck "PTT on" from the host; latches a lockout. | < `arm_timeout_s`; where the radio has a TOT: `tx_timeout_s + tick_s` < the TOT **as set on the radio**, because the guard acts only in `tick()`. Only then does the guard end first and latch. K1 adapter: ADR-0013 sets the radio TOT to at most 180 s (amendment of 2026-12-29, #23; 15 s before), so a K1 station profile keeps `tx_timeout_s + tick_s` below the TOT that is actually set (the example: 14 s at 0.5 s tick, assumed TOT 180 s). The TOT is the operator's setting on the radio. |
| `arm_timeout_s` | 300 s | A local authorization does not stay valid while the operator walks away. | > `tx_timeout_s`. |
| `lockout_on_tx_timeout` | on | A TX timeout is a fault: after it only a local clear allows keying again. | Should stay on. |
| `motion_timeout_s` | 60 s | A move that does not end (stall, missed limit) is stopped. | < `enable_timeout_s`; ≤ 1.5 × the measured full-turn time of the rotor (voluntary margin of this repo for start-up and slow end of travel, not a measured value). |
| `enable_timeout_s` | 300 s | Like `arm_timeout_s` for the motor. | > `motion_timeout_s`. |
| `reverse_dead_time_s` | 1 s | The motor stops before it reverses; also after a reset. | > 0; the rotor's real run-down time is a bench value (H6). |

Station profiles: a station writes its values as a `borg.guard-profile` 0.1 file (example: `contracts/station/guard-profile.k1-adapter.example.json`) and checks it with `python3 tools/check_guard_profile.py FILE`. The check runs `timeout_findings`, refuses unknown keys and demands a `sources` entry for every value that comes from outside the guard (`radio_tot_s`, `motor_full_turn_s`), so an assumed value says that it is assumed. A TX profile must state `radio_tot_s`. A valid profile is a consistent configuration, not a TX release and not a measurement.

Classification (ADR-0016): the radio TOT is the operator's rule in ADR-0013 (operator contract): at most 15 s, raised to at most 180 s by the operator on 2026-12-29 (#23). The rule that the guard's TX timeout plus one tick stays below the set TOT is a requirement derived by the lane, and the factor 1.5 is a voluntary quality standard. None of them is a measurement. Full-turn time and release times are bench values and still open (H6).

## Hardware interlock requirements (normative for nodes, unverified)
Software is not enough. Every TX or actuator node additionally needs:
- **H1** The PTT driver is passively off: a pull-down/pull-up keeps it inactive while the MCU is in reset, booting or has its pins floating. Bootstrap/strapping pins are not used for PTT or motor outputs.
- **H2** A hardware TX inhibit (switch or jumper) in series with the PTT driver that software cannot override.
- **H3** An independent hardware time-out (monostable or watchdog-gated driver) that releases PTT if the MCU hangs.
- **H4** Rotor: hardware direction interlock (relay contacts wired so CW and CCW are mutually exclusive), the original limit stops kept, and a local e-stop that cuts motor power directly.
- **H5** Motor power and mains are galvanically isolated from the development board. No direct mains connection (SECURITY.md).
- **H6** Bench test of H1–H4 with a dummy load and measured release times before any manifest declares `physically-accepted` (gate E1 in docs/CONTRACTS.md).

## Firmware requirements
- **F1** Call `tick()` on a fixed period of at most a quarter of the shortest time-out (e.g. ≤ 0.5 s at a 2 s link timeout), independent of network traffic. The output properties re-check inhibits and interlocks on every read, but time-outs and the link watchdog act only in `tick()`. H3 catches a hung tick loop in hardware.
- **F2** `heartbeat()` checks the watchdog against the previous heartbeat before refreshing it, so a late heartbeat cannot hide a link loss.

## Mapping onto the BORG-01 firmware (0.7.2, #22, #23)
`src/borg/guard.py` is the reference model. The node does not run it: `firmware/borg-node/main/main.c` implements the TX part of it directly in its PTT task, and `src/borg/radio_tx.py` adds the host's limits. This table maps each guard concept onto the code as merged. `tests/test_guard_firmware_map.py` checks that every value here equals the constant in the code, so the table cannot drift. Software and build only: no release times were measured (H6 stays open).

| Guard concept | Firmware or host | Constant | Value | Behaviour |
|---|---|---|---:|---|
| `tick()` period (F1) | node, PTT task | `PTT_TICK_MS` | 10 ms | One FreeRTOS tick. F1 holds: 10 ms ≤ ¼ of the 1000 ms watchdog. |
| `link_timeout_s` | node | `PTT_WATCHDOG_MS` | 1000 ms | No K (text, frame or Wi-Fi `ptt_k`) for 1 s releases PTT and latches. |
| Heartbeat while keyed | host | `KEEPALIVE_S` | 0.2 s | The host repeats K every 0.2 s, five times per watchdog period. |
| Link loss | node | `'R'` from netctl | – | The Wi-Fi session ending releases PTT at once (`ptt_release("link")`), without waiting for the watchdog. |
| `tx_timeout_s` | host | `VOICE_MAX_S` | 180 s | The host ends a transmission after 180 s and needs a new press. |
| `tx_timeout_s` (fallback) | node | `PTT_MAX_MS` | 185000 ms | The node releases after 185 s and latches; behind the host and the radio TOT of 180 s (ADR-0014 amendment 4). |
| No signal (no guard.py counterpart) | host | `NO_SIGNAL_S` | 20 s | Voice without signal for 20 s ends the transmission. |
| No signal (fallback) | node | `PTT_NOSIGNAL_MS` | 25000 ms | Keyed over Wi-Fi or USB frames without signal for 25 s: release and latch. Not for the old serial PTT, whose audio the node does not see. |
| `lockout_on_tx_timeout` | node | `locked` | on | Watchdog, maximum and no-signal latch: a later K does not key again. Only a release (Wi-Fi `ptt_u`, `U` frame, `PTT U`) unlocks. |
| `INHIBITED` at boot or reset | node | `ptt_start()` | – | The level is set high (released, open drain) before the pin mode; boot leaves PTT released. |
| `arm_timeout_s`, `authorize(local)` | – | – | – | **No counterpart.** The operator's press on the page is the GO for each transmission (ADR-0014 amendment 2026-12-29). The node has no arming state. |
| HW inhibit (H2), HW time-out (H3) | – | – | – | **Not documented for BORG-01.** The software limits above do not replace them; they stay open in H6. |

Classification (ADR-0016): the 1 s watchdog, the maximum and the no-signal limits are operator contract (ADR-0014 and its amendments). That the host acts before the node is a requirement derived by the lane. None of the values is a measurement.

Open: regulatory release conditions (#17), measured release times and the rotor's full-turn time (awaiting bench evidence).
