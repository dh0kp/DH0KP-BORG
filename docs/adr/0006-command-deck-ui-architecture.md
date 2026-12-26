# ADR-0006: COMMAND DECK UI architecture
Status: proposed (#49). This ADR lists candidates and criteria. It does **not** select a framework or library.

## Context
#49 asks for a private, browser-based station UI with instrument workspaces (radio, spectrum, antenna, digital, lab, world, log, nodes, assimilation, intelligence). The core (#2, ADR-0004) and the capability contracts (#1, ADR-0003) already exist. The UI must not add a new critical dependency for FIRST CONTACT, and the P0 issues #30/#31/#2/#5/#17/#24 keep priority.

## Decision (binding parts)
1. **The UI is a client of the core.** The UI keeps no second registry, policy, session store or logbook source of record:
   - capabilities and health come from `/v0/snapshot` and `/v0/capabilities`
   - gates come from the operator register via `/v0/gates` (#17)
   - upstream data comes from `/v0/upstream` (#46)
   - log data will come from #31

   The UI may cache values for display. It never decides on its own whether something is allowed.
2. **No authority in the browser.** Local fail-safe authority stays with the guard (#5) and the hardware interlocks. Any later command (PTT, rotor, tuner) goes through core contracts with session/lease/fencing, idempotency keys, timeouts and audit. A reconnect never replays an actuator command. None of this exists yet, so the first increment is strictly read-only.
3. **Separate channels.** Audio, IQ, commands and telemetry are logically separate streams with their own transport, rate limits and failure handling. Commands never share a queue with bulk data, so backpressure on IQ or audio cannot delay a STOP or drop a guard state.
4. **Explicit data quality.** Each value carries a source timestamp, or the client marks it with the time of the last successful fetch. Views show `LIVE`, `STALE` (too old) or `DISCONNECTED` (fetch failed). Stale or disconnected values are withheld or clearly marked, never shown as current. Telemetry for display may be downsampled. The downsampling factor is shown.
5. **Selection via the upstream registry.** Every third-party UI component is first recorded in `contracts/upstream-registry.v1.json` (ADR-0005). Before it may be used, it needs:
   - a licence verified against its LICENSE file
   - a GPL-3.0-or-later compatibility decision
   - a pinned version with a lockfile and integrity hashes
   - an SBOM
   - `may_integrate()` = true

   Until then only dependency-free code from this repository is used.
6. **Hardening.** The UI is served only from the loopback core, with a strict CSP (`default-src 'none'`, `self` only). It loads no CDN or external font. Data is inserted through `textContent`/DOM only. The UI is not published through GitHub Pages (#25 is the public site).

## Candidates (to be evaluated, not chosen)
Licence column: SPDX id as reported by `gh api repos/<owner>/<repo> --jq .license.spdx_id` on 2026-12-26. That is GitHub's detection only, **not verified** against the LICENSE file (ADR-0005). `NOASSERTION` means GitHub could not detect a licence, so it is still to be checked.

| Area | Candidate | Detected licence | Notes / open questions |
|------|-----------|------------------|------------------------|
| UI framework | React (`facebook/react`) | MIT | Large ecosystem. Needs a build step (bundler) and an npm supply chain. |
| UI framework | Preact (`preactjs/preact`) | MIT | Small, React-compatible API. Fewer dependencies. |
| UI framework | no framework (plain DOM, as in the prototype) | n/a (own code) | No supply chain. More of our own code for complex workspaces. |
| Language | TypeScript (`microsoft/TypeScript`) | Apache-2.0 | Compile step only, no runtime. Apache-2.0 is compatible with GPL-3.0, still to be confirmed per ADR-0005. |
| Docking/layout | Dockview (`mathuo/dockview`) | NOASSERTION, to be checked | Tabs, docking, popout windows. Check its licence file and its React coupling. |
| Docking/layout | Golden Layout (`golden-layout/golden-layout`) | MIT | Framework-independent. Check its maintenance activity (last push 2026-09-12). |
| Docking/layout | FlexLayout (`caplin/FlexLayout`) | MIT | React-based, JSON layout model. |
| Docking/layout | own minimal layout engine | n/a | Versioned JSON layouts, no dependency. Accessibility work is ours. |
| Waterfall/FFT | Canvas 2D / WebGL (browser APIs) | n/a (platform) | No library needed for a first version. WebGL only for high bin counts. Measure CPU/GPU load. |
| Telemetry | WebSocket (browser API, server via the Python stdlib or a vetted library) | n/a / to be checked | Needs auth, origin check and a backpressure policy. Polling is used until then. |
| Audio | WebRTC / Web Audio (browser APIs) | n/a (platform) | Separate from commands. Latency and jitter buffer as in docs/AUDIO.md. Not a PTT path. |
| Map | MapLibre GL JS (`maplibre/maplibre-gl-js`) | NOASSERTION, to be checked | Needs WebGL. Tiles and data sources need their own licence and privacy review. No station location in the repo. |

## Evaluation criteria (per candidate, recorded in the registry entry)
- **Licence:** SPDX verified from the LICENSE file, GPL-3.0-or-later compatibility, and the licences of transitive dependencies.
- **Size:** shipped bytes, minified and gzipped, measured on the pinned version.
- **Dependencies:** number of direct and transitive dependencies, and whether a build step is required.
- **Maintenance:** release cadence, open security advisories, number of maintainers, archived flag.
- **Offline:** works without network access after installation. No CDN and no telemetry.
- **Accessibility:** keyboard operation, focus management, ARIA roles, screen-reader behaviour of the docking UI.
- **Performance:** frame time and CPU for an FFT/waterfall at the target size on the reference host (#24). Measured, not assumed.
- **Supply-chain risk:** install scripts, provenance/signatures, lockfile with integrity hashes, SBOM, reproducible build.

## Consequences
- The first increment is a dependency-free, read-only prototype served by the core (`/ui/`, docs/COMMAND_DECK.md). It is a design and API probe, not the final stack.
- A later ADR (or an update of this one to `accepted`) names the chosen stack after the registry entries reach at least `approved-for-simulation`.
- Write paths (commands) need an accepted auth/session ADR first (#24, #5, #17).
