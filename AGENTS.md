# DH0KP-BORG — development contract

## Work model
- GitHub Issues are the canonical work queue, not speculative status files. Check current issues, PRs and existing code before making changes.
- Use small, coherent branches/PRs tied to issue IDs. Avoid duplicate work. Document assumptions, dependencies, tests and remaining gaps.
- Priorities: P0 bootstrap/safety, P1 usable MVP, P2 expansion, P3 research. When blocked, record the exact missing input, owner and next step; continue with another ready issue.
- Maintain autonomous progress within authorized repository scope. Do not make external purchases, change infrastructure, flash connected hardware or transmit without specific authorization.
- Reuse established libraries and documented interfaces. Do not copy proprietary firmware, manuals, or internal project data into this public repo.
- Use ADRs for cross-module decisions, machine-readable capability descriptors, versioned interfaces and reproducible tests.
- Prioritize local fail-safe behavior; a network or server failure must not trigger transmission or motor movement. Default to RX/stop. Manual override, local watchdog, hardware inhibit and interlocks as relevant.
- Never confuse simulation/build success with physical validation. Provide exact hardware revision, test setup, measurements and logs before declaring physical acceptance. Mark awaiting bench evidence explicitly in issues. No fabricated results.
- Run automated tests and check CI; never execute untrusted public PR code on networked or hardware-attached runners. Do not expose credentials, station locations, private network details or third-party personal data.
- Prefer minimal implementation and verified interfaces over broad claims. Stop and flag assumptions that could damage hardware or create RF/mains risks.
- Amateur radio experimentation first (ADR-0016): name the stage of each step — A development/simulation, B bench with RF/PTT isolated, C measurement without free radiation, D supervised live operation with a valid TX release, E remote/automatic/AI/contest only with an open gate — and check what that stage really needs. Name each requirement as legal requirement, operator contract or voluntary quality standard. Closed gates never block stage A work. Nothing in ADR-0016 releases a gate or changes the single GO for each BORG-controlled transmission.

## Issue status (operator order 2026-12-27, #1)
- Every work package carries exactly one status label: `status:ready` (doable now), `status:in-progress` (claimed, no PR yet), `status:in-review` (open PR), `status:blocked` (concrete missing input), `status:merged-awaiting-evidence` (software merged, only bench or measurement evidence open), `status:accepted` (every criterion evidenced). Priority stays in the title (P0–P3). Collection and protocol issues carry `kind:tracking` and no status; they are never shown as done.
- `needs:operator-decision` only when a real operator decision is missing; decisions and measurements already recorded are not asked again.
- `blocked`, `merged-awaiting-evidence`, `accepted` and `needs:operator-decision` need a status block in the issue: a comment by the repository owner account that starts with `<!-- borg-status -->` and has the lines `Status:`, `Missing:`, `Evidence:` (issue, PR, comment or link), `Owner:` (lane, operator, lab or upstream), `Next:` (one checkable step) and, with a decision, `Question:`. The latest block counts; comments by others never do. `Missing:` is required in every block: `none` only for `accepted`, a real gap for `blocked` and `merged-awaiting-evidence`. Operator and lane both write as the owner account, so the check does not tell their blocks apart. A closed issue without a status label is not checked; closed issues with open criteria get a label by hand.
- The lane changes the label itself at claim, PR, review, merge, test and close. If evidence is missing, it gets it within its mandate or asks one minimal question, and goes on with other ready work.
- `python3 tools/issue_status.py` checks this (read only). Run it at lane start, at lane end and after each merge; fix every error it reports.
- `python3 tools/next_work.py` lists the `status:ready` packages without an open PR in priority order (read only; `--first` gives only the next number). After each merge, and while waiting on a review, the lane takes the first package that its mandate allows, without asking (operator 2027-01-02). It reads the issue first and skips one that needs hardware, a lab allocation or an operator GO.

