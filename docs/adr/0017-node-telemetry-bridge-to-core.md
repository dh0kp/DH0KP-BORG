# ADR-0017: Telemetry bridge from the Wi-Fi node to the core (stage 2a)
Status: accepted (#22). Operator decision of 2026-12-27 (dh0kp, recorded in #22): BORG-01 may register through this bridge as the telemetry-only module `BORG-01-WIFI`, without guard, PTT or control, as described here. Stage A software; the live run with BORG-01 is stage B (receive only). The decision releases no transmission and opens no gate. This ADR fulfils N16 only in part (no guard manifest, `health` is not `borg.node.health` 0.1).

## Context
- **What exists:** since firmware 0.4.4 BORG-01 runs without USB and sends signed `BORG/1` telemetry over Wi-Fi (ADR-0015, bench reports in #22). The core registry (`borg.core`) knows modules only through signed `register`/`heartbeat` messages from `NodeClient`, and only on loopback (#2, #60).
- **The gap:** the core does not see the Wi-Fi node. N16 asks for register and heartbeat, but ADR-0015 kept the node send-only and the core off the LAN on purpose.

## Decision
1. **A bridge on the host, not a new node protocol.** `tools/node_bridge.py` (`borg.node.bridge`) receives the node's telemetry, checks it with `telemetry.Receiver` (HMAC, replay per boot), maps one telemetry node id to one core module and registers that module once with its manifest. It then sends a heartbeat for each accepted `BORG HB` line, at most every `--min-interval` seconds (default 3). The node sends `BORG HB` every 2 s, so with one lost datagram the gap between two heartbeats to the core is at most `min-interval + 4` s; that must stay below the core TTL (default 10 s), otherwise the module flips to STALE in normal operation.
2. **The node does not change.** It stays send-only. The bridge sends nothing to the node and the core stays on loopback (`NodeClient` refuses other addresses).
3. **Telemetry-only manifests.** The bridge refuses a manifest with role `guard` or any capability whose safety class is not `none`. Anyone who holds the telemetry key could make the module look alive, so such a heartbeat must never make a guard fresh or stand for a PTT or motor path. The example is `contracts/nodes/borg-01-wifi-telemetry.json` (module `BORG-01-WIFI`, a logical module of BORG-01, capability `telemetry.wifi`, `bench-pending`). It lies outside `contracts/examples/` so that the simulated core does not load it as a static module; the tests validate it.
4. **Two keys, separate.** The telemetry key (node ↔ bridge) and the core node key (bridge ↔ core keyring) are different files with different contents (the tool refuses equal keys), hex, mode 600, outside the repository. The core keyring decides which module ids the bridge may report (`modules`).
5. **Failure goes to stale.** No telemetry, no heartbeat: the module turns `STALE` after the registry TTL. A core restart answers 409; the bridge registers again. An unreachable core is logged; the bridge keeps receiving.

## Limits
- **Telemetry now acts on the core.** ADR-0015 accepted replays after a receiver restart because telemetry was display only. Through the bridge, someone who recorded datagrams can make a dead `BORG-01-WIFI` look OK once after a bridge restart. That is tolerable only because the module is telemetry-only (safety class `none`, never a guard); it is the reason for decision 3.
- The heartbeat proves that signed telemetry reached the host, not that any function of the node works.
- The `health` body carries source, boot id and seq only; the core does not evaluate it yet.
- Live run with BORG-01 on 2026-12-27 (#22): core as a foreground process on loopback, bridge 60 s, 16 heartbeats, module `ok`, then `stale` after the bridge stopped. Not tested: core restart during a run, continuous operation, the core as a service (host GO missing, #24).

## Not in this ADR
Commands or PTT over the network (needs #5 and the operator decision in #30), OTA over Wi-Fi (N10–N14), audio over Wi-Fi.
