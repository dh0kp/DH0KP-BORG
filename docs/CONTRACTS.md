# Capability contracts (v1)

Status: draft contract for #1. Interfaces inside it are versioned `0.x` and may still change.

Every BORG module (core, node, radio, rotor, guard, audio, actuator) describes itself in a
**capability manifest**: a transport-independent JSON document conforming to
[`contracts/capability-manifest.v1.schema.json`](../contracts/capability-manifest.v1.schema.json).
Examples live in [`contracts/examples/`](../contracts/examples/). The `module.id` of each example must be listed in
[`hardware/registry.json`](../hardware/registry.json) (checked by the tests). Logical guard modules (`BORG-GUARD-*`)
are exempt, because they are not hardware items.

Validate with the standard library only:

```sh
python3 tools/validate_manifest.py contracts/examples/*.json
```

The JSON Schema covers structure only. The rules below are **not encoded in the schema**. Some could be,
but keeping them in one place avoids two diverging rule sets. `tools/validate_manifest.py` is normative:
it checks the structure and these rules. A consumer that validates with the schema alone (for example
the website, #25) must also run the validator. If schema and validator disagree on structure, the
validator wins and the disagreement is a bug.

## Versioning
- `schema_version` is the manifest format (integer). A breaking change gets a new schema file and a new value.
- `interface` + `interface_version` (`MAJOR.MINOR`) identify the protocol of one capability, e.g. `borg.radio.ptt` `0.1`.
  A consumer accepts the same MAJOR and an equal or higher MINOR. While MAJOR is `0`, any MINOR change may break compatibility.

## Safety rules
| Rule | Requirement |
|------|-------------|
| S1 | Fail-safe default per `safety_class`: `none` → `idle`, `tx` → `rx-inhibited`, `actuator` → `stopped`. |
| S2 | Every `tx` or `actuator` capability names the local guard module (`guard_ref`) that can inhibit it independently of the network. |
| S3 | Interfaces that can key a transmitter or move hardware have a fixed safety class (deny by default). `borg.radio.*`, `borg.amp.*`, `borg.ptt.*`, `borg.tx.*` and `borg.guard.tx.*` are `tx`. `borg.rotor.*` (including position setpoints), `borg.actuator.*`, `borg.relay.*` and `borg.motor.*` are `actuator`. Each key covers the name itself and all sub-names, and the longest matching key wins. Exemptions are **exact names only**: `borg.radio.status` (read-only telemetry) and `borg.radio.rx` (receive audio). Sub-names such as `borg.radio.rx.ptt` stay bound. Adding an exemption needs a justification in the PR. Limit: names outside these namespaces (e.g. `borg.radio_ptt`) are not bound, so new namespaces that can key or move must be added in the same PR. |

S2 checks only the reference format inside one manifest. Whether `guard_ref` resolves to a registered, live module
with role `guard` is checked by the core registry (`borg.core.Registry.guard_status`, docs/CORE.md).

A manifest only *declares* these properties. The guard state machine (#5) and the hardware
interlocks enforce them. A valid manifest is no safety approval.

## Status model and evidence gates
| Status | Meaning | Gate |
|--------|---------|------|
| `planned` | Designed, not implemented. | none |
| `simulated` | Implemented and tested in simulation or CI. | E2: at least one `simulation` or `ci` evidence entry |
| `bench-pending` | Implemented, waiting for physical test (*awaiting bench evidence*). | none |
| `physically-accepted` | Verified on real hardware. | E1: at least one `bench` evidence entry with `hardware_revision`, `test_setup`, non-empty `measurements` and `log_ref` |
| `blocked` | Cannot proceed. | W1: `blocker` with `missing`, `owner`, `next_step`; `blocker` is not allowed on any other status |
| `deprecated` | Superseded. | none |

Simulation or CI evidence never satisfies E1, so a simulation result can never mark a capability as physically accepted.
Evidence references point to public, rights-cleared material: no station locations, private addresses or credentials.

## Command envelope (v1, #51)

Decision record: [ADR-0008](adr/0008-command-envelope.md).

Every control command sent to a node or adapter is wrapped in a
[`borg.command-envelope` v1](../contracts/command-envelope.v1.schema.json). It carries:

- `principal_id`: the pseudonymous user (`u-…`, see [IDENTITY.md](IDENTITY.md)).
- `session_id`: optional, for training sessions.
- `lease`: the resource and the fencing token of the issuer's control lease.
- `seq`: strictly increasing sequence number.
- `issued_at`: sender wall clock, in UNIX seconds.
- `op` and `args`: the operation and its arguments.

The receiving side runs `borg.identity.envelope.check(env, leases, now, allowed_ops=…, replay=…)`
before it acts. The check fails closed:

- **E1:** A malformed envelope is refused. Patterns are matched in full, so a trailing newline is malformed.
- **E2:** The receiver must declare a non-empty `allowed_ops`. Any other op is refused.
- **E3:** Some ops are refused in every case, even if the receiver lists them:
  - the ops in `LOCAL_ONLY_OPS`;
  - exact keying and motion names;
  - any op containing an unambiguous forbidden substring (`ptt`, `transmit`, `morse`, `rotat`, `flash` …);
  - any op with a forbidden name part (`ptt`, `tx`, `cw`, `morse`, `tune`, `rotate`, `pos`, `goto`, `ota`, `flash` …).

  Only the exact read-only ops in `READ_EXEMPT_OPS` (`get_ptt`, `get_tx_power`, `get_azimuth`, `get_elevation`, `get_position`, `read_position`) are exempt from the heuristics. There is no prefix rule: `get_set_ptt` stays forbidden.

  If the receiver lists one of them, that is a configuration error and every op is refused. **An envelope is never a TX or motion permission.**
- **E4:** The safe direction (`stop`, `release_ptt`, `disable`, `safe_state`) is never blocked by lease state.
- **E5:** The principal must hold the live control lease, and the token must be that lease's current token. A stale or foreign token is refused.
  For a `callsign:` resource the receiver also passes `day=` (its current UTC date, see [IDENTITY](IDENTITY.md)); without one the envelope is refused, and the lease manager checks the assignment on that date. Other resources ignore `day`.
- **E6:** `seq` must strictly increase per principal, resource and token. A replayed or out-of-order envelope is refused.
- **E7:** `issued_at` may be at most `max_age_s` old (default 5 s) and at most `max_skew_s` in the future (default 1 s).

Limits:
- The envelope is not signed. The transport is authenticated per node (#2). An end-to-end signature is still open.
- Only the rig and rotor command services (`src/borg/adapters/rig_service.py`) call `check()` so far; nodes and other adapters do not.
- `session_id` and `args.identity` are read only by the rig command service: with a `sessions` lookup it refuses a trainee's envelope unless it names the trainee's registered session and an identity that passes `TrainingSession.check_identity()` ([IDENTITY](IDENTITY.md), I9). `check()` itself does not read them.

## Logbook aggregate (`borg.logbook.aggregate` v2)

This is the only logbook data meant to leave the station: counts only, in closed vocabularies, and never approved by itself. Details are in [LOGBOOK.md](LOGBOOK.md#aggregate-export-python--m-borglogbook-aggregate-31-25). Schema: [`contracts/logbook-aggregate.v2.schema.json`](../contracts/logbook-aggregate.v2.schema.json). v2 adds the countries of the catalog reached by operator-confirmed QSOs; v1 ([schema](../contracts/logbook-aggregate.v1.schema.json)) had `countries: unknown`. Decision record: [ADR-0009](adr/0009-logbook-aggregate-contract.md).

## ASR transcript segment (`borg.asr-transcript-segment` v1, #277)

The words an ASR engine read from one stretch of received audio, with times, confidences, engine, model and audio sha256, always a candidate with provenance `source: asr`, `operator_confirmed: false`. In memory only, never stored. Checked by `borg.ear.asr.validate`. Details are in [FIRST_CONTACT_RX.md](FIRST_CONTACT_RX.md). Schema: [`contracts/asr-transcript-segment.v1.schema.json`](../contracts/asr-transcript-segment.v1.schema.json). Decision record: [ADR-0021](adr/0021-local-asr-tts.md).

## Board profile (`borg.board-profile` v1, #22)

A board profile describes one board family and its pin classes; a pin assignment is checked against it without hardware. A `tx` or `actuator` signal never goes on a strapping pin or on a pin that is active during boot. Details are in [hardware/README.md](../hardware/README.md#board-profiles-and-pin-checks-hardwareboards-22). Decision record: [ADR-0010](adr/0010-board-profiles-and-pin-checks.md).

## Node profile (`borg.node-profile` v1, #276)

A node profile names a board profile, the I2C, SPI and I2S buses with their GPIOs, the peripherals and the MQTT topics a node publishes. Its pins are checked with `borg.board` against the board profile, its topics against fixed rules (prefix `borg/v1/node/<node_id>/`, no wildcard, no station location, publish only). Details are in [NODE_PROFILES.md](NODE_PROFILES.md). Schemas: [`contracts/node-profile.v1.schema.json`](../contracts/node-profile.v1.schema.json), [`contracts/node-discovery.v1.schema.json`](../contracts/node-discovery.v1.schema.json).

## HQF report (`borg.hqf-report` v1, #22)

A hardware qualification report lists, for one board profile and one firmware build (version and build hash), the tests a qualification firmware or a simulation ran. Each test has a result: `PASS`, `FAIL`, `SKIP` or `UNKNOWN`, and `SKIP`/`UNKNOWN` need a reason. `borg.hqf.validate` (CLI `tools/validate_hqf.py`) never raises and checks:
- **Synthetic and real apart:** `context.kind` is `simulation`, `ci` or `bench`.
  - Only bench reports may carry `hardware_revision`, `test_setup`, `log_ref` and `calibration`, and they must carry the first three.
  - Every bench `PASS`/`FAIL` needs measurements (rule E1).
- **No identifying or raw data:** closed field sets, texts of at most 200 characters, and a scan that refuses:
  - MAC addresses (with `:`, `-`, `.` or as 12 hex digits) and MAC CRCs,
  - local device paths (`/dev/…`, `COMn`),
  - USB serial numbers,
  - raw dumps: hex runs of 33 or more digits and base64 runs of 44 or more characters anywhere except `firmware.build_hash`; at most 32 measurements per test.
- **Calibration apart:** device-specific values (`adc_vref_mv`) sit in their own `calibration` block, never in the generic part.
- **Never an acceptance:** `summary()` reports counts and whether a report is bench evidence; `acceptance` is always false. Acceptance stays with the review and the operator (AGENTS.md).

Example: [`contracts/hqf-examples/esp32-classic-sim.json`](../contracts/hqf-examples/esp32-classic-sim.json). It is a simulated report, not a measurement. Decision record: [ADR-0011](adr/0011-hqf-report-contract.md). There is no JSON Schema file for this contract yet; the rules are in `borg.hqf`.
