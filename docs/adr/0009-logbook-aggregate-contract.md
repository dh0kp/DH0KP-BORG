# ADR-0009: Counts-only aggregate as the only logbook data that leaves the station
Status: proposed (#31, #25). Defined and tested locally. Nothing is published; no website consumes it yet.

## Context
The public website (#25) is meant to show the mission status and a WORLD MAP. The logbook (#31) holds personal data:
- other stations' callsigns, as heard or worked,
- locators, notes and times,
- pseudonymous owners (#51).

The public repository is itself a publication target (#25, section 5), so the boundary must sit **before** anything is committed or uploaded. Two reviews of the first implementation found free-text channels that bypassed the "no callsigns" promise:
- an ADIF `BAND` without frequency,
- `MODE`,
- in manipulated documents, `period` and `countries.reason`.

## Decision
1. **One contract crosses the boundary:** `borg.logbook.aggregate` v1 ([schema](../../contracts/logbook-aggregate.v1.schema.json)); since amendment 1 it is v2. `borg.logbook.aggregate` is normative: `build` produces documents and `validate` checks them. Raw entries, ADIF files or logbook databases never cross it.
2. **Counts and closed vocabularies only:**
   - Every string in a document comes from a fixed list: kind, ADIF band, ADIF mode with submodes mapped, path, or a constant text.
   - Anything else becomes `unknown` or `OTHER`.
   - The period is two months (`YYYY-MM`).
   - No callsign, locator, note, id, owner, repeater id, APP field or time of an entry appears.
3. **Small cells are folded:** a (kind, band, mode, path) cell with fewer than `min_cell` entries (default 3) is only counted in `suppressed`.
4. **Reached means operator-confirmed:** only `qso` entries count, and the model allows those only with an operator and a confirmation time. Receptions and candidates never count as reached.
5. **Never self-approved:** `publication.approved` is the constant `false`. Approval is a decision a person takes in the #25 privacy gate, outside this contract. No code in this repository sets it or uploads anything.
6. **Validation is the gate's first step:** `validate` reports a malformed or manipulated document and never raises. `build` never returns a document that fails `validate`.
7. **Countries stay `unknown`** until a country/DXCC catalogue with sources and a clear licence exists (#31). Adding one needs a new contract version. (Fulfilled by amendment 1.)

## Consequences
- **No country map yet:** the website can show progress by kind, band, mode and path, but no countries. (Superseded by amendment 1.)
- **Reverse calculation:** exact totals keep the mission count readable. They also let anyone work out how many entries of a kind are in suppressed cells, and they make a very small logbook recognisable over `period`. Whether that is acceptable is decided in the #25 gate; this ADR does not decide it.
- **Changing the contract:** new fields need a new contract version and the same closed-vocabulary rule.

## Not covered
- **The #25 gate itself:** who approves, where approved documents are stored, and how they reach the website build.
- **Logbook data of other modules:** for example contest results (#18).

## Amendment 1 (2027-01-02): countries from the operator's record, contract v2 (#31)
Point 7 is fulfilled. The country catalog `borg.logbook.countries` v1 now exists, with sources and licences: the 195 UN member and observer states, with ISO codes from Debian iso-codes. Its edge cases are listed and not counted. `borg.logbook.aggregate` v2 ([schema](../../contracts/logbook-aggregate.v2.schema.json)) replaces `countries: unknown` with a block:
- **The catalog:** `catalog`, `catalog_version` and `denominator`, which must match the catalog the document is checked against.
- **`reached`:** the sorted, distinct ISO codes of catalog countries with at least one operator-confirmed QSO.
- **`qsl_received`:** the subset of them with a QSL received on such a QSO.
- **Counters:** the QSOs without a recorded country (`qso_without_country`) and with a code the catalog lists as an edge case (`qso_not_counted_code`).

Rules:
1. **Only the operator's record counts:** the source is the entry's `country`, which the model accepts only as a catalog code. A callsign prefix and a DXCC hint (CTY data) are never used, so the document holds no DXCC entity.
2. **Reached stays operator-confirmed (point 4):** receptions and candidates never put a country into the block.
3. **No count per country:** only the list of codes appears. The bound "countries plus the two counters ≤ QSOs" is checked.
4. **Closed vocabulary (point 2):** codes must be in the catalog, so no free text reaches the document.

Consequence: the WORLD MAP can show the countries reached. A country reached by a single QSO is listed like any other. Whether the #25 gate allows that for a very small logbook is its decision, as for the totals. v1 documents are no longer produced; `validate` accepts v2 only.

