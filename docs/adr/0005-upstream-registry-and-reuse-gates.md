# ADR-0005: Upstream registry and reuse gates
Status: accepted (#46, operator assignment of 2026-12-26).

**Rule:** reuse comes before writing new code.

**Registry:** every upstream candidate is recorded in `contracts/upstream-registry.v1.json`. `borg.upstream` validates it and the tests check it. Each entry records:
- canonical URL
- detected licence and its source
- whether the licence has been verified
- GPL-3.0 compatibility decision
- upstream state
- pinned version
- integration path
- evidence
- linked issues

**Status ladder:** `discovered` → `evaluated` → `approved-for-simulation` → `integrated` → `bench-verified`, plus `rejected` (needs a reason). Each step needs more evidence:
- **`evaluated`:** a licence verified against the upstream licence file, a compatibility decision and a chosen integration path
- **`approved-for-simulation`:** additionally a pinned version and simulation evidence
- **`integrated`:** additionally CI evidence
- **`bench-verified`:** additionally bench evidence. Simulation never counts as bench evidence.

`may_integrate()` is the reuse gate. Code may use an upstream project only from `approved-for-simulation` on.

**Integration preference:**
1. existing package, API or CLI
2. plugin or library
3. isolated local service
4. fork, only with a justification and an upstream update plan

**Licence:** checked against LICENSING.md (GPL-3.0-or-later). Licence detection from the GitHub API is only a first hint. A process boundary is no blanket licence exemption.

**Licence expression (from `evaluated` on):** the verified licence must be a flat SPDX expression: licence ids joined by `AND`/`OR`, each optionally `WITH` an exception, no parentheses. GNU ids (GPL, LGPL, AGPL) must end in `-only` or `-or-later`; the bare or `+` forms leave open whether "or later" applies and are refused. The decision `compatible` is refused when every `OR` alternative contains `GPL-1.0-only` or `GPL-2.0-only`; such an entry can at most be `process-boundary-only`. This list is deliberately short, and every other licence stays a decision per entry.

**Fetching:** discovery uses metadata APIs only, and upstream code is not downloaded or executed as part of discovery. PoC tests may run upstream programs from the distribution's package archive (e.g. `libhamlib-utils`) on the hosted CI runner only. That runner has no hardware attached, the programs listen on loopback only, and nothing is installed on the shared host. Untrusted PR code still never runs on networked or hardware-attached runners (AGENTS.md).

**Safety:** upstream software with its own PTT, CAT or VOX must never bypass the local guard (#5). All gates in docs/RELEASE_GATES.md stay as they are.
