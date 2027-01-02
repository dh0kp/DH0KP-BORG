# BORG IDENTITY (#51), first increment

Status: **simulation only.** The package is `src/borg/identity/`, with tests in `tests/test_identity.py`. It uses only the standard library and has no I/O, no network access and no hardware. Decision record: ADR-0007.

**Safety boundary.** Nothing in this package permits transmission or rotor movement. A login, a role, a training session or a lease is no TX permission. Keying stays with the local guard (#5, docs/GUARD.md), the release gates (#17; `remote/hf-tx` and `assisted-attended/hf-tx` released by the operator, the others closed) and the operator GO for each transmission.

## Model (`model.py`)
| Record | Content | Counts when |
|--------|---------|-------------|
| `User` | pseudonymous id `u-…` and roles | always (roles only grant data access) |
| `Role` | `admin`, `licensed-operator`, `instructor`, `trainee`, `observer`; roles combine | - |
| `LicenceRecord` | class `N`/`E`/`A`, valid from/until, `verified_by_operator` | verified and within its dates |
| `CallsignAssignment` | callsign, kind `personal`/`club`/`training`, holder, valid from/until, verified, club operators | verified and within its dates; a `callsign:` lease only for its holder (club operators are recorded but get no lease) |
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

  `transmission_identity(emission, now, day)` returns the exact identifier to use: callsign plus `/Trainee` for `voice`, plus `/T` for `cw` and `digital`. It raises `SessionRefused` if the session is locked, a precondition is lost (e.g. the callsign expired; the session then locks), or the emission is not the session's scope.

  `check_identity(identifier, emission, now, day)` refuses every identifier that is not exactly that string: a bare callsign, the other suffix, a different case, another callsign or extra parts. A refusal does not lock the session. A match is no TX permission.

  `record()` returns the kind and scope of the training for disclosure on request.
- **I7 Leases (`lease.py`).**
  - **Resources:** `radio:…`, `rfpath:…`, `rotor:…`, `callsign:…`.
  - **`control`** is exclusive. It needs the `licensed-operator` or `instructor` role (`acquire_as`).
  - **`rx`** is shared, but only for resources the operator enables (default: none).
  - **Tokens:** one monotonic counter. `validate()` accepts only the current control token of an unexpired lease, so stale commands are refused.
  - **Takeover:** atomic, and only when `stop_confirmed()` returns True.
  - **Callsigns:** need a site and are `control` only. While a lease is live, any second lease on the same callsign is refused (deny by default). From a different site the reason names the simultaneous use. After `release()` or expiry another site can acquire it, with a new token; the old token is stale.
  - **Canonical callsign:** the part after `callsign:` is reduced to the upper-case base callsign (`base_callsign()`). `callsign:q0test`, `callsign:Q0TEST/T` and `callsign:Q0TEST/Trainee` name the same resource as `callsign:Q0TEST`, so a suffix or a different case cannot open a second lease. Text without exactly one callsign-shaped part (e.g. `callsign:Q0TEST/Q1TEST`) is refused.
  - **Assignment (deny by default):** a `callsign:` lease is granted only if the assignment lookup passed to `LeaseManager(assignments=…)` approves it. The lookup gets holder, base callsign, `now` and the UTC date `day` (`acquire(…, day=…)`, also `acquire_as`, `takeover`, `renew`, `validate`). Without a lookup, without a real `date`, on a refusal, on an error in the lookup or on any answer other than `(True, reason)` the lease is refused with `LeaseDenied`. `radio:`, `rfpath:` and `rotor:` leases never call the lookup and are unchanged.
  - **`AssignmentCheck(store, sessions)`** (`assignment.py`) is the lookup. It combines existing checks with the operator decision of 2026-12-31: the assignment must exist in the store and be `valid_on(day)` (verified, from `valid_from` to the entered end, DN0–DN8 at most until 2028-12-31). The lease holder must be the assignment holder (`holder_id`), or be the trainee of a registered `TrainingSession` for exactly this callsign whose instructor is the assignment holder and whose `precondition(now, day)` holds. That precondition already checks the instructor's licence and training authorization. Listed club operators (`operators`) get no `callsign:` lease, neither themselves nor for a trainee in a session they supervise. The holder's own licence record is not asked for. See the operator decision below. Sessions are registered with `add_session()`; an unregistered session counts for nothing.
  - **Expiry while the lease is held:** `validate()` and `renew()` ask the lookup again. If it refuses once (assignment expired, DN cutoff passed, session locked), that token is void for good: `validate()` stays False and `renew()` raises `LeaseDenied`, even if a later call passes an earlier date. The lease is not removed. This follows the existing semantics: only `acquire`, `renew`, `release`, `takeover`, TTL expiry and the clock fail-safe change the lease table, and `validate()` is a check. The void lease keeps the callsign blocked for other sites until `release()` or its TTL (at most `max_ttl_s`) ends. A `validate()` without `day` returns False but does not void the token.
  - **Clock:** a clock that runs backwards drops all leases.
  - **Command envelopes (`envelope.check(…, day=…)`):** for a `callsign:` resource the caller passes the receiver's current UTC date as `day`. `envelope.utc_day()` accepts a `datetime.date`, a timezone-aware `datetime` (converted to its UTC date) or a finite UNIX timestamp in seconds (converted to its UTC date); `check()` never reads a clock itself. Without a usable `day` (omitted, `None`, a naive `datetime`, text, NaN …) the envelope is refused with a reason that names the missing UTC date; this happens before the lease check, does not void the token and does not use up the `seq`. With a `day`, `check()` calls `validate(…, day)`; an expired assignment voids the token as described above and the envelope is refused ("stale fencing token or no valid callsign assignment on <day>"). `radio:`, `rfpath:` and `rotor:` envelopes ignore `day` and behave as before. Safe-direction ops (`stop` …) need no `day`. The only caller in `src/`, `adapters/rig_service.py`, passes `day=utc_day(now)` from its injected clock; it serves only its own `radio:` or `rotor:` resource, so the date has no effect there. The rig command service also uses `utc_day(now)` for the identity check (I9).
- **I8 Credentials.** Only a salted scrypt hash is stored (test parameters n=2^14, r=8, p=1). It is compared with `hmac.compare_digest` and is never in `repr` or exports. Test passwords are obviously fake.
- **I9 Training identity on the rig command path (`adapters/rig_service.py`).** `RigCommandService(client, leases, resource, sessions=…)` takes a zero-argument lookup of registered training sessions, e.g. `AssignmentCheck.sessions` (a snapshot of the sessions added with `add_session()`). The sessions must run on the service clock, as the lease manager does. After `envelope.check()` has passed and before the rig is contacted, the service decides:
  - **No identity needed:** the envelope names no `session_id`, has no `args["identity"]`, and its principal is the trainee of no registered session. It is handled exactly as before.
  - **Otherwise all of these are needed**, or the envelope is refused with a reason that starts with `identity refused` and no command goes to rigctld:
    - a `session_id`; a trainee of a registered session, or an envelope with an identity, without one is refused;
    - exactly one registered session with that id, whose trainee is the principal (the instructor's own commands go without `session_id`);
    - `args["identity"]` as text, and `args["emission"]` as text if given (default: the session's scope emission);
    - `TrainingSession.check_identity(identity, emission, now, utc_day(now))` passes: exactly the callsign plus `/Trainee` (voice) or `/T` (CW, digital). `/TR`, the other suffix, another case, leading or trailing whitespace, another callsign, a locked or expired session (heartbeat timeout, maximum duration, stop …) and an emission outside the scope are refused.
  - `sessions=None` means no session is known: an envelope with a `session_id` is refused, other envelopes behave as before. A lookup that raises refuses every non-safe envelope. Any error inside the check refuses.
  - Safe-direction ops (`stop` …) are never blocked by this check.
  - Refusals are journalled as `refused` and do not lock the session. They do use up the envelope's `seq`, since `check()` ran first.

  **This is no TX path and no TX permission.** The rig command service offers only `get_freq`, `get_mode`, `get_ptt` and, with `allow_tune`, `set_freq`/`set_mode`; it never keys (ADR-0008). The check makes sure that a trainee's commands on this path carry the exact training identifier. `RotCommandService` does not run it.

- **I10 Read-only core view (`core/identity_view.py`, `GET /v0/identity`).** `CoreServer(identity=IdentitySource(store, leases, sessions, clock))` shows the in-memory identity state as contract `borg.core.identity-view` 0.1. `clock` must be the monotonic clock of the lease manager and the sessions.
  - **Shown:** for every role the number of users that have it (no user list, no licence, assignment or credential records); the live leases from `LeaseManager.snapshot(now)` with resource, kind, mode, pseudonymous `holder_id`, `expires_in_s` and, for `callsign:` leases, `assignment_void`; the sessions from the optional `sessions` lookup (e.g. `AssignmentCheck.sessions`) with session id, recorded `state` and `lock_reason`, instructor and trainee ids, callsign, display identifier, band and emission. At most 200 leases and 200 sessions; `counts` has the totals and `truncated` says whether the lists were cut.
  - **Never shown:** fencing tokens (a token is what a command needs), sites, credentials, licence and assignment records.
  - **Nothing changes:** `LeaseManager.snapshot()` skips expired leases without removing them, does not advance the clock and does not ask the assignment lookup. The view never calls `precondition()` or `tick()`, so it locks no session. `supervised_now` is False once the heartbeat or the maximum duration has run out, even while `state` still says `active`; the next real check records the lock.
  - **Fail safe:** no source, a clock behind the lease table (`snapshot()` returns None) or any error gives `available: false`, `UNAVAILABLE/RX`, `source: "none"` and empty lists, never old or partial data.
  - **No authority:** the endpoint has no write path; every action (`acquire-lease`, `release-lease`, `start-session`) is disabled. A lease or a session in this view is no TX, PTT or motion permission and opens no gate. `python3 -m borg.core` passes no identity source, so the endpoint shows `available: false` until the identity layer has a persistent store (open).
- **I11 Training identity on the QSO engine (`qso/engine.py`, simulation only).** `QsoEngine(own_call, …, session=…, emission=…)` takes a training session and its emission. Without a session nothing changes.
  - **At construction:** `own_call` must be the session's callsign, `emission` must be given, and the UTC clock must be timezone-aware. The engine then sends under `session.transmission_identity(emission)`, e.g. `Q0TEST/Trainee` or `Q0TEST/T`, in every text (CQ, report, confirmation, AGN). A call to either that identity or the bare callsign counts as a call for us.
  - **Before every `request_ptt`:** after the release gate, the engine calls `session.check_identity(identity, emission, now, utc_day(utc()))`. Only an answer that is exactly `True` goes on. A refusal (stopped, locked or expired session, emission outside the scope, lost precondition), an exception or a naive clock aborts the QSO with `identity-refused`, and no PTT is requested.
  - **Provenance:** the `qso_candidate` carries `APP_BORG_SESSION`, `APP_BORG_IDENT`, `APP_BORG_INSTRUCTOR` and `APP_BORG_TRAINEE` (pseudonymous ids) in `extra`.
  - **No authority:** the check never permits TX. The release gate and the local guard still decide, and the engine runs only in simulation (#19). The session must run on the engine clock.

## Callsign rules and their basis
Each rule is named as ADR-0016 asks. All three are a **legal requirement** (AfuV, German amateur radio ordinance). The code implements the operator assignment in #51 in stage A (simulation). It is not a legal interpretation.

| Rule | Basis | Where | Tests |
|------|-------|-------|-------|
| Training identifier: `/Trainee` for voice, `/T` for CW and digital; other identifiers refused | legal requirement, AfuV §11(5) | `session.suffix_for`, `TrainingSession.transmission_identity`, `TrainingSession.check_identity`; on the rig command path `RigCommandService(sessions=…)` (I9); on the QSO engine `QsoEngine(session=…, emission=…)` (I11) | `SessionTests.test_transmission_identity_*`, `test_rig_service.TrainingIdentityTests`, `test_qso_training` |
| The same callsign is not used at the same time from different sites | legal requirement, AfuV §11(6) | `LeaseManager` (`callsign:` resources, `base_callsign`) | `LeaseTests.test_callsign_*`, `test_race_callsign_two_sites` |
| DN0AAA–DN8ZZZ count only if actually assigned and entered; valid until 2028-12-31 at the latest; other assignments within their entered dates | legal requirement, AfuV §19(3) | `CallsignAssignment.effective_until`, `valid_on` | `ModelTests.test_dn_*`, `test_assignment_validity_window`, `SessionTests.test_dn_session_expiry` |
| A callsign is used only under a valid assignment, by its holder or by a trainee supervised by the instructor who holds it; listed club operators are refused | legal requirement (AfuV §11, §12, §19(3)); refusing club operators, not checking the holder's licence and the session registration are operator contract (decision 2026-12-31) | `LeaseManager(assignments=…)`, `assignment.AssignmentCheck` | `CallsignAssignmentLeaseTests`, incl. `test_club_operator_refused_holder_allowed`, `test_trainee_under_club_operator_instructor_refused` |

**The operator reviews these rules against the current legal texts before any live use.** The software does not replace the instructor's direct supervision, and none of these checks permits a transmission.

## Operator decision 2026-12-31 (#51)
Recorded in #51 by the operator. Both points are operator contract (ADR-0016) and apply in stage A:
- **Licence:** a `callsign:` lease does not check the holder's licence record in addition. The assignment check stays as it is.
- **Club operators:** operators listed in a club assignment are not allowed. A `callsign:` lease goes only to the assignment holder, or to a trainee in a registered training session under the instructor who holds the assignment. The `operators` field stays in the model as recorded data.

## Sources (references only, no legal interpretation)
- AfuV §11 (identifiers, `/Trainee`, `/T`, simultaneous use of a callsign): https://www.gesetze-im-internet.de/afuv_2005/__11.html
- AfuV §12 (training operation): https://www.gesetze-im-internet.de/afuv_2005/__12.html
- AfuV §13a (remote operation; §13a(6) still to be checked separately): https://www.gesetze-im-internet.de/afuv_2005/__13a.html
- AfuV §19 (transitional rules, DN callsigns): https://www.gesetze-im-internet.de/afuv_2005/__19.html

The rules above reflect the operator assignment in #51 as of 2026-12-26. **The operator checks them against the current legal texts before live use.** Changes to the legal basis are versioned and need a new ADR or an update of ADR-0007.

## Limits and open points
- In-memory only: no persistence, no login or write UI (#49), no MCP. The core shows the state read-only at `GET /v0/identity` (I10) and in the read-only IDENTITY tab of the COMMAND DECK (#275, docs/COMMAND_DECK.md) only when a caller passes an `IdentitySource`; the command line has none.
- `ClassPlan` is operator configuration. The repo ships no band or class table.
- Fencing works only where the executing side checks the token. Adapters and nodes are not wired yet.
- `check_identity()` is called by the rig command service (I9), which never keys, and by the QSO engine before each `request_ptt` when it has a session (I11). The QSO engine runs only in simulation (#19). Other paths:
  - The operator-keyed monitor TX path (`tools/rx_monitor.py`, `src/borg/radio_tx.py`, ADR-0014) is out of scope by design: each press there is the operator's own GO under the operator's own callsign, not a trainee's transmission, and it takes no command envelope or session.
  - A future keying path that takes a trainee's request must call `check_identity()` itself.
- A `callsign:` lease now checks the assignment, but only with a lookup and a date passed by the caller; the lease manager does not read a clock itself. `envelope.check()` passes the `day` its caller gives; no service in `src/` accepts `callsign:` envelopes yet, and a caller without a date stays refused (fail closed). The lease table is per station core: simultaneous use across separate cores is not detected.
- A training session can still be started by an instructor who is only a listed club operator of the callsign (`session.start` uses `usable_by()`); such a session gives its trainee no `callsign:` lease.
- The software does not replace the instructor's direct supervision. Presence is the instructor's confirmation, not a measurement.
- Test data is synthetic: `Q0TEST`, `DN0TST`, ids `u-…`, test bands `test-*`.
