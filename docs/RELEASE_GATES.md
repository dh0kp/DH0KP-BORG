# Regulatory release gates (#17)

Status: **`remote` / `hf-tx` released** by the operator on 2026-12-29 (#17, decision comment linked in the register). Every other gate is closed. This register records operator decisions. It does not interpret law or contest rules.

- **Register:** `contracts/release-gates.v1.json`, one gate for each operating mode × purpose:
  - Modes: `manual-attended`, `assisted-attended`, `remote`, `unattended-automatic`, `autonomous-ai`
  - Purposes: `hf-tx` (transmitting at all) and `contest-scoring` (submitting contacts for scoring), kept separate as #17 requires.
- **Check:** `borg.release_gates.check(mode, purpose)` returns open only for a gate with all of these:
  - `"status": "released"`
  - `decided_by` (the operator)
  - `decided_on` (ISO date)
  - at least one `evidence` reference, e.g. the reference of a written answer from the authority or a contest organiser. The document itself stays outside this public repository.
- **Fail-closed:** A missing, unreadable or invalid register closes every gate, and so do unknown modes or purposes and incomplete entries. A `simulation` flag never opens a gate.
- **An open gate is only a precondition.** Keying still needs the local guard (docs/GUARD.md) with a local authorization. With the operator decision of 2026-12-26 for #30, every single transmission also needs its own GO.
- **Stages (ADR-0016):** the `hf-tx` gates of `manual-attended` and `assisted-attended` belong to stage D (supervised live operation), all `remote`, `unattended-automatic` and `autonomous-ai` gates and every `contest-scoring` gate to stage E. Stage D needs no general authority GO, but each BORG-controlled transmission still needs the operator's GO (#30); the operator-keyed monitor TX runs on that basis (ADR-0014) and no gate state changed for it. A closed stage D gate does not forbid transmissions keyed by the operator under ADR-0014; it closes BORG-initiated keying (assisted, automatic) in that mode. Stage A work is never blocked by a closed gate.
- **Changes to the register** go through a PR that links the operator's decision in #17.

Sources (references only, no interpretation): AfuV §§ 13, 16; general DARC contest rules; ARRL rule on automated contacts; IARU-R1 VHF+ contest rules. See the links in the register.
