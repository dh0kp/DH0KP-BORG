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
