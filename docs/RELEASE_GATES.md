# Regulatory release gates (#17)

Status: **`remote` / `hf-tx` released** by the operator on 2026-12-29 and **`assisted-attended` / `hf-tx` released** on 2027-01-02 (#17, decision comments linked in the register). Every other gate is closed. This register records operator decisions. It does not interpret law or contest rules.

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

## Gate matrix

One row for each gate in the register (#278). The matrix names the kind of each requirement (ADR-0016). It releases nothing: the state column only repeats the register and the operator decision that set it. `tests/test_gate_matrix.py` checks that each register gate has exactly one row, that there are no other rows, that the state matches the register and that the stage matches the rule above.

Legal requirements are named by norm, not interpreted. The norms come from the operator's guideline in #17. Where the matrix says that a norm applies to a mode, or that no norm is known, this is an **assumption** of the lane and not legal advice. The licensed operator decides.

| Gate | Stage | Legal requirement | Operator contract | Voluntary quality standard | Evidence needed | Owner | Current state |
|---|---|---|---|---|---|---|---|
| `manual-attended/hf-tx` | D | AFuG § 5 (licence, callsign); AFuV § 11 (identification), § 16 (technical and operating conditions) | single GO for each BORG-controlled transmission (#30); guard H1–H6 (docs/GUARD.md); RX at boot and disconnect | register change by PR with independent review; tests | operator decision with date in #17; checked configuration; guard evidence (#5) | operator | closed: register; [#17 status 31.12.2026](https://github.com/dh0kp/DH0KP-BORG/issues/17#issuecomment-8247969662). Operator-keyed monitor TX runs under ADR-0014 without this gate. |
| `manual-attended/contest-scoring` | E | none known for the scoring itself (assumption); the contact needs the `hf-tx` requirements | no fictitious QSOs, contest only in shadow mode (#18) | register change by PR with independent review; tests | operator decision; written answer or rules of the organiser (DARC general contest rules, IARU-R1 VHF+ rules, ARRL rule on automated contacts) | operator | closed: register; [#17 decision 29.12.2026](https://github.com/dh0kp/DH0KP-BORG/issues/17#issuecomment-8173361028) keeps every `contest-scoring` gate closed |
| `assisted-attended/hf-tx` | D | AFuG § 5; AFuV § 11, § 16 | single GO for each BORG-controlled transmission (#30): the QSO engine proposes, the operator approves, keying only through the guard (#19, #43); guard H1–H6 | register change by PR with independent review; tests | operator decision with date in #17; guard evidence (#5) | operator | released: [#17 decision 02.01.2027](https://github.com/dh0kp/DH0KP-BORG/issues/17#issuecomment-8297293386). Guard bench evidence H1–H6 (#5) is still open; the operator released the gate anyway, with the same guard already in live use under `remote/hf-tx`. |
| `assisted-attended/contest-scoring` | E | none known for the scoring itself (assumption); the contact needs the `hf-tx` requirements | no fictitious QSOs, shadow mode only (#18) | register change by PR with independent review; tests | operator decision; organiser rules or written answer (DARC, IARU-R1 VHF+, ARRL) | operator | closed: register; [#17 decision 29.12.2026](https://github.com/dh0kp/DH0KP-BORG/issues/17#issuecomment-8173361028) |
| `remote/hf-tx` | E | AFuG § 5; AFuV § 11, § 16; AFuV § 13a (remote operation; that it covers this mode is an assumption) | each press of the operator is its own GO (#30); Tailscale login check of the operator (#205, ADR-0014 amendment 2); watchdog 1 s, longest transmission 16 s up to firmware 0.6.7 and 185 s from 0.6.8 (ADR-0014 amendment 3, ADR-0019), release on disconnect; a network failure never keys | register change by PR with independent review; tests | operator decision with date and evidence in the register | operator | released: [#17 decision 29.12.2026](https://github.com/dh0kp/DH0KP-BORG/issues/17#issuecomment-8173361028), PR #205 |
| `remote/contest-scoring` | E | none known for the scoring itself (assumption); the contact needs the `remote/hf-tx` requirements | no fictitious QSOs, shadow mode only (#18) | register change by PR with independent review; tests | operator decision; organiser rules or written answer (DARC, IARU-R1 VHF+, ARRL) | operator | closed: register; [#17 decision 29.12.2026](https://github.com/dh0kp/DH0KP-BORG/issues/17#issuecomment-8173361028) |
| `unattended-automatic/hf-tx` | E | AFuG § 5; AFuV § 11, § 16; AFuV § 13 (automatic stations; that it covers this mode is an assumption) | single GO principle (#30) unchanged until a separate operator decision; guard (#5) | register change by PR with independent review; tests | operator decision; answer of the authority where the mode needs one (ADR-0016 decision 3); guard bench evidence (#5) | operator | closed: register; [#17 decision 29.12.2026](https://github.com/dh0kp/DH0KP-BORG/issues/17#issuecomment-8173361028) |
| `unattended-automatic/contest-scoring` | E | none known for the scoring itself (assumption); the contact needs the `unattended-automatic/hf-tx` requirements | no fictitious QSOs, shadow mode only (#18) | register change by PR with independent review; tests | operator decision; organiser rules or written answer (ARRL forbids automated scored contacts) | operator | closed: register; [#17 decision 29.12.2026](https://github.com/dh0kp/DH0KP-BORG/issues/17#issuecomment-8173361028) |
| `autonomous-ai/hf-tx` | E | AFuG § 5; AFuV § 11, § 16; no norm known for AI operation (assumption); whether AFuV § 13 applies is open | the licensed operator, not an AI or a script, decides on transmission (ADR-0016 decision 5); single GO (#30) | register change by PR with independent review; tests | operator decision; answer of the authority (real doubt, ADR-0016 decision 3); guard bench evidence (#5) | operator | closed: register; [#17 decision 29.12.2026](https://github.com/dh0kp/DH0KP-BORG/issues/17#issuecomment-8173361028) |
| `autonomous-ai/contest-scoring` | E | none known for the scoring itself (assumption); the contact needs the `autonomous-ai/hf-tx` requirements | no fictitious QSOs, shadow mode only (#18) | register change by PR with independent review; tests | operator decision; organiser rules or written answer (ARRL forbids automated scored contacts) | operator | closed: register; [#17 decision 29.12.2026](https://github.com/dh0kp/DH0KP-BORG/issues/17#issuecomment-8173361028) |

### RX processing decision points

Receive-side processing is not a gate in the register (#17, #20). Each point is decided separately. Points without a recorded operator decision are denied by default. The legal questions named in #17 (TDDDG and secrecy of telecommunications, § 201 StGB, GDPR, AFuG/AFuV) are open for every point; their applicability is not decided here.

- **Live processing (CW decoder, callsign candidates):** may run permanently in the monitor, receive only; a transmission is excluded. Operator decision of 31.12.2026, [#20 comment](https://github.com/dh0kp/DH0KP-BORG/issues/20#issuecomment-8248109167).
- **RAM buffer:** no decision recorded.
- **Metadata storage:** no decision recorded.
- **Audio recording:** no decision recorded; no persistent recording.
- **Transcript storage:** no decision recorded; no full transcripts.
- **Sharing, training, publication:** no decision recorded; no external transfer, no public raw data.
