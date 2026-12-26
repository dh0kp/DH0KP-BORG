# Guard: fail-safe TX/PTT and actuator contract (#5)

Status: simulation only. `src/borg/guard.py` is a reference state machine with tests in `tests/test_guard.py`.
It is no physical validation, and no RF transmission or motor movement was performed.

## TX/PTT
```mermaid
stateDiagram-v2
  [*] --> INHIBITED: boot / reset
  INHIBITED --> ARMED: authorize(local)
  ARMED --> KEYED: request_ptt and link alive and no HW inhibit
  KEYED --> ARMED: release_ptt
  KEYED --> INHIBITED: link lost / HW inhibit
  KEYED --> LOCKOUT: TX time-out
  ARMED --> INHIBITED: arm time-out / revoke / HW inhibit
  LOCKOUT --> INHIBITED: local_clear_lockout(local)
```

## Actuator (rotor)
```mermaid
stateDiagram-v2
  [*] --> STOPPED: boot / reset
  STOPPED --> ENABLED: enable(local)
  ENABLED --> MOVING: move(dir) and link alive and limit free and dead time elapsed and not keyed
  MOVING --> ENABLED: stop / limit / reverse request / TX keyed
  MOVING --> STOPPED: link lost / motion time-out
  ENABLED --> STOPPED: enable time-out / disable
  STOPPED --> LOCKOUT: e-stop (from any state)
  LOCKOUT --> STOPPED: local_clear_lockout(local)
```

## Rules
1. Default after boot, reset or brown-out: PTT released, motor stopped. A reset also counts as a link loss.
2. Only a local source (`"local"`: physical control at the node) can authorize TX, enable the motor or clear a lockout. Network and API sources can at most request PTT or motion inside a valid local authorization.
3. Faults (link watchdog, time-outs, hardware inhibit, limit switch, e-stop) switch the output off at once. Clearing a fault never switches it on again.
4. A TX time-out latches a lockout by default. An e-stop always does.
5. Direction change: stop first, then wait the dead time (`reverse_dead_time_s`). Both directions are never driven at once.
6. Optional mutual interlock: no rotor movement while PTT is keyed.
7. A clock that runs backwards counts as a fault and fails safe.

Default timeouts (`TxConfig`, `MotorConfig`) are placeholders, not measured values. Each station sets and documents them for its legal and technical situation.

## Hardware interlock requirements (normative for nodes, unverified)
Software is not enough. Every TX or actuator node additionally needs:
- **H1** The PTT driver is passively off: a pull-down/pull-up keeps it inactive while the MCU is in reset, booting or has its pins floating. Bootstrap/strapping pins are not used for PTT or motor outputs.
- **H2** A hardware TX inhibit (switch or jumper) in series with the PTT driver that software cannot override.
- **H3** An independent hardware time-out (monostable or watchdog-gated driver) that releases PTT if the MCU hangs.
- **H4** Rotor: hardware direction interlock (relay contacts wired so CW and CCW are mutually exclusive), the original limit stops kept, and a local e-stop that cuts motor power directly.
- **H5** Motor power and mains are galvanically isolated from the development board. No direct mains connection (SECURITY.md).
- **H6** Bench test of H1–H4 with a dummy load and measured release times before any manifest declares `physically-accepted`, as required by gate E1 in docs/CONTRACTS.md once #1 is merged.

Open: mapping onto firmware (#22, #23), regulatory release conditions (#17), measured release times (awaiting bench evidence).
