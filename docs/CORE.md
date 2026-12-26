# Core registry (#2), first increment

`src/borg/core/registry.py` holds the registry of the portable Linux core. It is pure logic with injected time and needs only the standard library. No service, no network and no installation yet.

- **Registration** accepts only manifests that pass `borg.manifest.validate` (rules S1–S3, E1, E2, W1 from docs/CONTRACTS.md). A module cannot change its role on re-registration.
- **Health:** `ok` while the last heartbeat is within the TTL, otherwise `stale`. A clock running backwards counts towards `stale`.
- **Guard resolution** (the registry duty from S2) applies to every `tx`/`actuator` capability. The result is `ok` (registered, role `guard`, alive), `missing`, `not-a-guard` or `stale`.
- **Discovery:** `capabilities(now, interface=…, status=…, available_only=…)`. `available` means the module is alive and, for tx/actuator, the guard status is `ok`.
- **Snapshot:** `snapshot(now)` returns a JSON-serializable view (`borg.core.registry-snapshot` 0.1) including `problems`.

**Safety boundary.** The registry is an inventory. It never sends commands, and `available` is information for planning and UIs, never an authorization to key or move. A stale module or missing guard changes only what is reported. TX inhibit and motor stop are enforced locally by the guard (#5) and the hardware interlocks.

Open points:
- **No authentication:** any caller can register or heartbeat any module ID, including `BORG-GUARD-*` with role `guard`. That is acceptable for an in-process library. The network API must authenticate registration (per-node identity, #24 credential isolation) before it is reachable beyond loopback.
- **Self-guarding:** a guard module may name itself as `guard_ref` (example `borg-guard-sim.json`), and the registry accepts that as `ok`. Independence from the network comes from the guard's local logic and hardware (H1–H4 in docs/GUARD.md), not from this reference.

## Read-only HTTP API and simulated nodes

`src/borg/core/http.py` (standard library only):

| Method / path | Response |
|---------------|----------|
| `GET /health` | `{"status": "ok" \| "degraded", "problems": [...], "api": "0"}` |
| `GET /v0/snapshot` | Registry snapshot (`borg.core.registry-snapshot` 0.1) |
| `GET /v0/capabilities?interface=&status=&available=1` | Discovery |
| `GET /v0/gates` | Release gates with `check()` per gate (#17), see docs/COMMAND_DECK.md |
| `GET /v0/upstream` | Upstream registry, compact (#46), see docs/COMMAND_DECK.md |
| `GET /ui/` | Read-only COMMAND DECK prototype (#49): only `index.html`, `deck.css` and `deck.js` |
| Anything else | 404, or 405 for any non-GET method (incl. HEAD/OPTIONS) |

- **DNS-Rebinding:** Requests whose `Host` header is not `127.0.0.1`, `localhost` or `[::1]` (optionally with port) get 421.
- **Lock:** Registry responses are built under the registry lock and sent outside it. Gates, upstream and UI files do not touch the registry and are built without the lock.
- **Headers:** every response carries a strict Content-Security-Policy, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer` and `Cache-Control: no-store`.

- **Read-only:** no endpoint registers, changes or commands anything.
- **Loopback only:** `CoreServer` refuses every non-loopback address. `localhost` is accepted only if all of its resolved addresses are loopback. The API has no authentication yet, see the open points above.
- `src/borg/core/sim.py`: `SimulatedNodes` registers manifests and heartbeats them. Single modules can be silenced to simulate a dead node or guard.
- **Foreground run for development:** `PYTHONPATH=src python3 -m borg.core --manifests contracts/examples`. This is not a system service. Installing and starting it on a host belongs to #24 and needs a separate operator GO.

Next increments: authenticated registration and heartbeats from real nodes (#22), and the service/bootstrap plan per #24, without host changes.
