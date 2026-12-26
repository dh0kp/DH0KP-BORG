# BORG IDENTITY (#51), first increment

Status: **simulation only.** The package is `src/borg/identity/`, with tests in `tests/test_identity.py`. It uses only the standard library and has no I/O, no network access and no hardware. Decision record: ADR-0007.

**Safety boundary.** Nothing in this package permits transmission or rotor movement. A login, a role, a training session or a lease is no TX permission. Keying stays with the local guard (#5, docs/GUARD.md), the release gates (#17, all closed) and the operator GO for each transmission.

## Model (`model.py`)
| Record | Content | Counts when |
|--------|---------|-------------|
| `User` | pseudonymous id `u-…` and roles | always (roles only grant data access) |
| `Role` | `admin`, `licensed-operator`, `instructor`, `trainee`, `observer`; roles combine | - |
| `LicenceRecord` | class `N`/`E`/`A`, valid from/until, `verified_by_operator` | verified and within its dates |
| `CallsignAssignment` | callsign, kind `personal`/`club`/`training`, holder, valid from/until, verified, club operators | verified, within its dates, used by its holder or a listed club operator |
| `TrainingAuthorization` | the instructor's authorization, valid from/until, verified | verified and within its dates |
| `Credential` | salt and `hashlib.scrypt` hash only | - |

`IdentityStore` holds these records in memory. `epoch(user_id)` increases on every change, which is how a session detects a role change.

## Rules
- **I1 Pseudonymous ids, data minimisation.** Ids look like `u-…`. The model has no fields for names, contact data, dates of birth or licence documents. `export_profile()` and every `repr` contain no credentials.
- **I2 Separate records, nothing assumed.** A role never implies a licence, a licence never implies a callsign, and only verified records count.

  DN0AAA–DN8ZZZ training callsigns count only if they are entered. Their validity is capped at 2028-12-31: valid on that day, invalid from 2029-01-01.
- **I3 Deny by default.** These are all denied:
  - unknown actions or resource kinds
  - unknown lease modes
  - a missing user, or a user without roles

  Actions: `log.read`, `log.export`, `workspace.read`, `workspace.write`, `session.start`, `session.join`, `lease.acquire`, `user.manage`.
- **I4 Per-object checks (IDOR).** A user's own logs and workspaces are visible only to that user, and the admin role does not change that.

  Shared station events (owner `station`) can be read by every role. Only `admin` and `licensed-operator` can export them.
  The owner is stored in the logbook entry itself (`Entry.owner_id`, #31). `readable_entries()` filters a logbook per user. `export_log()` reads the owner from each entry; an owner map passed by the caller must agree with it, or the export is denied.

  `export_log()` checks every requested entry before it calls `borg.logbook.adif.export`. A single foreign or unknown id aborts the whole export.
- **I5 Training session (`session.py`).** A start needs all of these:
  - the instructor role
  - a verified, valid class A or E licence
  - a valid training authorization
  - the trainee role
  - instructor ≠ trainee
  - a valid callsign assigned to the instructor
  - presence confirmed locally (`Presence.LOCAL_CONFIRMED`; remote is refused)
  - a scope (band, emission) that the operator's `ClassPlan` allows for the instructor's class. The default plan is empty, so every scope is refused.

  STOP (instructor or trainee) locks the session, and so does each of these:
  - revoke or takeover (instructor only)
  - logout
  - an instructor heartbeat timeout (a late heartbeat cannot hide it)
  - expiry
  - a clock that runs backwards
  - a change of roles or records of either user
  - loss of a precondition, e.g. the callsign expiring

  `LOCKED` is final. A new session needs a new explicit start.
- **I6 Precondition only.** `precondition()` returns at most "supervision precondition met (not a TX permission)". The session has no reference to a guard or gate.

  The identifier (`Q0TEST/Trainee` for voice, `/T` for CW/digital) is computed for display and logging.

  `record()` returns the kind and scope of the training for disclosure on request.
- **I7 Leases (`lease.py`).**
  - **Resources:** `radio:…`, `rfpath:…`, `rotor:…`, `callsign:…`.
  - **`control`** is exclusive. It needs the `licensed-operator` or `instructor` role (`acquire_as`).
  - **`rx`** is shared, but only for resources the operator enables (default: none).
  - **Tokens:** one monotonic counter. `validate()` accepts only the current control token of an unexpired lease, so stale commands are refused.
  - **Takeover:** atomic, and only when `stop_confirmed()` returns True.
  - **Callsigns:** need a site. A second lease on the same callsign is refused, with an explicit reason when it comes from a different site.
  - **Clock:** a clock that runs backwards drops all leases.
- **I8 Credentials.** Only a salted scrypt hash is stored (test parameters n=2^14, r=8, p=1). It is compared with `hmac.compare_digest` and is never in `repr` or exports. Test passwords are obviously fake.

## Sources (references only, no legal interpretation)
- AfuV §11 (identifiers, `/Trainee`, `/T`, simultaneous use of a callsign): https://www.gesetze-im-internet.de/afuv_2005/__11.html
- AfuV §12 (training operation): https://www.gesetze-im-internet.de/afuv_2005/__12.html
- AfuV §13a (remote operation; §13a(6) still to be checked separately): https://www.gesetze-im-internet.de/afuv_2005/__13a.html
- AfuV §19 (transitional rules, DN callsigns): https://www.gesetze-im-internet.de/afuv_2005/__19.html

The rules above reflect the operator assignment in #51 as of 2026-12-26. **The operator checks them against the current legal texts before live use.** Changes to the legal basis are versioned and need a new ADR or an update of ADR-0007.

## Limits and open points
- In-memory only: no persistence, no core API endpoints, no UI binding (#49), no MCP.
- `ClassPlan` is operator configuration. The repo ships no band or class table.
- Fencing works only where the executing side checks the token. Adapters and nodes are not wired yet.
- The software does not replace the instructor's direct supervision. Presence is the instructor's confirmation, not a measurement.
- Test data is synthetic: `Q0TEST`, `DN0TST`, ids `u-…`, test bands `test-*`.
