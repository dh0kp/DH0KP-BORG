# Logbook (#31), first increment

Station logbook for SWL reports and QSOs, part of #30. Python standard library only (`sqlite3`), works offline.

## Entry kinds
| Kind | Meaning | Counts as QSO |
|------|---------|---------------|
| `rx_event` | Something was received (carrier, repeater ID, speech), no station identified | never |
| `swl` | A station was heard and identified | never |
| `qso_candidate` | A two-way contact may have happened (manual, ADIF import, later ASR #20) | no |
| `qso` | Two-way contact **confirmed by the operator** (operator name and UTC time required) | yes |

- Only `Logbook.confirm_qso()` turns a `qso_candidate` into a `qso`. Reception, repeater IDs or recognized speech never create a QSO.
- `qsl_rcvd` is separate and only allowed on a `qso`. A QSL flag in an imported file does not confirm anything in this log.
- All times are UTC. Naive timestamps are rejected.
- Corrections (`Logbook.correct`) need `by` and `reason`. The previous state is kept in `revisions`.
- Schema version in `PRAGMA user_version` with forward migrations. A newer database is refused, never downgraded. `Logbook.backup()` uses the SQLite online backup.
- Callsigns are stored as typed (`call_raw`) and normalized (`call`). The shape check says nothing about licence, country or location.

## ADIF (ADI)
- Export: only `qso` and `swl` (with `SWL:Y`). Candidates and RX events are never exported, so no unconfirmed contact leaves the log. `FREQ` is TX, `FREQ_RX` is RX (MHz). Non-ASCII values are rejected, because ADI is ASCII-only.
- Import: every record becomes a `qso_candidate` (or `swl`). Fields that are not mapped are kept verbatim and written back. Duplicates (same call, band, mode and start minute) are skipped.

## Not yet included
DXCC, prefix and country catalogue with sources and licences; UI, search and statistics; ASR integration (#20); ADX/`_INTL` fields; Core API (#2). Test data is synthetic only (`N0CALL`, `Q0TEST`, …).
