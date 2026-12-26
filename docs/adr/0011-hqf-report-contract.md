# ADR-0011: HQF report contract
Status: proposed (#22). Checked locally and in CI. No qualification firmware produces reports yet.

## Context
The operator's HQF plan (#22) asks for a versioned, structured PASS/FAIL/SKIP report per board profile and firmware build. It keeps synthetic tests and real evidence apart. A report must not publish a MAC, a MAC CRC, a local path, a secret or a raw dump. Reports will be committed or attached to public issues, so the boundary sits in the format and its validator.

## Decision
1. **One format:** `borg.hqf-report` v1, checked by `borg.hqf.validate`, which never raises. The CLI is `tools/validate_hqf.py`.
2. **Closed fields and bounded texts:**
   - every object has a closed set of fields;
   - texts are at most 200 characters, a test has at most 32 measurements, a report at most 500 tests;
   - a scan refuses MAC addresses in the usual notations, MAC CRCs, local device paths, USB serial numbers and raw dumps (33+ hex digits, 44+ base64 characters). Only `firmware.build_hash` may hold a long hex value.
3. **Synthetic and real apart:** `context.kind` is `simulation`, `ci` or `bench`.
   - Bench fields and device calibration are allowed only in `bench` reports, and the bench context is required there.
   - Every bench PASS/FAIL carries measurements (CONTRACTS.md rule E1).
4. **No acceptance in the format:** `summary()` always reports `acceptance: false`. Acceptance is the review's and the operator's decision.
5. **Profiles must exist:** `board_profile` must name a profile in `hardware/boards/` (ADR-0010).

## Consequences
- **The scan is a heuristic.** It reduces accidents; it does not prove that a report holds no identifying data. Review stays the gate.
  - A dump split into pieces of 32 hex digits still passes; the limits only make that harder.
  - In the other direction, the scan refuses some harmless texts. A report has to write them differently. Examples, not a complete list:
    - a standalone run of exactly 12 hex digits (`123456789012`, `deadbeefcafe`), three groups of 4 hex digits with dots (`1234.5678.9abc`) and six hex pairs separated by spaces (`10 20 30 40 50 60`) count as a MAC address;
    - 8 or more hex bytes separated by spaces, colons or hyphens count as a dump;
    - `usb-…_` followed by four or more lowercase letters or digits (`usb-hub_port`) counts as a USB serial number;
    - `serial:` or `serial number =` anywhere, and `COM` followed by digits (`COM3`), count as a serial number or a device path.
- **Long hex values are refused,** even harmless ones, outside the build hash. A real need for one is a new contract version.
- **No JSON Schema file yet;** the rules live in `borg.hqf`.
