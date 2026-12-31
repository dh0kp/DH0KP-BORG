# Node common base: reference model (#22)

Status: **reference model / simulation only.** `src/borg/node/` is an executable specification in Python (standard library only) that the later ESP32 firmware must satisfy. Tests: `tests/test_node.py`.
It is not firmware. No board was built, flashed or measured, and no RF transmission or motor movement took place. Every capability it declares is `simulated` with `simulation` evidence. Physical acceptance stays **awaiting bench evidence** (gate E1, docs/CONTRACTS.md; H1–H6, docs/GUARD.md).

Modules:

| File | Content |
|------|---------|
| `agent.py` | Node lifecycle (`Node`), reconnect backoff, watchdog, local/network inputs, health report |
| `ota.py` | A/B slots, anti-rollback counter, trial boot and rollback (`OtaManager`) |
| `config.py` | Authenticated configuration with replay counter and safe-direction rule (`ConfigStore`) |
| `profiles.py` | Profile contract `vfo`, `audio-ptt`, `rotor-io`, `telemetry` and manifest generator |

Time is injected (`now`), the Wi-Fi/host link is the callable `connect(now) -> bool`, and messages to the core go to `Node.outbox`. There is no I/O, no socket and no sleep.

## Lifecycle
```mermaid
stateDiagram-v2
  [*] --> BOOT: power-on (guards RX/stop)
  BOOT --> UNPROVISIONED: no credentials in NVS
  BOOT --> CONNECTING: provisioned
  UNPROVISIONED --> CONNECTING: provision(usb)
  CONNECTING --> ONLINE: connect ok (register + heartbeat)
  CONNECTING --> CONNECTING: connect failed, backoff
  ONLINE --> DEGRADED: Wi-Fi lost / host silent (guards RX/stop)
  DEGRADED --> ONLINE: reconnect ok
  DEGRADED --> DEGRADED: connect failed, backoff
  ONLINE --> RECOVERY: watchdog / power loss / OTA reboot / trial expired
  CONNECTING --> RECOVERY: watchdog / power loss
  DEGRADED --> RECOVERY: watchdog / power loss
  RECOVERY --> BOOT: next tick
  RECOVERY --> SAFE: too many unplanned resets (boot loop)
  SAFE --> BOOT: recover(local)
```
Every transition into BOOT, RECOVERY, DEGRADED and SAFE puts both guards into RX/stop (`TxGuard.reset`, `MotorGuard.reset`). Latched lockouts survive.

## Rules
| Rule | Requirement |
|------|-------------|
| N1 | Boot and reset: PTT released, motor stopped, hardware inputs unknown (= active) until read again (GUARD rule 1). |
| N2 | Boot, reset and link loss reset both guards (RX/stop). Lockouts are kept. Only a local clear removes them (GUARD rule 4). |
| N3 | Link loss means a Wi-Fi drop or no host heartbeat for `host_timeout_s`. The node goes DEGRADED, applies N2 and aborts any download in progress. |
| N4 | Reconnect delay `min(cap, base·factor^n) · (1 − jitter·r)`, with `r` from a seeded RNG. It is deterministic per seed and never exceeds `backoff_cap_s`. |
| N5 | The network is never `local`. `authorize`, `enable`, `clear_lockout`, `provision`, `factory_reset`, `recover` and `config_local` are always refused over the network, whatever the message claims. The network can only request PTT or motion inside a local authorization (GUARD rule 2). |
| N6 | Provisioning only over USB and only in UNPROVISIONED. Credentials stay in NVS and never appear in reports. Re-provisioning needs a local factory reset. |
| N7 | Watchdog: if `tick()` stalls longer than `watchdog_s` (in `tick()` itself or in the independent timer `watchdog()`), the reset path is taken (RECOVERY → BOOT). |
| N8 | Boot loop: `max_unplanned_resets` unplanned resets within `boot_loop_window_s` → SAFE. SAFE accepts no network commands and no local authorization. It is latched in NVS (`safe_latched`), so it survives every later reset, power loss and cold start, and it is left only by `recover(local)`. Planned reboots (OTA, local) do not count. |
| N9 | Local operation without a host: guards keep ticking and enforce their time-outs. Telemetry goes to a bounded ring buffer. When it is full the oldest sample is dropped and counted, and the buffer is flushed when ONLINE. |
| N10 | OTA acceptance: size within limit, SHA-256 of the image, header version equals the announced version, version > running and ≥ anti-rollback counter, and a valid signature via the injected `verify(image_bytes, signature, key_id)`. Any failure marks the target slot INVALID. The running slot is unchanged. |
| N11 | A new image boots once as TRIAL. It is CONFIRMED only after a successful health check (ONLINE and a host heartbeat since boot) within `trial_period_s`. Otherwise it is rolled back on the next boot: trial expiry triggers that reboot, and a crash or power loss during the trial does the same. Confirmation raises the anti-rollback counter. |
| N12 | Signatures: real firmware uses an asymmetric signature (e.g. Ed25519/ECDSA with secure boot). Only the public key is on the node. No signing key is ever stored in this repository. The HMAC in the tests is a test double with a public test-only key. |
| N13 | OTA is refused while TX is armed or keyed or the motor is enabled or moving. While a download is in progress, PTT and motion requests are refused. If TX or motion becomes active during a download, the next chunk aborts the download. |
| N14 | Interrupted update (power loss or link loss during the download): the target slot is INVALID and the old slot boots. |
| N15 | Configuration: MAC over the raw message bytes (injected `verify_mac`), matching `node_id`, and a strictly increasing counter. The counter is consumed once a message is authenticated, so a rejected message cannot be replayed later. Unknown keys are rejected and changes are all-or-nothing. Over the network, safety fields move only in the safe direction: time-outs shorter, reverse dead time longer. The other direction needs `local`. |
| N16 | Reports: on connect the node sends its manifest and its local guard manifest (`register`), and then periodic `heartbeat` messages with `borg.node.health` 0.1 (node id, state, firmware/board, slot, resets, guard states, telemetry counters). Both fit `borg.core.Registry.register` / `heartbeat`. |
| N17 | Board binding: an `OtaManager` with `board_profile` accepts only v2 images whose signed header names exactly that board profile. A v1 image, a malformed header or another profile fails with `wrong-board`, and the target slot becomes INVALID. `slot_limit(summary["app_slots"])` derives `max_image_bytes` from a partition table checked by `borg.partitions`. The default of 2 MiB is larger than the 1.875 MiB slots of the 4 MB proposal. |

## Profiles
| Profile | Capabilities (interface, safety class) |
|---------|----------------------------------------|
| `vfo` | `vfo.cat` (`borg.radio.cat`, tx), `vfo.status` (`borg.radio.status`, none), `node.health` |
| `audio-ptt` | `audio.rx` (`borg.audio.stream`, none), `ptt` (`borg.radio.ptt`, tx), `node.health` |
| `rotor-io` | `rotor.position` (`borg.rotor.position`, actuator), `node.health` |
| `telemetry` | `telemetry.sensors` (`borg.telemetry.sensors`, none), `node.health` |

Buses, peripherals and MQTT topics of a concrete node are described by a node profile (`borg.node-profile` v1, [NODE_PROFILES.md](NODE_PROFILES.md), #276).

`node.health` is `borg.node.health`, safety class none. `manifest_for()` builds manifests that pass `borg.manifest.validate` with status `simulated` and simulation evidence. `check_manifest()` adds profile rules: every required capability is present, and no undeclared tx/actuator capability is listed. Profiles with tx/actuator capabilities need a `guard_ref`. `guard_manifest()` describes the node-local guard with role `guard` (`borg.guard.tx` and/or `borg.motor.inhibit`).

## Mapping to firmware duties
- **F1** (GUARD.md, fixed tick period): `Node.tick()` runs the guards' `tick()` independently of network traffic. N7 makes a stalled loop a reset. In firmware, `watchdog()` is a hardware watchdog timer, not a software check. H3 still catches a hung MCU in hardware.
- **F2** (GUARD.md, heartbeat order): the host heartbeat is passed to `TxGuard.heartbeat` / `MotorGuard.heartbeat`, which check the previous heartbeat before refreshing it.
- N2 requires a lockout to survive reset. Firmware must keep it in RTC/NVS or treat every cold boot as locked out (GUARD rule 4). The model keeps the guard objects across resets and does not model a cold-boot NVS restore of lockouts.
- N10/N11 map to a bootloader with A/B partitions, secure boot and an anti-rollback eFuse counter. The model does not name or require any specific SDK.

## Limits
- Simulation only. No board build, no flashing, no timing measurement, no RF, no motor. Physical acceptance stays *awaiting bench evidence*.
- Wi-Fi, USB and the transport to the core are abstract. The core side of authenticated registration exists (docs/CORE.md, `borg.core.auth.NodeClient` signs `outbox` messages for loopback tests). The firmware transport and key storage are not part of this increment.
- The HMAC doubles prove only the control flow of the checks, not the cryptography. Key management and secure boot are firmware/bench topics.
- Default intervals and time-outs are placeholders, not measured values.
- Rotor position, VFO frequency and audio content are not modelled, only their contracts and safety classes.
