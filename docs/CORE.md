# Core registry (#2), first increment

`src/borg/core/registry.py` holds the registry of the portable Linux core. It is pure logic with injected time and needs only the standard library. No service, no network and no installation yet.

- **Registration** accepts only manifests that pass `borg.manifest.validate` (rules S1–S3, E1, E2, W1 from docs/CONTRACTS.md). A module cannot change its role on re-registration.
- **Health:** `ok` while the last heartbeat is within the TTL, otherwise `stale`. A clock running backwards counts towards `stale`.
- **Guard resolution** (the registry duty from S2) applies to every `tx`/`actuator` capability. The result is `ok` (registered, role `guard`, alive), `missing`, `not-a-guard` or `stale`.
- **Discovery:** `capabilities(now, interface=…, status=…, available_only=…)`. `available` means the module is alive and, for tx/actuator, the guard status is `ok`.
- **Snapshot:** `snapshot(now)` returns a JSON-serializable view (`borg.core.registry-snapshot` 0.1) including `problems`.

**Safety boundary.** The registry is an inventory. It never sends commands, and `available` is information for planning and UIs, never an authorization to key or move. A stale module or missing guard changes only what is reported. TX inhibit and motor stop are enforced locally by the guard (#5) and the hardware interlocks.

Open points:
- **Authentication:** the `Registry` library itself stays unauthenticated (in-process callers are trusted). The HTTP API now authenticates node registration and heartbeats with HMAC-SHA256 per node (see "Authenticated node registration" below). The read-only GET endpoints remain unauthenticated and loopback-only.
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
| `GET /v0/deck/modules` | COMMAND DECK module manifest (`borg.deck-modules` 1, #49), see docs/COMMAND_DECK.md |
| `GET /v0/deck/workspaces/radio` | RADIO workspace descriptor (`borg.deck-workspace` 1, #275), see docs/COMMAND_DECK.md |
| `GET /v0/deck/workspaces/log` | LOG workspace descriptor (`borg.deck-workspace` 1, #275), see docs/COMMAND_DECK.md |
| `GET /v0/deck/workspaces/spectrum` | SPECTRUM workspace descriptor (`borg.deck-workspace` 1, #275), see docs/COMMAND_DECK.md |
| `GET /v0/deck/workspaces/academy` | ACADEMY workspace descriptor (`borg.deck-workspace` 1, #52), see docs/COMMAND_DECK.md |
| `GET /v0/deck/workspaces/identity` | IDENTITY workspace descriptor (`borg.deck-workspace` 1, #275), see docs/COMMAND_DECK.md |
| `GET /v0/radio` | RADIO view (`borg.core.radio-view` 0.1, #275): rig state as reported by the optional read-only backend (`--rigctld-port`), `UNKNOWN/RX` without one; `k1_image` lists the 20 newest saved K1 clone images (name, size, UTC time, sha256, never bytes or a path) from the optional `--radio-images DIR`, opened read-only and never created; without it or when unreadable `available: false`. The images directory is private data, never in the repository; no write path |
| `GET /v0/log?limit=&offset=&call=&band=&mode=&path=&since=&until=&country=` | LOG view (`borg.core.log-view` 0.3, #275): latest logbook entries (#31) with the recorded country and the DXCC hint, counts per band, mode, kind, country and DXCC check; optional search with the criteria of the logbook CLI (`total` = matching, `logbook_total` = all); the optional logbook (`--logbook`) is opened read-only (`mode=ro`) and never created; `limit` 1..200 (default 50); no or unreadable logbook gives `available: false`; never `owner_id`; no write path |
| `GET /v0/spectrum` | SPECTRUM view (`borg.core.spectrum-view` 0.1, #275): one power spectrum (64..4096 bins, dBFS) with centre, span, bin width and computation time; the optional source (`--spectrum-sim` or `--spectrum-iq`) is synthetic or a recorded IQ file and always labelled `source: "simulation"`, there is no live source; no source or an error gives `available: false` and `UNAVAILABLE/RX`; any query gives 400 |
| `GET /v0/academy` | ACADEMY view (`borg.core.academy-view` 0.2, #52): the training scenarios shipped in `contracts/academy-scenarios/` (id, title, emission, step counts, maximum points, what is trained), each loaded with `borg.academy.scenario.load`; files that do not load, are refused or repeat an id are counted in `invalid`, not shown; a demo run per scenario from the reference action sets in `contracts/academy-scenarios/reference/` (`borg.academy.reference` v1), replayed in memory only when the reference's `scenario_sha256` matches the scenario file, otherwise `stale` and not run; always `source: "simulation"`, nothing recorded or transmitted; an unreadable directory gives `available: false` and `UNAVAILABLE/RX`; any query gives 400; no write path |
| `GET /v0/identity` | IDENTITY view (`borg.core.identity-view` 0.1, #51): the number of users per role, the live leases (resource, kind, mode, pseudonymous holder id, seconds to expiry, `assignment_void` for `callsign:`; never the fencing token or the site) and the registered training sessions (state as recorded, `supervised_now`, ids, callsign, identifier, band, emission) of the optional in-memory `IdentitySource` passed to `CoreServer(identity=…)`; the command line passes none, so it shows `available: false` and `UNAVAILABLE/RX`; nothing is granted, renewed, released, asked or locked; any query gives 400; no write path. See docs/IDENTITY.md (I10) |
| `GET /ui/` | Read-only COMMAND DECK prototype (#49): only `index.html`, `deck.css` and `deck.js` |
| `POST /v0/nodes/register` | Only with `--node-keys`: signed envelope, see below |
| `POST /v0/nodes/heartbeat` | Only with `--node-keys`: signed envelope, see below |
| Anything else | 404, or 405 for any other non-GET method/path (incl. HEAD/OPTIONS). Without a keyring every POST is 405 as before. |

- **DNS-Rebinding:** Requests whose `Host` header is not `127.0.0.1`, `localhost` or `[::1]` (optionally with port) get 421. A reverse proxy must therefore set `Host` to the core's loopback address; see docs/COMMAND_DECK.md for the proxy configuration. Alternatively the operator starts the core with `--allow-host NAME[:PORT]`: exactly that one extra `Host` is accepted, for GET only (#24). Node POSTs still need a loopback `Host`, and the bind stays loopback. The name is a start-up argument and never appears in the repository.
- **Lock:** Registry responses are built under the registry lock and sent outside it. Gates, upstream, the radio, log, spectrum, academy and identity views and UI files do not touch the registry and are built without the lock.
- **Headers:** every response carries a strict Content-Security-Policy, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer` and `Cache-Control: no-store`.

- **No commands:** no endpoint keys, moves, configures or commands anything. The only writes are the two authenticated node endpoints, and they change only the inventory.
- **Loopback only:** `CoreServer` refuses every non-loopback address. `localhost` is accepted only if all of its resolved addresses are loopback. There is no TLS and the GET endpoints have no authentication.
- `src/borg/core/sim.py`: `SimulatedNodes` registers manifests and heartbeats them. Single modules can be silenced to simulate a dead node or guard.
- **Foreground run for development:** `PYTHONPATH=src python3 -m borg.core --manifests contracts/examples`. This is not a system service. Installing and starting it on a host belongs to #24 and needs a separate operator GO.

## Authenticated node registration

`src/borg/core/auth.py` (standard library only), enabled with `python3 -m borg.core --node-keys PATH [--node-counters PATH] [--max-skew 30]`. `--manifests` becomes optional when `--node-keys` is given. Without `--node-keys` nothing changes.

**Keyring** (`borg.core.node-keys` 0.1, JSON). The file must be a regular file (no symlink), owned by the current user, with no group/other permission bits (0600), and outside the repository. Otherwise it is refused at start-up.
```json
{"format": "borg.core.node-keys", "version": "0.1",
 "nodes": {"BORG-NODE-01": {"key_hex": "<at least 16 bytes, 32 recommended>",
                            "modules": ["BORG-GUARD-NODE-01"]}}}
```
The node ID is always one of its own modules. `modules` lists further module IDs that the node may register and heartbeat (for example its local guard). A module ID may belong to one node only. Keys are never logged, never returned and never shown by `repr()`.

**Envelope** (request body, `Content-Type: application/json`, `Content-Length` mandatory, at most 64 KiB, no chunked transfer):
```json
{"node_id": "BORG-NODE-01", "counter": 17, "timestamp": 1767225600, "body": {...}, "mac": "<64 hex>"}
```
`mac = HMAC-SHA256(key, "borg.core.node-envelope/0\n" + canonical({node_id, counter, timestamp, body}))`, where canonical is `json.dumps(sort_keys=True, separators=(",", ":"), ensure_ascii=True)`. The prefix separates these MACs from other MACs, such as the N15 configuration MAC. The core compares with `hmac.compare_digest`. `body` is the `Node.outbox` message unchanged: `{"type": "register", "manifest": ...}` or `{"type": "heartbeat", "module_ids": [...], "health": ...}`. The type must match the endpoint.

**Checks, in order:** strict JSON (no duplicate keys, no NaN), exact envelope fields, known node (an unknown node costs the same HMAC computation), MAC, timestamp within ±`max_skew_s` (default 30 s) of the core's wall clock, and a counter strictly greater than the last accepted counter of that node. Once a message is authenticated its counter is consumed, even if the body is then rejected (same rule as N15). After that come the ownership check (manifest `module.id` or every heartbeat ID must be in the node's modules), `borg.manifest.validate`, and the registry write under the lock. The body is read and verified before the lock is taken.

**Answers:** transport or format errors → 400 `{"error": "bad request"}`. Unknown node, wrong MAC, replay and timestamp → 401 `{"error": "unauthorized"}`. Foreign module → 403. Invalid manifest → 400 with the validation errors, because the caller is authenticated. Module not registered or role change → 409. The internal reason (`mac`, `replay`, `timestamp`, `unknown-node`, `foreign-module`, `size`, `content-type`, …) is kept in `CoreServer.auth_rejections` and logged at WARNING level on the `borg.core.auth` logger. The log carries only the reason, never client data. Host-header check (421), CSP and nosniff apply to the POST answers too.

**Replay counters.** With `--node-counters PATH` every accepted counter is written atomically (mode 0600) before the message takes effect, so a core restart does not reopen the window. If the store cannot be written, the message is refused (fail closed). Without it the counters are in memory only: after a core restart any counter > 0 is accepted again, and replay is then bounded only by the timestamp window. The CLI warns about this. Deleting the counter file has the same effect.

**Client helper:** `borg.core.auth.sign(node_id, key, counter, body, now)` builds an envelope. `NodeClient(node_id, key, "http://127.0.0.1:PORT")` signs `register`/`heartbeat` messages from `Node.outbox` and POSTs them to a loopback core, with no proxy. Other messages (telemetry) stay in the outbox, and so do unsent ones if the core is unreachable. Its counter starts at the wall clock in milliseconds, so a restarted client stays above the persisted counter.

**Limits:**
- No TLS, loopback only. The HMAC protects integrity and authenticity, not confidentiality. Remote nodes need a separate transport decision (ADR) before the bind restriction is lifted.
- Key distribution is local provisioning over USB (N6, #22). There is no key exchange over the network. Key rotation and revocation: edit the keyring file and send `SIGHUP` to the core. Messages verified after the reload use the new keyring (a removed node gets `unknown-node`, an old key `mac`); replay counters are kept per node id. If the new file cannot be loaded (mode, owner, JSON, format), the core accepts **no** node until a valid file is loaded (fail closed); the old keys are not kept. One verification always uses one keyring, also for the module ids a node may register. Registered modules of a revoked node stay in the registry until their heartbeat TTL expires.
- The canonical form is Python's JSON serialization. Firmware must produce byte-identical JSON for the MAC input. Floats in `body` (for example `uptime_s`) are the main risk, and an integer-only body or a MAC over raw bytes may be preferable for the ESP32 (open, see #22).
- Timestamps need a roughly synchronized wall clock on node and core.
- The authentication says nothing about TX or motion. `available` stays information only. TX inhibit and motor stop are enforced locally (#5).
- Simulation and loopback tests only. No real node, no real key, no bench evidence.

Next increments: the transport and firmware side of authenticated registration for real nodes (#22), key rotation, and the service/bootstrap plan per #24, without host changes.
