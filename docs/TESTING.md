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

## Test run time
Lane and reviewer stop the full suite after 290 s (#302). It should stay under 180 s on the 2-core lane host,
and a single test under 8 s. Check before a PR that adds slow tests (note `uptime`, other runs share the cores):

```sh
python3 -B -I tools/test_timing.py                  # total, slowest tests and modules
python3 -B -I tools/test_timing.py --max-seconds 8  # exit 1 if one test takes longer
```

The limit is a guard for lanes, not a test in the suite: timing depends on host and load.
To keep tests fast without weakening them:
- Pauses, settle times and timeouts are parameters with the production value as default; tests pass 0 or a
  short value (`radio_clone` `settle`/`retry_s`, `rx_monitor.CLONE_SETTLE_S`/`CLONE_RETRY_S`, `VERIFY_PAUSE_S`).
- Test HTTP servers stop within their poll interval: `CoreServer.start(poll_interval_s=0.02)`,
  `serve_forever(poll_interval=0.02)`.
- Fixtures that only need content are built in memory (a SQLite logbook written with one backup, not one
  commit per entry); identical synthetic signals and decodes are cached with `functools.lru_cache`.

## Issue workflow
1. GitHub Issues are the work queue. Priority labels in titles: P0 bootstrap/safety, P1 MVP, P2 expansion, P3 research.
2. Claim an issue in a comment before starting. Then work in one small branch `<type>/<issue>-<slug>` per coherent change.
3. Each PR links its issue, lists test commands and results, separates simulation from bench evidence and states safety impact, documentation/website impact (#25) and remaining gaps.
4. Blocked work records the missing input, the owner and the next step (same fields as the manifest `blocker`), then moves on to another ready issue.
5. Physical acceptance is declared only with bench evidence. Otherwise the issue stays `status:merged-awaiting-evidence` (the status model and the status block are in AGENTS.md; `tools/issue_status.py` checks them).
6. Cross-module decisions go into an ADR under `docs/adr/`.
