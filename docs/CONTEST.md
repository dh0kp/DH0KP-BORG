# Contest engine (#18), shadow mode

Status: **shadow evaluation only.** `src/borg/contest/` scores logbook entries against a contest profile, computes metrics and writes EDI text. Tests: `tests/test_contest.py`, synthetic data only (`Q1TEST`, `Q1ALFA`, …).

> **Shadow logs are hypothetical.** Never submit them as real contacts. This code never transmits, never keys PTT and never confirms a contact. It writes no files and sends nothing. The caller gets strings and objects back.

## Profiles (`profiles.py`)
Profiles are versioned data (`id`, `version`). They are **simplified models**. The rules that count are always the organiser's current rules. This repository does not claim any reading of a rule to be binding. Reference for the IARU-R1 VHF+ contests (link from #17, reference only): <https://www.iaru-r1.org/wp-content/uploads/2026/09/Rules-IARU-R1-VHF-up-Contests.pdf>.

| Profile | Band | Modes | Exchange | Points |
|---------|------|-------|----------|--------|
| `iaru-r1-vhf-2m` v1 | 2m | SSB, FM, CW | RST + serial number + locator, both directions | 1 per km |
| `repeater-fm` v1 | – | FM | – | **never** (`scores=False`) |

These values in `iaru-r1-vhf-2m` are **assumptions**. Check them against the organiser's text before you use the profile for anything other than shadow evaluation:
- earth radius 6371.291 km on a sphere
- rounding `floor_plus_one`, which is `floor(km) + 1`, so a contact in the same locator is worth 1 point
- locators of exactly 6 characters, own and received

`locator.DEFAULT_EARTH_RADIUS_KM = 6371.0` is used only when no profile radius is given.

## Locator and distance (`locator.py`)
- Maidenhead locators of 4 or 6 characters: field `A–R`, square `0–9`, subsquare `A–X`. Input is case-insensitive. Anything else raises `LocatorError`. Whitespace is not stripped and nothing is completed or guessed.
- Coordinates are the centre of the square (4 characters) or subsquare (6 characters). The distance is the great-circle distance on a sphere (haversine), unrounded. The profile turns it into points.

## Rules
- **C1** Evaluation is shadow and hypothetical (`ContestResult.hypothetical` is always `True`).
- **C2** `rx_event` and `swl` are never contacts (`not_a_contact`). Shadow evaluation scores `qso_candidate` and `qso`. A submission accepts only operator-confirmed `qso` (C10).
- **C3** Required fields: UTC start time, worked call, own call, `rst_sent`, `rst_rcvd` (phone 2 digits `[1-5][1-9]`, CW 3 digits), serial sent `STX` and received `SRX` (1–4 digits, > 0), received locator `GRIDSQUARE`, own locator (`MY_GRIDSQUARE` in the entry or `own_locator` of the station). Missing or malformed fields make the contact `incomplete`. It is never scored and nothing is filled in. An entry that breaks the logbook rules is `invalid`.
- **C4** Contacts via a repeater or a network link (`path` repeater/network-linked or a `repeater_id`) are `repeater` with 0 points. The `repeater-fm` profile gives 0 points for every contact (`not_scored`).
- **C5** Dupe: the same normalized call on the same band, after an earlier `valid` contact in time order. A dupe is logged with 0 points (EDI `D`). An incomplete earlier contact does not make a later one a dupe. `Q1ALFA` and `Q1ALFA/P` are treated as different calls.
- **C6** Wrong band, a mode outside the profile or a time outside the optional `period` gives `out_of_profile`.
- **C7** Points come from `Profile.points_for(distance_km)`. Totals are `total_points`, `qso_count` and `dupes`, plus `odx` (the longest scored distance).
- **C8** An invalid `own_locator` raises an error. If an entry's `MY_GRIDSQUARE` differs from the station locator, the entry is incomplete. Moving (rover) stations are out of scope.
- **C9** `metrics()` uses only the data it is given. If a value cannot be computed, it is `None`. Nothing is estimated.
  - `detection_rate`: the share of `reference_calls` that appears as a call in the entries. `None` without reference data.
  - `mean_qso_duration_s`: computed only from entries with an `end_utc`.
  - `reaction_time_s`: the mean of the given `reaction_times_s`.
  - `error_rate`: (incomplete + invalid) / contacts.
  - `odx_km` and `mean_distance_km`: over scored contacts.
- **C10** EDI submission export (below) is refused unless all of its conditions hold.

## EDI (`edi.py`)
REG1TEST text, as far as the format is publicly documented. Lines end with CRLF. Values must be ASCII and must not contain `;`, `[`, `]` or line breaks.
- Header: `[REG1TEST;1]`, `TName`, `TDate` (first;last contact date), `PCall`, `PWWLo`, `PExch`, `PBand`, optional `PAdr1`, `PAdr2`, `PSect`, `PClub`, `RName`, `RCall`, `SPowe`, `SAnte`, `SAntH`, `MOpe1`, `MOpe2`. Then `CQSOs`, `CQSOP`, `CToSc`, `CODXC`, `[Remarks]` and `[QSORecords;n]`.
- QSO line: `YYMMDD;HHMM;Call;Mode;SentRST;SentNr;RcvdRST;RcvdNr;RcvdExch;RcvdWWL;QSOPoints;NewExch;NewWWL;NewDXCC;Duplicate`.
  - Mode codes: SSB 1, CW 2, AM 5, FM 6, others 0.
  - Serial numbers are written with 3 digits.
  - `NewExch`, `NewWWL` and `NewDXCC` stay empty because they are not computed.
- **Shadow (default):** the shadow marker `SHADOW-HYPOTHETICAL-NOT-FOR-SUBMISSION` appears in three places:
  - at the start of `TName`, which contest software shows
  - in `[Remarks]`, followed by a note that the file is hypothetical
  - at the start of the file name from `edi_filename()`

  Candidates may appear in a shadow export. A submission file never contains the marker.
- **Submission:** `export_edi(..., mode="submission", operating_mode=<release-gate mode>)` raises `SubmissionRefused` in each of these cases:
  - the gate `release_gates.check(operating_mode, "contest-scoring")` is not open. A missing mode, an error or a decision that is not open all count as closed.
  - any contact is not a valid operator-confirmed `Kind.QSO`
  - any contact is simulated (`source` such as `qso-engine-sim`, `APP_BORG_SIMULATION`, autonomous QSO mode)
  - any contact is not `valid` or `dupe`
  - the profile does not score

  With the shipped register every `contest-scoring` gate is closed (docs/RELEASE_GATES.md), so a submission export is always refused at the moment.

- **Reading (`parse_edi(text)`, #18):** gives `(header, entries, info)` for replay and round trips.
  - **Entries:** Every QSO line becomes a logbook `Entry` of kind `qso_candidate` with source `edi-import`. An EDI file is no operator confirmation, as with ADIF import.
  - **Fields for the engine:** The engine fields go where `evaluate` reads them: `STX`, `SRX`, `GRIDSQUARE`, `BAND` (from `PBand`) and `MY_GRIDSQUARE` (from `PWWLo`) in `extra`.
  - **Untrusted fields:** The file's points, `NewExch`/`NewWWL`/`NewDXCC` and the duplicate flag are kept as `EDI_*` fields and never trusted. Scoring is done again by `evaluate`.
  - **Band:** A `PBand` that is not in the small table (50, 70, 144/145, 432/435 MHz, 1,3 GHz) gives no band. `info["notes"]` says so, instead of guessing.
  - **Shadow files:** `info["shadow"]` is true when the shadow marker is in `TName` or `[Remarks]`.
  - **Errors:** Any malformed line, wrong field count, unknown section, duplicate header key, or a `[QSORecords;n]` that does not match raises `EdiError` with the line number for the whole file. Nothing is read halfway.
  - **Round trip:** `export_edi` → `parse_edi` → `evaluate` gives the same status and points per contact (test with synthetic Q-prefix calls). Real contest files are not in the repo.

## ADIF
ADIF export reuses the logbook exporter `borg.logbook.adif.export` unchanged. The contest fields `STX`, `SRX`, `GRIDSQUARE` and `MY_GRIDSQUARE` live in `Entry.extra` and are written back verbatim. Candidates are never exported (docs/LOGBOOK.md).

## Limits
- The rules are a model. These are not implemented: multipliers, WWL and DXCC bonuses, sections and power classes, the organiser's checking (UBN/cross-check), rover stations, multi-band totals in one EDI file, other bands and contests.
- The EDI layout follows public descriptions of REG1TEST. It has not been checked with any organiser's software.
- No physical validation. No RF was used.
