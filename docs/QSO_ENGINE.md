# QSO engine (#19), first increment

Status: **simulation only**. `src/borg/qso/engine.py` is a deterministic, versioned state machine (`ENGINE_VERSION`) with tests in `tests/test_qso_engine.py`.
No RF transmission took place and none is enabled by this code. It is no regulatory release for unattended or automated operation; that belongs to #17 and the guard contract #5.

## Principle
- Inputs are structured events that have already been interpreted (`HeardCall`, `HeardReport`, `HeardConfirm`, `HeardRepeatRequest`, `Unintelligible`), each with a confidence 0..1. An interpreter such as ASR/LLM (#20) may produce them, but it is never the authority for callsigns, log values or PTT. This increment contains no LLM.
- The engine owns the dialog only. The local guard (`TxGuard`, docs/GUARD.md) alone decides about TX. The engine never calls `authorize`, never assumes it transmitted and reads only `guard.ptt`.
- Time comes from injected clocks (`clock()` monotonic seconds, `utc()` for log times). Same inputs, same outputs.

## States
```mermaid
stateDiagram-v2
  [*] --> IDLE: construct / restart
  IDLE --> SEND_CQ: OperatorStartCQ
  DONE --> SEND_CQ: OperatorStartCQ
  ABORTED --> SEND_CQ: OperatorStartCQ
  SEND_CQ --> WAIT_CALL: sent (TxComplete / advisory)
  WAIT_CALL --> SEND_REPORT: HeardCall, full call, trusted, not dupe
  WAIT_CALL --> WAIT_CALL: dupe / call for another station
  WAIT_CALL --> SEND_CQ: response time-out
  SEND_REPORT --> WAIT_REPORT: sent
  WAIT_REPORT --> SEND_CONFIRM: HeardReport from partner, fields valid
  SEND_CONFIRM --> WAIT_CONFIRM: sent
  WAIT_CONFIRM --> DONE: HeardConfirm from partner / qso_candidate written
  WAIT_CALL --> SEND_AGN: QRM / low confidence / partial call
  WAIT_REPORT --> SEND_AGN: QRM / low confidence / malformed field / time-out
  WAIT_CONFIRM --> SEND_AGN: QRM / low confidence / time-out
  SEND_AGN --> WAIT_CALL: sent (back to the waiting state)
  SEND_AGN --> WAIT_REPORT: sent
  SEND_AGN --> WAIT_CONFIRM: sent
  WAIT_REPORT --> SEND_REPORT: partner asks AGN
  WAIT_CONFIRM --> SEND_CONFIRM: partner asks AGN
  SEND_CQ --> ABORTED: operator abort / PTT denied or dropped / approval or TX time-out / unknown input
  WAIT_CONFIRM --> ABORTED: operator abort / too many repeats / unknown input
```
Every open state goes to `ABORTED` on operator abort, unknown or malformed input, a clock running backwards or too many repeats (`max_repeats`). The diagram shows this for two states only. Each `SEND_*` state holds one pending `Transmission` with its own `tx_id` and a stage: `advisory` (SHADOW), `awaiting_approval` or `keyed`.

## Modes
| Mode | TX | Guard |
|------|----|-------|
| `shadow` | never. Proposals are advice for the operator, who transmits by hand or not at all. The dialog moves on as if the proposal had been followed. | The engine drops any guard it is given (`engine.guard is None`), so it cannot call it. |
| `assisted` | only after `OperatorApprove(tx_id)` for exactly the pending transmission. Stale or foreign ids are ignored. | `request_ptt("qso-engine", now)` on the local guard, which must be armed locally beforehand. `release_ptt` after `TxComplete`, abort or time-out. |
| `autonomous` | auto-approves, simulation only. | Refused by the constructor unless `simulation=True` **and** the guard is marked simulated (`SimTxGuard`). |

## Rules
1. Fields are adopted only from events with `confidence >= min_confidence` (default 0.8) and only if well-formed (RST `[1-5][1-9][1-9]?`, Maidenhead locator with 4 or 6 characters). Otherwise nothing from that event is adopted and the engine asks for a repeat (`AGN?`).
2. A partial callsign (`partial=True`, or marks such as `?`, `*`, `.`, `_`, e.g. `Q1T?`) is never completed, never matched against known calls and never echoed. The engine asks again.
3. Reports and confirmations count only if `from_call` is exactly the partner's full callsign. Other stations (QRM) are ignored. A missing or partial sender triggers a repeat request.
4. Nothing is invented: a field that was not received stays `None` (e.g. `rst_rcvd`, `GRIDSQUARE`). `rst_sent` comes only from the operator (`OperatorStartCQ(rst_sent=...)`). Mode and frequencies come only from station configuration (`EngineConfig`).
5. Dupes: a full callsign is a dupe if it is in the session list `worked` (filled by completed QSOs) or in the logbook as `qso`/`qso_candidate` on the same band (or when a band is unknown). A dupe is not answered, the engine keeps listening.
6. A finished QSO writes one `qso_candidate` (`source` `qso-engine-sim` or `qso-engine`, `confidence` = the lowest confidence used, `extra.APP_BORG_QSO_ENGINE` = version). Never a `qso`: confirmation stays with the operator (`Logbook.confirm_qso`, docs/LOGBOOK.md).
7. If `guard.ptt` drops while keyed (local revoke, HW inhibit, guard time-out, link loss), the QSO is aborted. The engine does not request PTT again for it; a new QSO needs a new operator start and approval.
8. Fail-closed: an unknown event type (also subclasses of known events), a wrong field type, a confidence outside 0..1 or NaN, or a clock running backwards releases PTT and aborts.
9. Time-outs: response (`response_timeout_s`, leads to a repeat), operator approval (`approval_timeout_s`) and maximum keyed time (`max_tx_s`) both abort. The guard keeps its own TX time-out independently.
10. Restart: `QsoEngine.restore(snapshot, ...)` always starts in `IDLE` with nothing pending and no guard call. An open QSO from the snapshot is listed in `aborted` with reason `restart`. An unreadable snapshot is logged and ignored.

## Training session (#51)
With `session=` and `emission=` the engine sends under the session's training identity (`/Trainee` for voice, `/T` for CW and digital). It checks that identity with `session.check_identity()` before every `request_ptt`; a refusal aborts the QSO with `identity-refused` and requests no PTT. The candidate records session, identity, instructor and trainee ids. Details: docs/IDENTITY.md I11. Tests: `tests/test_qso_training.py`.

## Release gate (#17)
In ASSISTED mode the engine checks the release gate `assisted-attended` / `hf-tx` (docs/RELEASE_GATES.md) **before every** `request_ptt`. If the gate is closed, the engine aborts the QSO with `release-gate-closed` and never calls the guard. A gate check that raises an error or returns anything other than an open `Decision` also counts as closed. The operator released this gate on 2027-01-02 (#17), so with the shipped register ASSISTED keys after the operator approves a proposal, and only then. No wiring from the core to a real guard exists yet: the engine runs against test doubles. Tests use an explicit test double for a closed gate. Even an open gate is only a precondition: the local guard and the per-transmission operator GO still decide.

## Limits
- Simulation and unit tests only; no audio, no channel model, no real interpreter. The engine only answers CQ calls it made itself; answering someone else's CQ, contest exchanges, nets and repeater etiquette are not covered.
- A fragment that the interpreter passes as a well-formed callsign without `partial=True` (e.g. `Q1T`) cannot be recognized as incomplete. The interpreter must flag it.
- One confidence per event, not per field.
- Default time-outs and the confidence threshold are placeholders, not measured values.
- Legal identification, station control and automated operation rules are not checked here (#17).
