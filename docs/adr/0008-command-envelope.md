# ADR-0008: Command envelope for control commands
Status: proposed (#1, #51). Defined and tested in simulation. No node or adapter calls it yet.

## Context
Leases and fencing tokens (ADR-0007) only work if every control command carries them, and if the receiving side checks them. The command crosses module boundaries: identity, core, node and adapters. AGENTS.md asks for an ADR for decisions of this kind. The review of #59 found four gaps in the first version:
- a trailing `\n` could bypass the op check;
- a fixed blocklist with an optional allowlist did not fail closed;
- there was no replay protection inside the age window;
- STOP depended on lease state.

## Decision
1. **One envelope for every control command:** `borg.command-envelope` v1 ([schema](../../contracts/command-envelope.v1.schema.json)). It carries `principal_id`, optional `session_id`, `lease` (resource and fencing token), `seq`, `issued_at`, `op` and `args`. `borg.identity.envelope` is normative. The JSON Schema only describes the structure.
2. **Deny by default:** Every receiver declares the ops it offers (`allowed_ops`, non-empty, required). Every other op is refused.
3. **Never keying or motion:** These ops are refused in every case, even if a receiver lists them:
   - `LOCAL_ONLY_OPS`;
   - exact keying and motion names;
   - any op containing an unambiguous substring (`ptt`, `transmit`, `morse`, `carrier`, `rotat`, `flash`, `firmware` …), so that run-together names are caught;
   - any op with a name part such as `ptt`, `tx`, `cw`, `morse`, `tune`, `rotate`, `pos`, `goto`, `ota` or `flash`.

   A short, exact list of read-only ops that name what they read (`READ_EXEMPT_OPS`: `get_ptt`, `get_tx_power`, `get_azimuth`, `get_elevation`, `get_position`, `read_position`) is exempt from the heuristics. This is not a prefix rule: `get_set_ptt` or `read_then_transmit` stay forbidden. The receiver must implement the exempt ops without side effects. The substring list is a deliberate selection of unambiguous terms and is not complete; the mandatory allowlist remains the main protection.

   A receiver whose allowlist contains such an op has a configuration error, and everything is refused. TX and motion stay with the local guard (#5) and the release gates (#17).
4. **The safe direction is never blocked:** `stop`, `release_ptt`, `disable` and `safe_state` are accepted from any well-formed envelope, without lease, age or replay checks. Making things safe must work even after a takeover, an expired lease or a clock reset. Nodes also keep their local STOP, which needs no envelope.
5. **Fencing:** The principal must hold the live control lease, and the token must be that lease's current token.
6. **Replay:** `seq` must strictly increase per (principal, resource, token). A refused command does not use up its `seq`.
7. **Clock:** `issued_at` is the sender's wall-clock time in UNIX seconds, `now` is the receiver's. Allowed: at most `max_age_s` old (default 5 s), at most `max_skew_s` in the future (default 1 s). Lease bookkeeping uses the receiver's clock only. If the receiver's clock runs backwards, all leases are dropped; only safe-direction ops are still accepted.

## Consequences
- **No authentication of its own:** The envelope is not signed. The transport is authenticated per node (HMAC, #2/#60). An end-to-end signature with the principal's key is still open.
- **Anyone may send STOP:** Any client that can reach a receiver can make it safe. That is intended.
- **Before any adapter or node acts on commands:** the adapter or node must call `check()`. Until then nothing uses it.
- **The name parts are a heuristic:** They come on top of the mandatory allowlist and do not replace it.
