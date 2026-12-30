# Test strategy and issue workflow

## Test levels
| Level | Where | Hardware | Counts as |
|-------|-------|----------|-----------|
| L0 static | public CI | none | contract and document validity |
| L1 unit/simulation | public CI | none | `simulated` evidence |
| L2 contract-vs-simulator | public CI | none | `simulated` evidence for node/firmware interfaces |
| L3 bench | authorized local test setup only | allocated, identified board | `bench` evidence, if complete (see CONTRACTS.md E1) |

- Public CI stays hardware-free and never runs code from public PRs on networked or hardware-attached runners.
- L3 tests need explicit operator authorization, an exclusive board allocation and, for anything RF, a dummy load.
  They never run automatically. Transmission, PTT and actuator movement stay disabled unless specifically authorized.
- Tests must be reproducible: exact command, versions and, for L3, hardware revision, setup, measurements and log.

Run all automated tests:

```sh
python3 tools/public_gate.py   # public content and privacy gate, fail closed (docs/PUBLIC_GATE.md)
python3 -m unittest discover -s tests -v
python3 tools/validate_manifest.py contracts/examples/*.json
```

## Issue workflow
1. GitHub Issues are the work queue. Priority labels in titles: P0 bootstrap/safety, P1 MVP, P2 expansion, P3 research.
2. Claim an issue in a comment before starting. Then work in one small branch `<type>/<issue>-<slug>` per coherent change.
3. Each PR links its issue, lists test commands and results, separates simulation from bench evidence and states safety impact, documentation/website impact (#25) and remaining gaps.
4. Blocked work records the missing input, the owner and the next step (same fields as the manifest `blocker`), then moves on to another ready issue.
5. Physical acceptance is declared only with bench evidence. Otherwise the issue stays `status:merged-awaiting-evidence` (the status model and the status block are in AGENTS.md; `tools/issue_status.py` checks them).
6. Cross-module decisions go into an ADR under `docs/adr/`.
