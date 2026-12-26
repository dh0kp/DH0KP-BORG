# ADR-0007: Identity, roles, training sessions and resource leases in the core
Status: proposed (#51). First increment in simulation only. Before live use, the operator checks the model against the current legal texts.

## Context
#51 asks for a multi-user station:
- one station operator and two training profiles at first, generic for N users
- local authentication and role-based access with checks per object
- supervised training sessions
- leases for radios, RF paths, rotors and callsigns

Several modules already hold authority:
- the local guard (#5) holds the only TX/motion authority
- the release gates (#17) record operator decisions
- #31 is the only logbook source of record
- #49 is a client of the core (ADR-0006)

A second policy engine would contradict these.

## Decision
1. **Identity and RBAC live in the core** (`borg.identity`), next to the registry. The UI (#49) and a later MCP interface are clients. They hold no role, session or lease state of their own.
2. **No second TX policy.** `authorize()` decides access to data (logs, workspaces) and whether a session or lease may *start*. It never decides about keying. A login, a role, a training session, a lease or a simulation never arms the guard and never opens a gate. TX still needs, independently:
   - an open gate (#17)
   - the local guard authorization (#5)
   - an operator GO for each transmission (#30)

   At most, a session or lease is a precondition that a later TX path must check *in addition*.
3. **Separate records.** Each of these is a separate record:
   - identity (pseudonymous user id)
   - roles
   - licence class
   - operator verification
   - callsign assignment
   - training authorization

   No record is derived from another. In particular, no licence is derived from a role.
4. **Deny by default, per object.** Unknown actions, resource kinds and lease modes are denied, and so are users without roles. Private logs and workspaces are visible only to their owner, and the admin role does not change that.
5. **Locks are final.** A session locks on any of these, and only a new explicit start ends the lock:
   - STOP, revoke or takeover
   - instructor heartbeat timeout
   - expiry or logout
   - a change of roles or records
   - loss of a precondition
6. **Fencing.** The core issues leases with one monotonic token counter. The executing side (adapter or node) must check the token, so a stale command with an old token is rejected. A takeover happens only after the local side confirms a safe STOP.
7. **Data minimisation.** The model stores no names, addresses, birth dates or licence documents. Passwords are stored only as salted `hashlib.scrypt` hashes and never appear in `repr` or exports. Test data is synthetic.

## Boundaries
- **#31 (logbook):** identity keeps no log data. `export_log()` checks `log.export` for every requested entry before `borg.logbook.adif.export`. The owner mapping is passed in by the caller. A persistent owner field belongs to #31.
- **#49 (UI):** the UI shows session, callsign and guard states and offers profile switching. It decides nothing.
- **#5 / #17:** both stay unchanged. Tests show that an active session neither keys `TxGuard` nor opens a gate.
- **Legal references:** AfuV §§ 11, 12, 13a and 19 are references only (docs/IDENTITY.md). The code does not interpret them. Bands and emissions per class are operator configuration (`ClassPlan`, empty by default). Remote training is refused until §13a(6) has been checked separately.

## Consequences
- The data and session layer can be tested without hardware or network access.
- The in-memory store is not persistent yet. Persistence, the authenticated core API and the UI binding follow in later increments.
- The fencing token protects only resources whose executing side checks it. Hamlib adapters and nodes still have to be wired to it.
