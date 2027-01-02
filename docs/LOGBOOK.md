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
- Corrections (`Logbook.correct`) need `by` and `reason`. The previous state is kept in `revisions`. CLI: `correct`, see below.
- Schema version in `PRAGMA user_version` with forward migrations, one transaction per step (current: 2; step 2 adds the table `dxcc_hints`, see below). A newer database is refused, never downgraded. `Logbook.backup()` uses the SQLite online backup into a new file (an existing one is never overwritten) and verifies the copy. `verify(path)` checks a file read-only: `integrity_check`, a schema version from 1 to the current one (a schema-1 file has no hint table, so the hint checks are skipped), every entry loads and validates, stored id matches, every revision holds readable JSON and belongs to an entry, every entry has a history; a missing table or column is a `LogbookError` too. `Logbook.restore(backup, path)` verifies the backup first and restores only into a new file; a schema-1 backup is migrated during restore, so the restored file has schema 2 right away and the backup keeps its schema. A newer schema is refused. CLI: `backup --out NEWFILE` (reads the logbook through a read-only snapshot) and `--db NEWFILE restore --from BACKUP`.
- `band` follows ADIF: the transmit band, else the receive band (SWL), else an imported `BAND` field. The band table is the complete ADIF 3.1.4 Band enumeration (2190m … submm).
- Fields the exporter writes from the entry's attributes (`CALL`, times, `FREQ`, `BAND`, `MODE`, `SWL`, `PROP_MODE`, `QSL_RCVD`, …) are never exported from `extra`. `SUBMODE`, `OPERATOR` and `BAND_RX` have no attribute and are exported from `extra`. On a confirmed QSO all of these, including `SUBMODE`, `OPERATOR` and `BAND_RX`, are locked against `correct()`. Unknown correction fields raise `LogbookError`.
- The worked station's callsign is stored as typed (`call_raw`) and normalized (`call`); the own callsign only normalized. The shape check says nothing about licence, country or location.
- Core fields of a confirmed QSO (call, times, frequencies, mode, path, repeater, reports) cannot be corrected directly: `retract_qso()` returns it to a candidate, then correct and `confirm_qso()` again. Frequencies must be positive and finite; SWL/RX events have no TX frequency; a confirmation cannot precede the contact.

## Source and confidence per field (#31)
- **What it records:** `field_sources` maps an attribute to `{"source", "confidence"}`, for example `{"rx_mhz": {"source": "manual", "confidence": null}}`.
- **Inheritance:** a field without its own entry has the entry's `source` and `confidence`. `model.field_source(entry, name)` returns the effective value, with `per_field` saying whether it came from the field's own entry.
- **Fields that can carry one (`SOURCED_FIELDS`):** callsign, own callsign, times, frequencies, mode, reports, path, repeater id, locators, rig, antenna and transmit power.
- **Validation:** the source is ASCII of at most 32 characters without control characters, and the confidence lies within 0..1 or is empty. Anything else is refused.
- **Corrections:** `correct()` marks every field whose value changes as `manual` with no confidence. The entry's `source` stays unchanged, since the origin is a fact. `field_sources` cannot be set by a correction.
- **Transcripts:** `heard` keeps the callsign as the machine's reading (`asr` with its confidence). The frequency and mode that the caller gives become `manual`.
- **Storage:** kept in the database only. It is not exported to ADIF yet, and it needs no schema migration because entries are JSON. An older version of the code cannot read entries that carry `field_sources`; there is no downgrade path.

## Country catalog for the mission count (#31)
- **The catalog:** `contracts/logbook-countries.v1.json`, checked by `borg.logbook.countries.load()`. It lists the 193 UN member states and the 2 UN observer states (Holy See, Palestine), 195 in all. This is the denominator proposed in #31.
- **Codes and names:** codes are ISO 3166-1 alpha-2. Names come from Debian iso-codes 4.18.0 (LGPL-2.1-or-later). The membership was written by the lane and is not checked against an official UN list in this repository.
- **Edge cases:** Kosovo, Taiwan, Western Sahara, the Cook Islands and Niue are listed under `not_counted` with a reason, and they are not counted.
- **Separate from DXCC:** a DXCC entity is not a country of this catalog, and no mapping between the two is made. Which country a contact counts for is a fact the operator records; a callsign prefix is only a hint.
- **Coverage:** `countries.coverage(codes, catalog)` counts the distinct catalog countries among the given codes. Edge cases and unknown codes are reported apart and never counted.
- **Changes:** a different denominator or membership means a new version of the catalog.
- **Country of an entry:** `country` holds the ISO code of the other station's country, recorded by the operator (`add-swl --country`, `correct --set country=…`). It is never derived from a callsign prefix. Only codes of the catalog are accepted, the edge cases included. An `rx_event` has no identified station and so no country. The field has its own source per field and is not exported to ADIF, since ADIF has no ISO country code.
- **Search:** `--country CODE` (or `none` for entries without a country) is a search criterion like `--band`, for `list`, `list-dxcc`, `stats` and `export-adif`, and in the LOG view of the deck (`GET /v0/log?country=`). An unknown code is a usage error.
- **Statistics:** `stats --by-country` prints rows per kind and country (`none` where no country is recorded) and the coverage of the 195 countries. Confirmed QSOs, QSLs received among them and SWL receptions are counted separately, candidates count for none of them, and edge cases are named apart.

## ADIF (ADI)
- Export: only `qso` and `swl` (with `SWL:Y`). Candidates and RX events are never exported, so no unconfirmed contact leaves the log. An `swl` entry from a transcript (`source: asr`) is exported only after the operator checked its callsign with `confirm_swl()` (fields `call_checked_by`/`call_checked_at`, not a QSO confirmation); `export(..., include_unconfirmed_machine=True)` overrides that. The `source` of an entry cannot be changed by `correct()`, so a machine-derived entry cannot be relabelled to skip that check. Entries with `call_checked_*` cannot be read by an older version of the code; there is no downgrade path. `FREQ` is TX, `FREQ_RX` is RX (MHz).
- The path is always exported (`APP_BORG_PATH`, plus `PROP_MODE`), so a network-linked contact is never passed off as direct RF. `APP_BORG_REPEATER_ID` carries the repeater.
- On import, conflicting path signals resolve to the most conservative claim (network-linked > repeater > unknown > direct). `PROP_MODE` `INTERNET`, `ECH` (EchoLink) and `IRL` (IRLP) mean network-linked, `RPT` repeater. The original `PROP_MODE` value (e.g. `SAT`) is kept and re-exported if consistent with the stored path.
- Only this log's own `QSL_RCVD` is exported. Foreign confirmation claims (`LOTW_QSL_RCVD`, `EQSL_QSL_RCVD`, `QSLRDATE`, `CREDIT_GRANTED`, ...) stay in the database but are not re-exported. Routing fields such as `QSL_VIA` and `QSLMSG` are kept.
- Import: every record becomes a `qso_candidate` (or `swl`). Fields that are not mapped are kept verbatim and written back. Duplicates (same call, band, mode and start minute, also within one file) are skipped. By default the import is atomic: one invalid record aborts it before anything is written. `import_into(..., skip_rejected=True)` instead skips invalid records and writes every new record in one transaction; the result then also counts `rejected`. A file that does not parse as a whole always raises. The default stays all or nothing, so existing callers are unchanged; only the `import-adif` command passes `skip_rejected=True` (operator decision of 31.12.2026, #31). `adif.plan(logbook, text, owner_id=None)` gives the decision per record (`new`, `duplicate`, `rejected` with the reason) without writing; `import_into(..., owner_id=)` uses it and sets the owner on every imported entry. CLI: `import-adif`, see below.
- **Own station profile (#31):** `my_rig`, `my_antenna` and `tx_pwr_w` map to `MY_RIG`, `MY_ANTENNA` and `TX_PWR` (W).
  - **Rules:** rig and antenna are ASCII text of at most 64 characters without control characters. The power is a number from 0.000001 W (1 µW) to 10,000 W, written to ADIF with at most 6 decimals and never with an exponent; 10,000 W is a plausibility bound, not a licence limit. An `swl` or `rx_event` has no transmit power.
  - **Import:** a value the entry does not accept, such as `TX_PWR` on an SWL report or a 65-character rig name, stays verbatim in `extra` and is written back; the record is not rejected.
  - **Export:** the attribute wins over a copy in `extra`, so there is no duplicate field.
  - **Where to set them:** `add-rx` and `add-swl` take `--my-rig` and `--my-antenna`; `correct --set` takes all three.
  - **Not protected by a confirmation:** the fields are not part of what an operator confirms, so correcting them keeps the confirmation of a QSO.
  - **Older entries:** they have no value and load unchanged. There is no schema migration, because the entry is stored as JSON.
  - **Not in these fields:** the other station's rig or power (`RIG`, `RX_PWR`) stays in `extra`.
- ADI is ASCII-only (lengths are byte counts). Non-ASCII input and output, invalid field names and the reserved names `EOR`/`EOH` are rejected.

## Manual CLI
`PYTHONPATH=src python3 -m borg.logbook --db PATH add-rx|add-swl|add-heard|confirm-swl|correct|list|backup|restore|export-adif|import-adif|stats|aggregate|backfill-dxcc|list-dxcc` adds `rx_event` and `swl` entries by hand (fallback from the first RX, #30) and imports ADI files as `qso_candidate`/`swl` entries. It has no QSO command. Details and rules in docs/FIRST_CONTACT_RX.md.

Owner (`--owner`):
- `add-rx`, `add-swl`, `add-heard` and `import-adif` take `--owner u-…` or `--owner station`. Without the option the entry belongs to the station.
- `list` shows the owner in its last column.
- `list --owner` and `export-adif --owner` filter by owner. `station` also matches entries without an owner.
- The owner never appears in ADIF.

ADIF import (`import-adif FILE [--owner …] [--cty FILE] [--dry-run]`):
- **What it does:** reads a local ADI file and imports it with `adif.import_into`: every record becomes a `qso_candidate` (or `swl` with `SWL:Y`), with `source` `adif-import` and one revision (`by` `adif-import`, reason `ADIF import`). Dedup, the band check and the other import rules are those of the API above. It never creates or confirms a QSO.
- **Output (stdout):** TSV header `record`, `status`, `kind`, `call`, `reason`, then one line per record with status `new`, `duplicate` or `rejected` (with the reason), then `# new: N  duplicate: N  rejected: N`, then `# imported N entries` or `# dry run: nothing written`. Errors go to stderr.
- **Rejected records are skipped** (operator decision of 31.12.2026, #31): all new records are written in one transaction; rejected records are not imported, each is listed with its record number and reason, and the exit code is 4. A re-import of the same file gives duplicates for the imported records and the same rejects. A file with only duplicates imports nothing and exits 0.
- **`--dry-run`:** the same decisions and output on a read-only in-memory snapshot of the logbook; the file is never created, migrated or changed.
- **`--owner`:** sets the owner on every imported entry; it is checked before the logbook is opened (an invalid value is a usage error). Duplicates are found whatever the owner, as with `add-swl`.
- **`--cty FILE`:** stores the DXCC hint with every imported entry (as `add-swl --cty`). After the import the command prints the `list-dxcc` header and one row per new entry with a callsign, the same note as `list-dxcc` and `# DXCC hints stored: N; ADIF DXCC/COUNTRY vs hint mismatch: N; CTY.DAT …`. With `--dry-run` the hints are computed on the snapshot, the line says `computed` and the id column is empty. Rejected records have no entry and so no hint row.
- **Input file limits:** at most 5 000 000 bytes (`MAX_ADIF_BYTES`, about 20 000 records of a typical log), ASCII only (ADX is not supported), a regular file (no FIFO or device), and the file itself must not be a symlink (it is opened with `O_NOFOLLOW`). It must parse as ADI and hold at least one record. The CTY file and the ADI file are both checked before the logbook is opened, so a bad file changes nothing and creates no logbook file.
- **Exit codes:** 0 done (also a dry run without rejects); 1 the logbook cannot be opened or refuses an entry (as for the other commands); 2 usage error (argparse) or a bad `--cty` file (as for `add-swl`, `add-heard`, `backfill-dxcc`, `stats`); 3 the input is not a readable ADI file (missing, symlink, not a regular file, too large, not ASCII, parse error, no records); 4 done, but one or more records were rejected and skipped (a dry run reports the same).

Correction (`correct ENTRY_ID --set FIELD=VALUE [--set …] [--reason TEXT] [--by NAME] [--dry-run]`, `borg.logbook.correction`, #31):
- **Path:** the command calls `Logbook.correct()`. The previous state is never overwritten silently: each correction appends a revision (time, `--by`, `--reason`, full state before and after) to the existing `revisions` table, as every other change does. No schema change; `verify()` checks the history as before. `--reason` defaults to `manual correction (cli)`, `--by` to `operator`; neither may be empty.
- **Correctable fields (allow-list):** `call`, `start_utc`, `end_utc`, `rx_mhz`, `tx_mhz`, `mode`, `rst_sent`, `rst_rcvd`, `locator`, `own_locator`, `my_rig`, `my_antenna`, `tx_pwr_w`, `notes`. These are what an operator types or hears and can get wrong. An empty value clears a field, except `call` and `start_utc`. Values are checked with the rules of `add-rx`/`add-swl` and `import-adif`: times need an offset, frequencies are positive numbers, mode is upper-cased, locators are 4/6 characters, short fields have no control characters, an `rx_event` gets no callsign and no station locator, an `swl` no TX frequency, and an imported `BAND` kept without a frequency must agree with a corrected frequency.
- **Not correctable here:** `band` (it follows from the frequency; correct `rx_mhz`/`tx_mhz`), `path` and `repeater_id` (the conservative path claim, e.g. network-linked, is not weakened by one typed word), `own_call` (set by `confirm_qso`), `source` and `confidence` (where the entry came from), and `owner_id`, `id`, `kind`, the confirmation fields, `qsl_rcvd` and `extra`. Any other field name is a usage error.
- **Confirm flows stay as they are:** core fields of a confirmed QSO are refused (`retract_qso()`, correct, `confirm_qso()` again); notes and locators of a QSO can be corrected. A correction never confirms anything: an unconfirmed `asr` SWL entry stays unconfirmed and out of `export-adif` until `confirm-swl` (the output says so). A new callsign on a checked SWL entry removes the check; the output names it.
- **Output (stdout):** TSV header `field`, `old`, `new`, one line per changed attribute with JSON values, then `# corrected ID: revision N, previous state kept`. If no value differs, `# no change` and nothing is written.
- **`--dry-run`:** the same checks and diff on a read-only in-memory snapshot, then `# dry run: nothing written`; the file is not changed.
- **Exports** read the entries only, so they carry the corrected values. The revisions (with `by`, `reason` and the owner inside the stored states) are never exported.
- **Exit codes:** 0 done or no change; 1 the logbook file does not exist (it is not created), no such entry, or the correction is refused by a rule; 2 usage error (no or bad `--set`, a field not on the list, a value of the wrong type, an empty `--reason`/`--by`), reported before the logbook is opened.
- A corrected callsign drops the stored DXCC hint; `backfill-dxcc` computes it again.

Search and filter (`list`, `list-dxcc`, `stats`, `export-adif`; `borg.logbook.search`, #31):
- **Options:** `--call CALL` (the normalized callsign; `*` matches any run of characters and `?` one, e.g. `--call 'Q1AAA*'` also finds `Q1AAA/P`; case and spaces are ignored, other characters are refused), `--band BAND` (ADIF band name, or `unknown` for entries without a band), `--mode MODE` (as logged, ignoring case; `unknown` for entries without a mode), `--path direct|repeater|network-linked|unknown`, `--since` and `--until` (UTC start time; `YYYY-MM-DD` means 00:00 UTC that day, otherwise ISO 8601 with an offset; `--since` is inclusive, `--until` exclusive). They combine with `--kind` and `--owner`; every given criterion must hold.
- **Only a selection:** a filter never changes, confirms or relabels an entry. `export-adif` with a filter still writes only `qso` and `swl` entries, leaves out unconfirmed `asr` entries (and reports how many of the selected ones), and never writes the owner. `stats` with a filter counts the selected entries, also for `--cty`; it stays a local view and is not an export.
- **Errors:** a bad criterion (unknown band, a pattern with other characters, a time without offset, `--until` not after `--since`) is a usage error (exit 2), reported before the logbook is opened, so no file is created.
- `aggregate` takes no search filter: its contract (ADR-0009) is unchanged.

Statistics (`stats`):
- **Output:** counts as TSV by kind, band, mode and path. With `--by-month` they are also split by UTC month. `--kind` and `--owner` filter as with `list`.
- **Last line:** received entries (`rx_event` + `swl`), candidates, operator-confirmed QSOs and QSLs received, each counted separately.
- **Local only:** this view is for the operator at the station. It does not suppress small counts, and modes show as logged. It is **not an export**: the only logbook data meant to leave the station is `aggregate` (ADR-0009).

Short identifier fields (`mode`, `repeater_id`, `source`, `rst_sent`, `rst_rcvd`) may not contain control characters such as tab or newline; notes may. A logbook written before this rule that already holds such a value fails loudly in `stats`, `aggregate` and when that entry is corrected, instead of printing broken lines. Correct the value by hand in that case. No such data is known, since everything so far runs in simulation.

The CLI is a **local tool for the station operator**. Access is limited by the database file permissions, not by RBAC. Checks per user exist only through `borg.identity.authz` (`readable_entries`, `export_log`).

## DXCC hint from CTY.DAT or CTY.CSV (#31)
`borg.logbook.cty` and `tools/dxcc_hint.py --cty FILE CALL …` give a DXCC entity **hint** for a callsign. The source is the AD1C Country Files (https://www.country-files.com/, CTY.DAT format), as decided by the operator in #31. One CTY.CSV (`VER20261114`, MIT) is bundled in `data/cty/`; `--cty bundled` reads it (operator decision 2027-01-02, #31: country data may go into the repository when its licence is clean). Its origin and licence evidence are in `data/cty/SOURCE.md`; `borg.logbook.cty` pins its sha256 and refuses a changed copy. The operator or host may still pass the path of a newer local copy. Most tests use an invented table; `tests/test_logbook_cty_bundled.py` checks the bundled file.

- **Two formats, detected by content:** CTY.DAT, and CTY.CSV, the same data with the DXCC entity number (operator decision 2027-01-02, #31). A file whose first line looks like `PREFIX,name,number,` is read as CTY.CSV, anything else as CTY.DAT.
- **CTY.CSV, read strictly:** one entity per line, `primary,name,dxcc,continent,cq,itu,lat,lon,utc offset,alias alias =CALL …;`. The format page of country-files.com could not be read from here (HTTP 403). The column order was assumed first and is now confirmed by the bundled real file (346 entities, expected DXCC numbers for known prefixes). The primary prefix is upper-case letters and digits, optionally with `/` and a short part that may be lower-case (`3D2/c`, `FO/m`). The check is strict: DXCC number 1–999, continent AF/AN/AS/EU/NA/OC/SA, CQ zone 1–40, ITU zone 1–90, numeric position, exactly 10 fields and a closing `;`. One line that does not fit refuses the whole file, so no number is ever guessed. A `*` record gets no number.
- **In the repository:** only the bundled AD1C CTY.CSV with its own MIT licence (`data/cty/LICENSE.CTY`, see LICENSING.md). Lists the operator has access to, such as the DXCC page of the DARC or a DXCC checklist as XLS, were read on 2027-01-02 for #31. They contain no DXCC numbers, and their rights do not allow publishing them here, so they stay out.
- Exact entries (`=CALL`) win, then the longest prefix; CQ/ITU zone overrides are used.
- Portable forms: `/P`, `/M`, `/QRP` and similar are ignored; with `DL/G4ABC` or `G4ABC/DL` the shorter part decides. Two parts of equal length are ambiguous and give no hint.
- `/MM` and `/AM` (maritime and aeronautical mobile) belong to no DXCC entity and give no hint. Records with `*` (e.g. WAE-only) are marked as not a DXCC entity.
- Each hint names its source: the file's version (`=VERyyyymmdd`) and sha256.
- `stats --cty FILE` adds counts by entity hint, per kind (receptions and contacts stay apart), with distinct callsigns; entries with no match and entries without a callsign are counted as `unknown` and `no-call`. This view computes the hint at report time from the given file; it does not read or write the stored hints.
- **DXCC coverage (hint):** `stats --cty FILE` also prints `# DXCC entities (hint) qso_operator_confirmed: N of D, qsl_received: N of D, received: N of D` (`stats.dxcc_coverage`). D is the number of DXCC entities in the given table (340 in the bundled `VER20261114`); `*` records are no entities. Confirmed QSOs, QSOs with a QSL received and receptions (`rx_event` + `swl`) stay apart; candidates count for none. With CTY.CSV entities are counted by DXCC number, with CTY.DAT by name. The entity comes from the callsign prefix, so this is a hint for the operator, not an award claim and not proof of where a station was; deleted DXCC entities are not in the CTY data and are not counted.
- A prefix says which administration issued the callsign, not where the station is. Without a file or a match the entity stays unknown.

### Stored hint (schema 2)
- **Table `dxcc_hints`**, one row per entry, apart from the entry: the hint is derived data, not part of what the operator logged or confirmed, so it has no revision and `correct()` cannot set it. Columns: callsign looked up, entity name, DXCC number, `is_dxcc` (0 for a `*` record), matched prefix, `exact`, continent, CQ/ITU zone, CTY version (`=VERyyyymmdd`) and sha256, the file's `DXCC`/`COUNTRY` as given, the comparison result `adif_check`, `basis` ("callsign prefix (CTY.DAT); a hint, not a verified country") and the time it was computed.
- **DXCC number:** CTY.DAT carries none, so it stays empty for every hint from that format. With CTY.CSV it is stored, and `list-dxcc` shows it.
- **When it is stored:** `Logbook(path, cty=table)`: every `add()`/`add_many()` of an entry with a callsign, so also `adif.import_into()`, `add-heard` and the RX captures. CLI: `add-swl --cty FILE`, `add-heard --cty FILE` and `import-adif --cty FILE`. Without a table nothing is stored. A callsign that matches nothing gets a row with an empty entity (looked up against that file, no hint), never an error. Entries without a callsign (`rx_event`) get no row.
- **Correction:** when `correct()` changes the callsign or the `DXCC`/`COUNTRY` in `extra`, the old row is deleted; with a table set it is computed again, otherwise the next backfill does it.
- **Old entries** (from schema 1 or added without a table) have no hint until `Logbook.backfill_dxcc_hints(table)` / `backfill-dxcc --cty FILE` runs. It fills only entries with a callsign and no row, in one transaction, so running it again adds nothing.
- **Refresh:** `backfill_dxcc_hints(table, refresh=True)` / `backfill-dxcc --cty FILE --refresh` also recomputes rows whose `cty_sha256` differs from the given file's. A second run with the same file changes nothing. Only `dxcc_hints` rows are written; the entry and its revisions stay untouched.
- `verify()` also checks (from schema 2) that every hint row belongs to an entry and was made for its current callsign.

### Comparison with ADIF `DXCC`/`COUNTRY`
- The file's `DXCC` and `COUNTRY` stay in `extra` as given and are exported unchanged. The hint is kept beside them; neither replaces the other.
- `adif_check` (also for any entry whose `extra` has these fields): empty if the file has neither; per field `unchecked` when there is nothing to compare (no hint, no DXCC number in the CTY data, or a non-numeric `DXCC`), else `match`/`mismatch`. Overall `mismatch` if any field differs, else `match` if one matched, else `unchecked`. With CTY.DAT a `DXCC` number is therefore always `unchecked`; with CTY.CSV it is compared as a number (`match`/`mismatch`).
- `COUNTRY` is compared with the entity name ignoring case and runs of whitespace only. ADIF uses the ARRL entity names and CTY.DAT its own short names, so a `mismatch` means "they differ, have a look", not "one is wrong".
- **Where the flag shows:** `list-dxcc [--check match|mismatch|unchecked] [--kind] [--owner]` (TSV: id, kind, call, hint entity, prefix, hint DXCC number, file `DXCC`, file `COUNTRY`, check, CTY version); `stats` adds a line with stored hints and the counts per result when at least one hint is stored; `export-adif` writes `APP_BORG_DXCC_HINT`, `APP_BORG_DXCC_HINT_PREFIX`, `APP_BORG_DXCC_HINT_SOURCE` (`CTY <version>`) and `APP_BORG_DXCC_CHECK` for entries with a stored hint (the hint fields only if entity and prefix are ASCII). These four fields are never exported from `extra`, so a copy from an imported file is kept but not passed on. `adif.export()` writes them only when given `hints=`.
- DXCC hints do not go into the aggregate. Its `countries` block (v2) comes only from the country the operator recorded.

## Not yet included
DXCC numbers (CTY.DAT has none); a run with the real AD1C file; correcting `path`, `repeater_id`, `own_call` or `extra` fields from the CLI; a UI that writes (the CLI has `correct` above), and search fields on the COMMAND DECK LOG page (#275; `GET /v0/log` already takes the criteria of the search filter above, read-only: docs/COMMAND_DECK.md); ASR integration (#20); ADX/`_INTL` fields; Core API (#2). Test data is synthetic only (`N0CALL`, `Q0TEST`, …).

## Entry owner (#31, #51)

`Entry.owner_id` stores the pseudonymous owner of an entry:
- a user id such as `u-trainee-1`, or
- `station` for shared station events.

`None` counts as `station`. This covers entries written before the field existed, and entries written by `RxCapture`.

Rules:
- The owner is validated on write.
- It cannot be changed with `correct()`.
- It is **never exported to ADIF**.

Access decisions stay in `borg.identity.authz`, which reads `owner_id`:
- `readable_entries()` for `log.read`
- `export_log()` for `log.export`

The logbook does not grow a second permission model.

## ADIF interop (#46 PoC 2)

Import and export were checked against three synthetic files in the style of foreign exports (`tests/fixtures/adif/`, `tests/test_adif_interop.py`). Import → confirm by the operator → export → re-import gives the same core fields. A second export is byte-identical to the first.

Rules confirmed or added in the process:
- **`BAND` is checked against the frequency.**
  - The frequency that counts is TX for a QSO and RX for an SWL report.
  - If `BAND` matches, it is taken over and not kept again in `extra`.
  - If it contradicts the frequency, the record is rejected: with `import_into()` by default the whole import (atomic), with `import-adif` / `skip_rejected=True` only that record.
  - Without a frequency, `BAND` stays in `extra` as the fallback for `Entry.band`.
- **Foreign QSL confirmations are not re-exported.** These are `QSL_RCVD=Y`, `LOTW_QSL_RCVD` and similar fields. They never set this log's `qsl_rcvd`.
- **An import never confirms a QSO.** It only creates `qso_candidate` or `swl` entries.
- **A wrong field length is not accepted.** Example: `<CALL:7>Q3TEST/P`. The truncated callsign fails validation.

Limits:
- No real exports from other programs were tested. The fixtures only follow the specification.
- ADX (XML) is not supported.

## Packet SWL entries (`borg.station.PacketCapture`, #31, #46)

`PacketCapture(logbook, channel).capture(frame, at_utc)` turns an AX.25 frame that passed the FCS check in `borg.packet.demod` into an **SWL entry**. It is **never** a QSO or a QSO candidate.

**What is stored:**
- **Callsign:** the source callsign without SSID; the SSID goes into `APP_BORG_AX25_SSID`.
- **Mode and frequency:** mode `PKT`, frequency from the channel.
- **Origin:** `source` is `packet-decode`, or `packet-decode-sim` for a simulated radio profile. Confidence is 1.0, since the FCS was correct.
- **Frame details:** destination, digipeater path and info length, as APP fields.

**What is not stored:** the **info field itself**, so no third-party APRS positions, messages or comments.

**Path:** on a direct channel, a frame that a digipeater has repeated is logged as `repeater`.
- **`repeater_id`:** the last repeating digipeater, if it is a station callsign, without SSID (the SSID stays visible in `APP_BORG_AX25_PATH`). It stays empty for an unreplaced alias such as `WIDE1*`, `TRACE3-2*` or `RELAY*`.
- **Repeater or internet-linked channel:** the channel's path is kept, so no network information is lost.
- **Always:** the digipeater path is in `APP_BORG_AX25_PATH`, in TNC2 style with `*` only after the last repeating digipeater.

This says nothing about iGates.

**Duplicates:** the same frame (source, destination and info) heard again within 30 s, typically a digipeated copy, is logged once. That comparison uses a hash of the info field held **in memory only**.

**Entry id:** derived from values that are stored anyway (source, frequency, sender, destination, second), never from the info field. A stored entry therefore cannot be used to confirm a guessed info content. Ids are deterministic, so re-running a capture adds nothing. Two different frames from the same sender to the same destination within the same second share an id, and the second one counts as `already_logged`.

**Skipped:** sources that are not callsign-shaped (tactical calls, `WX`, …) are counted in `stats.non_callsign` and not logged.

**Limits:**
- **Time:** `capture_timed(decode_samples_timed(...), start_utc)` logs each frame at the moment its closing flag ended. The time is derived from the sample position, so it is only as good as `start_utc` and the sample clock of the recording.
- **Not physical:** everything here has been checked in simulation only.

## Aggregate export (`python -m borg.logbook aggregate`, #31, #25)

Decision record: [ADR-0009](adr/0009-logbook-aggregate-contract.md). Common submodes (FT4, JS8, USB, PSK31, DMR, C4FM, …) are counted under their ADIF mode.

The aggregate export is the counts-only input for the public status and WORLD MAP pages (#25). Contract: `contracts/logbook-aggregate.v2.schema.json` (v1 until 2027-01-02, without countries). The cross-field rules are checked by `borg.logbook.aggregate.validate`.

**What it contains:**
- **Totals:** one per kind (`rx_event`, `swl`, `qso_candidate`, `qso`).
- **Cells:** counts per (kind, band, mode, path). A cell with fewer than `min_cell` entries (default 3) is not shown; it is only counted in `suppressed`.
- **`reached`:** counts **operator-confirmed QSOs** only, and QSLs among them. Receptions and candidates are never counted as reached.
- **`period`:** the first and last **month** only.
- **`countries` (v2):** the ISO codes of the 195-country catalog (`borg.logbook.countries`, with its version and denominator).
  - **`reached`:** countries reached by operator-confirmed QSOs.
  - **`qsl_received`:** the countries among them with a QSL received.
  - **Counters:** the QSOs without a country (`qso_without_country`) and with a code the catalog lists as an edge case (`qso_not_counted_code`).
  - **Source:** only the `country` the operator recorded on the entry, never a callsign prefix or a DXCC hint. Receptions and candidates never count.
  - **No count per country.** A country reached by a single QSO is still listed, because that is the mission count. Whether that may be published is decided in the #25 gate.

**What it never contains:** callsigns, locators, notes, ids, owners, repeater ids, APP fields or times of entries. Band and mode are **closed lists**: ADIF band names plus `unknown`, and ADIF modes plus `OTHER`/`unknown`. Free text from typed input or a foreign ADIF file (e.g. a `BAND` without frequency) therefore cannot carry a callsign or locator into the document. `validate` checks the same lists, and it reports malformed documents instead of raising.

**Not a publication:** every document says `publication.approved: false`. Only the #25 privacy gate, decided by a person, can approve one. The command writes a local file or stdout and uploads nothing.
