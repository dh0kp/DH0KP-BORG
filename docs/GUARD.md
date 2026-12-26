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

Open: mapping onto firmware (#22, #23), regulatory release conditions (#17), measured release times (awaiting bench evidence).
