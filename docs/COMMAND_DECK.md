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
| CATALOG (`4`) | `GET /v0/deck/modules` every 30 s | every workspace of the roadmap below with its state (`AVAILABLE` / `PLANNED` / `OFFLINE`), version, route, sources, role and issues |
| RADIO (`5`) | `GET /v0/radio` every 2 s, `GET /v0/deck/workspaces/radio` every 30 s | rig state as reported (frequency, mode, passband, PTT, backend), the `hf-tx` gates, K1 clone-image info and every action, disabled with its reason. Stage A only, see [RADIO workspace](#radio-workspace-275-stage-a-only). |
| LOG (`6`) | `GET /v0/log` every 10 s, `GET /v0/deck/workspaces/log` every 30 s | the latest logbook entries (#31) with DXCC hint and mismatch flag, counts per band, mode, kind and DXCC check, and every action, disabled with its reason. Stage A only, see [LOG workspace](#log-workspace-275-stage-a-only). |
| SPECTRUM (`7`) | `GET /v0/spectrum` every 5 s, `GET /v0/deck/workspaces/spectrum` every 30 s | one power spectrum of a **simulation** source (synthetic tones or a recorded IQ file) as a static SVG trace, with centre, span, bin width, time and peak, and every action, disabled with its reason. Stage A only, see [SPECTRUM workspace](#spectrum-workspace-275-stage-a-only). |

A view can also be opened by its fragment: `ui/#nodes`, `ui/#gates`, `ui/#assimilation`, `ui/#catalog`, `ui/#radio`, `ui/#log`, `ui/#spectrum`.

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
| `GET /v0/deck/modules` | `borg.deck-modules` version 1, the module manifest (see below). |
| `GET /v0/radio` | `borg.core.radio-view` 0.1, the RADIO view (#275, see below). |
| `GET /v0/log?limit=&offset=` | `borg.core.log-view` 0.1, the LOG view (#275, see below). |
| `GET /v0/spectrum` | `borg.core.spectrum-view` 0.1, the SPECTRUM view (#275, see below). Any query parameter gives 400. |
| `GET /v0/deck/workspaces/radio`, `GET /v0/deck/workspaces/log`, `GET /v0/deck/workspaces/spectrum` | `borg.deck-workspace` version 1, the RADIO, LOG and SPECTRUM workspace descriptors (#275). Every other id gives 404. |
| `GET /ui/`, `/ui/index.html`, `/ui/deck.css`, `/ui/deck.js` | The prototype files. Every other `/ui…` path gives 404, also `/ui` without the slash. |

### Module manifest `GET /v0/deck/modules`
Integrator-neutral catalog for a portal (`src/borg/core/deck.py`):

```json
{"contract": "borg.deck-modules", "version": 1, "relative_to": "core-root", "read_only": true,
 "modules": [{"id": "nodes-system", "title": "NODES / SYSTEM", "state": "available",
              "route": "ui/#nodes", "version": "0.1", "health": "health",
              "sources": ["v0/snapshot"], "issues": [2, 4, 22, 23, 24], "role": null}, ...]}
```

- **One entry per row of the workspace roadmap** below, in the same order, with the same issues. A test compares both, so a new workspace is added to the roadmap and the manifest together.
- **`state`:**
  - `available`: a read-only view exists in this build (NODES / SYSTEM, RELEASE GATES, ASSIMILATION, RADIO, LOG, SPECTRUM / DSP).
  - `planned`: nothing of it is implemented yet. `route`, `version` and `health` are `null`, `sources` is empty.
  - `offline`: implemented, but its data source cannot be read right now. ASSIMILATION is offline when the upstream registry is unreadable (the same case where `/v0/upstream` gives 503). RADIO is offline when the core has no rig backend (`--rigctld-port` not given); `/v0/radio` then still answers with `UNKNOWN/RX`. LOG is offline when no logbook is configured (`--logbook` not given) or the file cannot be read; `/v0/log` then still answers with `available: false`. SPECTRUM / DSP is offline when no spectrum source is configured (neither `--spectrum-sim` nor `--spectrum-iq`) or the source gives no spectrum; `/v0/spectrum` then still answers with `available: false`. A missing gate register is not offline: the gates view then shows every gate closed.
- **`route`, `health`, `sources`** are relative references against the core root (`relative_to`), never with scheme, host, leading `/` or `..`. The core root is the manifest URL resolved with `../../`. `health` points to the core's `/health`, `sources` to the read-only API paths the view reads, including its workspace descriptor where one exists (RADIO: `v0/radio`, `v0/deck/workspaces/radio`; LOG: `v0/log`, `v0/deck/workspaces/log`; SPECTRUM / DSP: `v0/spectrum`, `v0/deck/workspaces/spectrum`). `version` is the version of the view contract it shows.
- **`role`** is `null` everywhere: the deck has no login yet and docs/IDENTITY.md (#51) maps no role to a deck module. When #51 is wired into the core, the needed role goes here.
- **`read_only: true`**: nothing in this build of the deck can trigger an action. A module entry is discovery information, not a permission.

## Behind a reverse proxy with a path prefix
The deck can be one entry of a shared local portal, for example at `https://<portal>/borg/deck/ui/`. The core stays a separate loopback service (#24). The proxy maps a prefix to the core root and strips it: `<prefix>/ui/` → `/ui/`, `<prefix>/v0/snapshot` → `/v0/snapshot`.

**Relative paths.** `index.html` loads `deck.css` and `deck.js` relative to itself. `deck.js` fetches `../v0/…` relative to the page, so under `<prefix>/ui/` every request stays under `<prefix>/`, and on direct access it resolves to `/v0/…` as before. The manifest uses relative references for the same reason. Nothing in the deck names a host, port or prefix.

**Required proxy configuration:**
- **Strip the prefix** and forward to the core root. The deck page is `<prefix>/ui/` (with the slash); `<prefix>/ui` gives 404.
- **Set the `Host` header to the core's loopback address**, i.e. `127.0.0.1:<core port>` (or `127.0.0.1`, `localhost`, `[::1]`, optionally with the core's port). A proxy that passes the portal's original `Host` through gets 421 for every path (tested). Proxies differ in their default here, so check this setting explicitly.
- **Forward only the deck routes,** all GET: `ui/`, `ui/index.html`, `ui/deck.css`, `ui/deck.js`, `health`, `v0/snapshot`, `v0/gates`, `v0/upstream`, `v0/deck/modules`, `v0/radio`, `v0/deck/workspaces/radio`, `v0/log`, `v0/deck/workspaces/log`, `v0/spectrum`, `v0/deck/workspaces/spectrum` (and `v0/capabilities` if wanted). Do not forward `v0/nodes/*`: those are node endpoints, not portal routes. The portal is no universal proxy or admin interface.
- **Pass the response headers through unchanged,** above all the CSP. `connect-src 'self'` then means the portal's own origin, which is where the relative requests go. `frame-ancestors 'none'` stays: the portal links to the deck, it does not embed it in a frame.
- **No CORS rules** are needed or wanted: the browser only talks to the portal origin.

**Host check and proxy.** The core's Host check is not relaxed and has no switch. With a proxy it protects the loopback port against DNS rebinding, as before. It cannot judge the portal's own name, because the proxy rewrites `Host`. Checking the portal name, TLS and access control are therefore the job of the proxy/portal until #24 and #51 provide authentication in the core. Without a proxy nothing changes.

**Tested (stage A, ADR-0016):** `tests/test_deck_portal.py` runs a small reference integrator (`http.server` + `http.client`, loopback only) that forwards `/borg/deck/` to the simulated core and strips the prefix. It checks that the page, `deck.css`, `deck.js` and every API path the deck reads (`snapshot`, `gates`, `upstream`, `deck/modules`, `radio`, `deck/workspaces/radio`, `log`, `deck/workspaces/log`, `spectrum`, `deck/workspaces/spectrum`) answer under the prefix, that every manifest reference resolves there, that direct access still works, that a passed-through `Host` gives 421, that write methods stay 405 and that a stopped core gives an error (502 from the proxy, `DISCONNECTED` in the deck), not old data. It is not a test of any specific proxy product and not evidence of LAN access.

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
- **No controls that trigger anything:** the page has no PTT, rotor, tuner, gate or flash controls, and no forms. Its only buttons are the seven view tabs. RADIO, LOG and SPECTRUM list their actions as text, never as controls.
- **Data is inserted via `textContent`/DOM only.** Tests check that `deck.js` has no `innerHTML`, `eval`, `new Function`, `document.write` or URLs to other hosts, and that it only fetches the ten endpoints, with GET, and only through the relative `API_BASE`.
- **Stale data is withheld:** a failed fetch (error, HTTP status or 4 s timeout) shows `DISCONNECTED` with the time of the last success. A feed without a success for 3 intervals shows `STALE`. In both cases its values are removed, so old values are never shown as current.

## Accessibility and visual identity
- **Look:** a dark HF-lab / mission-control look with high information density.
- **Fonts:** system fonts only (system UI and monospace for values).
- **Colour:** one sparing amber accent. No franchise assets, no generic tile dashboard.
- **Keyboard:**
  - Skip link to the content
  - Tab order: header, then tabs, then the active panel
  - `1` to `7` switch views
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

## RADIO workspace (#275, stage A only)
First slice of #275: a **read-only** RADIO view. #275 lists RADIO first; LOG and SPECTRUM followed (see below); the docking shell and the supervisor view are not built yet.

**Stage A only (ADR-0016):** tested against a fake rigctld on 127.0.0.1 and simulated nodes. Nothing here is bench evidence, and it was not run against a real rig or rigctld here.

**What it shows** (`GET /v0/radio`, `borg.core.radio-view` 0.1):
- `rig`: `frequency_hz`, `mode`, `passband_hz` and `ptt` (`rx`, `tx` or `unknown`) **as the backend reports them**.
- `display_state`: `RX`, `TX (reported)` or `UNKNOWN/RX`.
- `backend`: `{kind, status, error}`. `kind` is `rigctld` or `none`, `status` is `ok`, `none` or `error`, and `error` holds only the exception type, no detail.
- `gates`: the `hf-tx` gates of the register with the fail-closed `check()` result (docs/RELEASE_GATES.md), and `gate_summary`. An open gate (today `remote/hf-tx`) is shown as "OPEN (precondition only)".
- `k1_image`: always `available: false`. The core has no read-only API for K1 clone images yet (#6, #207, #252), so the view shows no image or diff.
- `actions`: `ptt`, `tune` and `clone-write`, each with `enabled: false` and its reason. For `ptt` the reason includes the gate summary.
- `read_only: true` and `tx_authority: false`, always.

**Fail safe:** No backend, a backend error or timeout, an unexpected reply, or a PTT state the rig cannot report (Hamlib `RPRT -11`) give `UNKNOWN/RX` with every rig value `null`. `UNKNOWN/RX` means the deck does not know the state and shows the station default, RX. It never means "released" and never "TX allowed". The page shows `UNKNOWN/RX` before the first answer, on every failed or stale fetch and for any `display_state` it does not know. TX authority is always shown as `NONE` and every action as `DISABLED`, whatever the data says.

**Backend:** `borg.core.radio_view.RigReader`, enabled with `--rigctld-port PORT`. It opens a new `RigctldClient` (docs/ADAPTERS.md) on 127.0.0.1 for each read, with `allow_tune=False` and 0.5 s per command, and sends only `f`, `m` and `t` (tested: nothing else reaches the fake daemon). Each poll of `/v0/radio` makes one such read, outside the registry lock.

**No write path:** the workspace has no TX, PTT, tune or clone-write control. The core still answers every method except GET with 405, also on `/v0/radio`. Tests check the served HTML, JS and CSS for POST, PUT, PATCH and DELETE, that the only fetch is a GET, that the only radio paths are `v0/radio` and its descriptor, and that the only click handlers are the view tabs.

**Workspace descriptor** (`GET /v0/deck/workspaces/radio`, `borg.deck-workspace` version 1, schema `contracts/deck-workspace.v1.schema.json`, validator `borg.core.deck.validate_workspace`). It is machine-readable layout and state, so LOG and SPECTRUM (below) use the same contract:
- `sources`: the read-only paths with contract, version and poll interval
- `layout`: `kind: "stack"` with panels, and each panel's fields as a JSON pointer into a source plus a format (`text`, `hz`, `table`, `object`)
- `fail_safe`: `{display_state: "UNKNOWN/RX", tx_authority: false}`
- `actions`: all `enabled: false`

The schema allows only stage `A`, `read_only: true`, `tx_authority: false` and disabled actions. A workspace with actuators needs a new contract version and the guard (#5). In the page, every element id is the panel id, a hyphen and the field id (tested against the descriptor). The page itself is still static HTML; it does not build its layout from the descriptor yet.

## LOG workspace (#275, stage A only)
Second slice of #275: a **read-only** LOG view of the station logbook (#31, docs/LOGBOOK.md). #31 stays the only source of truth; the deck keeps no log of its own.

**Stage A only (ADR-0016):** tested with temporary logbooks holding invented callsigns, on 127.0.0.1. Nothing here was run against the station's logbook.

**What it shows** (`GET /v0/log?limit=&offset=`, `borg.core.log-view` 0.1):
- `entries`: the latest entries, newest first (`start_utc`, then `id`, descending). `limit` is 1 to 200 (default 50), `offset` 0 or more (default 0); any other value or query parameter gives 400. `total` and `next_offset` (`null` on the last page) page through the rest.
- Per entry, only these fields: `id`, `kind`, `start_utc`, `call`, `band`, `mode`, `rx_mhz`, `tx_mhz`, `path`, `source`, `operator_confirmed`, `call_checked`, `qsl_rcvd` (booleans) and `dxcc`.
- `dxcc`: the stored hint of schema 2 (`entity`, `prefix`, `is_dxcc`, `adif_check`, `mismatch`, `cty_version`), or `null` when no hint is stored (schema 1, no CTY table, no callsign). `mismatch` is true when `adif_check` is `mismatch`: the file's `DXCC`/`COUNTRY` and the hint differ, have a look. It is a hint, not a verified country.
- `counts`: over the whole logbook, `band`, `mode` and `kind` as `[{value, count}]` (`unknown` for no band or mode), and `dxcc_check` over the stored hints (`none` for hints without ADIF `DXCC`/`COUNTRY`; empty for schema 1). This is the local operator view, like `stats`: small counts are not suppressed. It is **not** the aggregate export (ADR-0009) and not for publication.
- `actions`: `confirm-qso`, `correct` and `import-adif`, each with `enabled: false` and its reason.
- `read_only: true` and `tx_authority: false`, always; `available` and `display_state` (`AVAILABLE` or `UNAVAILABLE/RX`); `source` `{kind, status, error}` with a short fixed reason or the exception type only, never a path; `schema` (the logbook's `user_version`).

**Privacy:** the entry fields above are an allow-list. `owner_id` is never part of the view, and neither are operator names (`operator_confirmed_by`, `call_checked_by`), the own callsign, locators, reports, repeater ids, notes or the extra ADIF fields. The deck has no login yet (#51), so it shows every entry, as the local `list` command does; it is loopback-only like the rest of the core.

**Backend:** `borg.core.log_view.LogReader`, enabled with `--logbook PATH`. For each read it checks that the path is a regular file, opens it with a SQLite `mode=ro` URI (1 s busy timeout), reads and closes it again, outside the registry lock. It never creates, migrates or changes a file (tested: a missing path stays missing, an existing file keeps its bytes and gets no journal). Schemas 1 and 2 are read; a newer schema is refused.

**Fail safe:** no `--logbook`, a missing path, a directory, a file that is not SQLite, a schema newer than 2, an entry that does not load, or any other error give `available: false`, `display_state` `UNAVAILABLE/RX`, no entries and empty counts, never old or partial data. The page shows `UNAVAILABLE/RX` before the first answer and on every failed or stale fetch. `UNAVAILABLE/RX` names the station default: the LOG workspace has no TX path.

**No write path:** the page has no confirm, correct, import or export control. The core answers every method except GET with 405, also on `/v0/log` and `/v0/deck/workspaces/log`. Tests check the served HTML, JS and CSS for POST, PUT, PATCH and DELETE and that the only log paths are `v0/log` and its descriptor.

**Workspace descriptor:** `GET /v0/deck/workspaces/log` (`borg.deck-workspace` version 1), panels `log-status`, `log-entries`, `log-counts` and `log-actions`, `fail_safe` `{display_state: "UNAVAILABLE/RX", tx_authority: false}`. As for RADIO, every element id in the page is the panel id, a hyphen and the field id (tested).

## SPECTRUM workspace (#275, stage A only)
Third slice of #275: a **read-only** SPECTRUM view, one power spectrum per poll. There is no waterfall history, no marker and no IQ replay control yet.

**Source (what exists).** The core has **no live spectrum source**. The waterfall of the RX monitor (`tools/rx_monitor.py`) is drawn in the browser from the sound card and never reaches the core, and there is no SDR backend. The smallest real source in the repository is the recorded-IQ reader of #46 (`borg.iq.read_iq`, cu8/cs16/cf32). So the core has exactly two backends, both labelled `source: "simulation"`:
- `SyntheticSpectrum` (`--spectrum-sim`, `backend.kind` `synthetic`): deterministic test signal in memory, two tones exactly on bins at -20 dBFS (+bins/8) and -40 dBFS (-bins/4) in Gaussian noise (about -85 dBFS per bin at 1024 bins). Default rate 48000 Hz, centre 0 Hz (baseband).
- `IqFileSpectrum` (`--spectrum-iq PATH --spectrum-iq-format cs16 --spectrum-rate HZ [--spectrum-centre-hz HZ]`, `backend.kind` `iq-file`): the first 4 × bins samples of a recorded IQ file. The file carries no metadata, so rate and centre come from the options. It is read for each poll and never created or changed (tested). A replay of a recording is not the receiver now, so it counts as simulation.

`spectrum_view.SOURCES` is `("simulation",)`. A backend that reports any other source (also `live`) or none is refused as an error; the page also draws only a view whose `source` is `simulation` and labels it `SIMULATION (not live)`. The feed line's `LIVE` only means that the core answers.

**What it shows** (`GET /v0/spectrum`, `borg.core.spectrum-view` 0.1):
- `bins`: power per bin in dBFS (`unit`), lowest frequency first, DC in bin `bin_count / 2`. Hann window, 4 frames averaged, normalised so that a full-scale complex tone on a bin is 0 dBFS; floor -150 dBFS; one decimal.
- `bin_count`: a power of two from 64 to **4096** (`--spectrum-bins`, default 1024). Larger or other values are refused at start-up and by the view.
- `centre_hz`, `span_hz` (= sample rate), `bin_hz`, `start_hz`, and `timestamp`: the UTC time the spectrum was **computed**, not the time of a recording.
- `peak`: `{bin, hz, db, note}`, information only, not a tune target.
- `actions`: `tune-to-peak` (kind `tune`) and `record` (kind `write`), each `enabled: false` with its reason.
- `read_only: true` and `tx_authority: false`, always; `available`, `display_state` (`SIMULATION` or `UNAVAILABLE/RX`), `source` (`simulation` or `none`) and `backend` `{kind, status, error}` with a short fixed reason or the exception type only, never a path.

**Fail safe:** no source, a missing file or directory, a file shorter than one frame, non-finite samples, a rate, centre or bin count out of bounds, an unknown source label or any other error give `available: false`, `display_state` `UNAVAILABLE/RX`, `source` `none`, no bins, no frequencies and no peak. The page shows `UNAVAILABLE/RX` and an empty trace before the first answer and on every failed or stale fetch, and also when the answer has more than 4096 bins or non-numeric bins.

**Display:** a static inline SVG (`spectrum-plot-bins`, viewBox 1024 × 256), one polyline, 0 to -120 dBFS on the y axis with a line every 30 dB and the centre marked. `deck.js` sets only the polyline's `points` attribute; there are no new controls, no canvas and no click handler.

**No write path:** the core answers every method except GET with 405, also on `/v0/spectrum` and `/v0/deck/workspaces/spectrum`. Tests check the served HTML, JS and CSS for POST, PUT, PATCH and DELETE, that the only spectrum paths are `v0/spectrum` and its descriptor, and that the SPECTRUM view has no button, input, form, canvas or event attribute.

**Workspace descriptor:** `GET /v0/deck/workspaces/spectrum` (`borg.deck-workspace` version 1), panels `spectrum-status`, `spectrum-plot` and `spectrum-actions`, `fail_safe` `{display_state: "UNAVAILABLE/RX", tx_authority: false}`. The bins field uses format `table` (a list); the page draws it as the SVG trace. As for RADIO and LOG, every element id is the panel id, a hyphen and the field id (tested).

**Stage A only (ADR-0016):** tested with synthetic tones and temporary IQ files on 127.0.0.1. Nothing here comes from a receiver or SDR, and nothing here is a measurement.

## Start (development, foreground)
```sh
PYTHONPATH=src python3 -m borg.core --manifests contracts/examples [--rigctld-port 4532] [--logbook PATH] \
    [--spectrum-sim | --spectrum-iq FILE --spectrum-iq-format cs16 --spectrum-rate HZ] [--spectrum-bins 1024]
# prints: borg.core read-only API on http://127.0.0.1:<port>/health ...
# open http://127.0.0.1:<port>/ui/ in a browser on the same machine
```
Stop it with Ctrl-C. `--rigctld-port`, `--logbook` and the spectrum options are optional. `--spectrum-iq` opens the file read-only and never creates it. `--logbook` opens the file read-only and never creates it. `--rigctld-port` reads a rigctld that is already running on 127.0.0.1 and never starts one. The nodes are simulated (`contracts/examples`). This is not a service installation; that belongs to #24 and needs an operator GO.

## Limits
- **Not a final stack:**
  - no docking, layouts or presets yet; RADIO, LOG and SPECTRUM are the only workspaces with a descriptor
  - polling instead of WebSocket
  - no timestamps from the source; the client uses the time of the fetch
- **No auth:** the core is loopback only. LAN, tailnet or TLS access needs #24 and a GO. Putting the core behind a LAN portal makes its read-only data reachable from the LAN; that is a host change and needs the GO, and until #51 is wired in, access control is the portal's job.
- **Proxy only tested with the reference integrator** on loopback. No real portal, no LAN browser access and no specific proxy product is tested here. WebSocket and audio routes do not exist yet, so they are not tested behind the proxy either.
- **Not tested in a browser here:** there is no automated browser or E2E test, no visual regression test and no screen-reader check. The JavaScript is checked by static tests only, and not by a JS parser in CI.
- **No physical output:** nothing here is evidence of physical behaviour. All data comes from simulated nodes and repository files.

## Workspace roadmap (from #49)
Each workspace waits for its domain issue to mature, for a reuse/licence review (#46) and, for anything with actuators, for an accepted command/auth contract.

| Workspace | Depends on | Notes |
|-----------|-----------|-------|
| NODES / SYSTEM | #2, #4, #22, #23, #24 | **Read-only view done in this increment.** Still open: capability graph, firmware/version, network, diagnosis and audit. No unrequested flash or network actions. |
| RELEASE GATES (guard part) | #5, #17 | **Read-only view done in this increment.** Gates are changed only in the register. |
| ASSIMILATION | #46 | **Read-only view done in this increment.** The UI keeps no registry of its own. |
| RADIO | #6, #7, #10, #11 | **Read-only view done (#275, stage A):** rig state as reported, hf-tx gates, actions disabled. Still open: VFO A/B, band/filter, RX signal, K1 clone images and diffs, capability-based controls (simulated control only). |
| SPECTRUM / DSP | #9, #11, #15, #46 | **Read-only view done (#275, stage A):** one power spectrum of a simulation source (synthetic or recorded IQ file), static SVG, actions disabled. Still open: a live source, waterfall history, markers, IQ replay controls. Canvas/WebGL per ADR-0006. |
| ANTENNA | #5, #8, #14 | Rotor set/actual, tuner/switch, SWR and interlocks. Mock actuators only. |
| DIGITAL | #9, #19, #20, #46 | Decoders, audio routing, packet/APRS, QSO suggestions. No automatic transmission. |
| LAB | #15, #39 | Scope, FFT, VNA, calibration. Signal generator in simulation only. |
| WORLD | #46 and a data-source/licence/privacy review | DX map, propagation, cluster, locator/great circle. No automatic rotor movement. |
| LOG | #31, #18 | **Read-only view done (#275, stage A):** latest entries with DXCC hint and mismatch flag, counts per band and mode, actions disabled. #31 is the only source of truth. Still open: search, filters, ADIF and contest views. No unchecked QSO confirmation. |
| INTELLIGENCE | #19, #20, stable API/auth contracts | Assistance and analysis. Optional MCP as a separate read-only-first adapter. No AI TX authority. |
| Shell | ADR-0006 decision, #46 approvals | Docking, tabs, versioned layouts, presets, multi-window, layout reset, responsive fallback. Simulation marking always visible. |
