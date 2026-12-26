# Core registry (#2), first increment

`src/borg/core/registry.py` holds the registry of the portable Linux core. It is pure logic with injected time and needs only the standard library. No service, no network and no installation yet.

- **Registration** accepts only manifests that pass `borg.manifest.validate` (rules S1–S3, E1, E2, W1 from docs/CONTRACTS.md). A module cannot change its role on re-registration.
- **Health:** `ok` while the last heartbeat is within the TTL, otherwise `stale`. A clock running backwards counts towards `stale`.
- **Guard resolution** (the registry duty from S2) applies to every `tx`/`actuator` capability. The result is `ok` (registered, role `guard`, alive), `missing`, `not-a-guard` or `stale`.
- **Discovery:** `capabilities(now, interface=…, status=…, available_only=…)`. `available` means the module is alive and, for tx/actuator, the guard status is `ok`.
- **Snapshot:** `snapshot(now)` returns a JSON-serializable view (`borg.core.registry-snapshot` 0.1) including `problems`.

**Safety boundary.** The registry is an inventory. It never sends commands, and `available` is information for planning and UIs, never an authorization to key or move. A stale module or missing guard changes only what is reported. TX inhibit and motor stop are enforced locally by the guard (#5) and the hardware interlocks.

Next increments: HTTP API on loopback only (health, discovery, snapshot), a simulated adapter, and the start/stop plan per #24, without host changes.
