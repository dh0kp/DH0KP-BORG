# Logbook (#31), first increment

Station logbook for SWL reports and QSOs, part of #30. Python standard library only (`sqlite3`), works offline.

## Entry kinds
| Kind | Meaning | Counts as QSO |
|------|---------|---------------|
| `rx_event` | Something was received (carrier, repeater ID, speech), no station identified | never |
| `swl` | A station was heard and identified | never |
| `qso_candidate` | A two-way contact may have happened (manual, ADIF import, later ASR #20) | no |
| `qso` | Two-way contact **confirmed by the operator** (operator name and UTC time required) | yes |

- Only `Logbook.confirm_qso()` creates a `qso`, and only from a `qso_candidate`. `add()`, `add_many()` and `correct()` reject `kind=qso`, kind changes and the confirmation fields. Reception, repeater IDs or recognized speech never create a QSO.
- `confirm_qso()` must only be called from an operator action (UI/CLI). Automated components such as ASR (#20) create candidates only; the API cannot tell a human from a program, so this is a rule for callers.
- `qsl_rcvd` is separate and only allowed on a `qso`. A QSL flag in an imported file does not confirm anything in this log.
- All times are UTC. Naive timestamps are rejected.
- Corrections (`Logbook.correct`) need `by` and `reason`. The previous state is kept in `revisions`.
- Schema version in `PRAGMA user_version` with forward migrations, one transaction per step. A newer database is refused, never downgraded. `Logbook.backup()` uses the SQLite online backup.
- `band` follows ADIF: the transmit band, else the receive band (SWL), else an imported `BAND` field.
- Callsigns are stored as typed (`call_raw`) and normalized (`call`). The shape check says nothing about licence, country or location.

## ADIF (ADI)
- Export: only `qso` and `swl` (with `SWL:Y`). Candidates and RX events are never exported, so no unconfirmed contact leaves the log. `FREQ` is TX, `FREQ_RX` is RX (MHz).
- The path is always exported (`APP_BORG_PATH`, plus `PROP_MODE` `RPT`/`INTERNET`), so a network-linked contact is never passed off as direct RF. `APP_BORG_REPEATER_ID` carries the repeater.
- Only this log's own `QSL_RCVD` is exported. Foreign QSL claims (`LOTW_QSL_RCVD`, `EQSL_QSL_RCVD`, ...) stay in the database but are not re-exported.
- Import: every record becomes a `qso_candidate` (or `swl`). Fields that are not mapped are kept verbatim and written back. Duplicates (same call, band, mode and start minute, also within one file) are skipped. The import is atomic: one invalid record aborts it before anything is written.
- ADI is ASCII-only (lengths are byte counts). Non-ASCII input and output and invalid field names are rejected.

## Not yet included
DXCC, prefix and country catalogue with sources and licences; UI, search and statistics; ASR integration (#20); ADX/`_INTL` fields; Core API (#2). Test data is synthetic only (`N0CALL`, `Q0TEST`, …).
