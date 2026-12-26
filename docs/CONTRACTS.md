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

Every control command sent to a node or adapter is wrapped in a
[`borg.command-envelope` v1](../contracts/command-envelope.v1.schema.json). It carries:

- `principal_id`: the pseudonymous user (`u-…`, see [IDENTITY.md](IDENTITY.md)).
- `session_id`: optional, for training sessions.
- `lease`: the resource and the fencing token of the issuer's control lease.
- `issued_at` and `op`: when the command was issued and what it does.
- `args`: optional arguments for the operation.

The receiving side runs `borg.identity.envelope.check()` before it acts. The check fails closed:

- **E1:** A malformed envelope is refused. Unknown fields count as malformed.
- **E2:** These ops are refused in every case, whatever the lease says:
  - the ops in `LOCAL_ONLY_OPS` (authorize, enable, clear_lockout, provision, factory_reset, recover, config_local)
  - keying and motion ops (ptt, request_ptt, transmit, move, park …)

  Keying and motion stay with the local guard (#5). **An envelope is never a TX or motion permission.**
- **E3:** The principal must hold a live control lease on the resource, and the token must be that lease's current token.
  - A stale token is refused. This covers a token from before a takeover or a re-acquire.
  - A token presented by a different principal is refused.
- **E4:** `issued_at` must lie within `max_age_s` (default 5 s) before `now`. A timestamp in the future is refused.
- **E5:** A receiver may restrict `op` to the ops it offers (`allowed_ops`).

Limits:
- The envelope is not authenticated by itself. Transport authentication is handled per node (#2). An end-to-end signature with the principal's key is still open.
- Adapters and nodes do not call `check()` yet.
