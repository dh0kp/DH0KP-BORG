# BORG COMMAND DECK (#49), first increment

The COMMAND DECK is the private, browser-based station UI. It is a client of the core (#2): it reads the core API and shows what the core knows. Architecture and candidate stack: [ADR-0006](adr/0006-command-deck-ui-architecture.md) (proposed, no framework chosen yet).

**Difference from #25.** #25 is the public website on GitHub Pages, with living documentation and a public content gate. The COMMAND DECK is private and runs only from the local core on loopback. It is never published through GitHub Pages and never shows station-private data in the public repo.

## This increment
A dependency-free, **read-only** prototype in `src/borg/core/ui/`:
- `index.html`
- `deck.css`
- `deck.js`

It needs no npm, no build step, no external fonts and no CDN.

| View (key) | Source | Shows |
|------------|--------|-------|
| NODES / SYSTEM (`1`) | `GET /v0/snapshot` every 2 s | modules with role and health (`OK`/`STALE`/`UNKNOWN`), capabilities with safety class, status, guard status and availability, and problems |
| RELEASE GATES (`2`) | `GET /v0/gates` every 10 s | every mode × purpose gate with its register status and the fail-closed `check()` result and reason (#17). As of today all gates are closed. |
| ASSIMILATION (`3`) | `GET /v0/upstream` every 30 s | the #46 registry entries in compact form: status, detected licence, verified flag, GPL-3.0 decision, integration path, evidence kinds, reuse gate (`may_integrate`) and issues |

The header always shows:
- the link state (`LIVE` / `STALE` / `DISCONNECTED` / `CONNECTING`)
- the time of the last successful fetch
- the core state (`OK` / `DEGRADED (n)`)
- the gate summary
- a permanent "READ-ONLY PROTOTYPE, NO TX / PTT / ROTOR AUTHORITY" line

Each view also shows a feed line with its endpoint and data quality.

### Core API additions
Both endpoints are read-only and loopback-only. They are built from repository files, without the registry lock.

| Path | Response |
|------|----------|
| `GET /v0/gates` | `borg.core.gates-view` 0.1: `register_valid`, `problems`, `all_closed`, and `gates[]` with `{mode, purpose, status, open, reason}`. A missing or invalid register makes every gate closed. |
| `GET /v0/upstream` | `borg.core.upstream-view` 0.1: `generated`, `problems`, and `entries[]` with `{id, name, area, issues, status, canonical_url, license, license_verified, gpl3_compatible, integration, pinned_version, evidence, may_integrate}`. An unreadable registry gives 503. |
| `GET /ui/`, `/ui/index.html`, `/ui/deck.css`, `/ui/deck.js` | The prototype files. Every other `/ui…` path gives 404. |

## Security rules
- **Whitelist only:** exactly four URL paths map to three fixed files in the package directory. No part of the URL ever becomes a file-system path, so `/ui/../http.py`, `/ui/%2e%2e/…` and similar paths give 404 (tested).
- **Headers on every response:**
  - `Content-Security-Policy: default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'`
  - `X-Content-Type-Options: nosniff`
  - `Referrer-Policy: no-referrer`
  - `Cache-Control: no-store`
- **Existing core rules still apply** (docs/CORE.md):
  - binds to loopback only
  - a non-loopback `Host` header gives 421 (DNS rebinding), also for `/ui/`
  - only GET is allowed, every other method gives 405
  - registry responses are built under the lock and sent after it
- **No controls that trigger anything:** the page has no PTT, rotor, tuner, gate or flash controls, and no forms. Its only buttons are the three view tabs.
- **Data is inserted via `textContent`/DOM only.** Tests check that `deck.js` has no `innerHTML`, `eval`, `new Function`, `document.write` or URLs to other hosts, and that it only fetches the three endpoints, with GET.
- **Stale data is withheld:** a failed fetch (error, HTTP status or 4 s timeout) shows `DISCONNECTED` with the time of the last success. A feed without a success for 3 intervals shows `STALE`. In both cases its values are removed, so old values are never shown as current.

## Accessibility and visual identity
- **Look:** a dark HF-lab / mission-control look with high information density.
- **Fonts:** system fonts only (system UI and monospace for values).
- **Colour:** one sparing amber accent. No franchise assets, no generic tile dashboard.
- **Keyboard:**
  - Skip link to the content
  - Tab order: header, then tabs, then the active panel
  - `1`/`2`/`3` switch views
  - Arrow keys, Home and End move within the tab list
  - visible 2 px amber focus ring
- **Contrast** (computed WCAG ratios; AA needs ≥ 4.5:1 for text and ≥ 3:1 for the focus ring):

  | Element | Colour | on background `#0b0f14` | on panel `#121922` | on row `#18212c` |
  |---------|--------|------------------------:|-------------------:|-----------------:|
  | text | `#dce4ec` | 14.97 | 13.77 | 12.65 |
  | muted | `#93a3b3` | 7.44 | 6.84 | 6.29 |
  | accent / focus | `#f0a830` | 9.47 | 8.71 | 8.01 |
  | ok | `#4fca8f` | 9.31 | 8.57 | 7.87 |
  | stale | `#e8c14a` | 11.13 | 10.24 | 9.40 |
  | bad | `#ff7a70` | 7.57 | 6.96 | 6.40 |

  The `DISCONNECTED` banner uses `#ffd9d5` on `#3a1214` (12.64). No state is shown by colour alone: every state also has a text label.

## Start (development, foreground)
```sh
PYTHONPATH=src python3 -m borg.core --manifests contracts/examples
# prints: borg.core read-only API on http://127.0.0.1:<port>/health ...
# open http://127.0.0.1:<port>/ui/ in a browser on the same machine
```
Stop it with Ctrl-C. The nodes are simulated (`contracts/examples`). This is not a service installation; that belongs to #24 and needs an operator GO.

## Limits
- **Not a final stack:**
  - no docking, layouts, workspaces or presets yet
  - polling instead of WebSocket
  - no timestamps from the source; the client uses the time of the fetch
- **No auth:** access is loopback only. LAN, tailnet or TLS access needs #24 and a GO.
- **Not tested in a browser here:** there is no automated browser or E2E test, no visual regression test and no screen-reader check. The JavaScript is checked by static tests only, and not by a JS parser in CI.
- **No physical output:** nothing here is evidence of physical behaviour. All data comes from simulated nodes and repository files.

## Workspace roadmap (from #49)
Each workspace waits for its domain issue to mature, for a reuse/licence review (#46) and, for anything with actuators, for an accepted command/auth contract.

| Workspace | Depends on | Notes |
|-----------|-----------|-------|
| NODES / SYSTEM | #2, #4, #22, #23, #24 | **Read-only view done in this increment.** Still open: capability graph, firmware/version, network, diagnosis and audit. No unrequested flash or network actions. |
| RELEASE GATES (guard part) | #5, #17 | **Read-only view done in this increment.** Gates are changed only in the register. |
| ASSIMILATION | #46 | **Read-only view done in this increment.** The UI keeps no registry of its own. |
| RADIO | #6, #7, #10, #11 | VFO A/B, band/mode/filter, RX signal. Capability-based controls, simulated control only. |
| SPECTRUM / DSP | #9, #11, #15, #46 | FFT, waterfall, markers, IQ replay with synthetic fixtures. Canvas/WebGL per ADR-0006. |
| ANTENNA | #5, #8, #14 | Rotor set/actual, tuner/switch, SWR and interlocks. Mock actuators only. |
| DIGITAL | #9, #19, #20, #46 | Decoders, audio routing, packet/APRS, QSO suggestions. No automatic transmission. |
| LAB | #15, #39 | Scope, FFT, VNA, calibration. Signal generator in simulation only. |
| WORLD | #46 and a data-source/licence/privacy review | DX map, propagation, cluster, locator/great circle. No automatic rotor movement. |
| LOG | #31, #18 | #31 is the only source of truth. ADIF, contest. No unchecked QSO confirmation. |
| INTELLIGENCE | #19, #20, stable API/auth contracts | Assistance and analysis. Optional MCP as a separate read-only-first adapter. No AI TX authority. |
| Shell | ADR-0006 decision, #46 approvals | Docking, tabs, versioned layouts, presets, multi-window, layout reset, responsive fallback. Simulation marking always visible. |
