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
| NODES / SYSTEM (`1`) | `GET /v0/snapshot` every 2 s, overview from `GET /v0/deck/modules` | at the top an **overview** of every module and function with its badge and a "what you see" line (see [Module catalog](#module-catalog-and-data-status)); then modules with role and health (`OK`/`STALE`/`UNKNOWN`), capabilities with safety class, status, guard status and availability, and problems |
| RELEASE GATES (`2`) | `GET /v0/gates` every 10 s | every mode × purpose gate with its register status and the fail-closed `check()` result and reason (#17). Released today: `remote/hf-tx` and `assisted-attended/hf-tx` (operator decisions in #17); every other gate is closed. |
| ASSIMILATION (`3`) | `GET /v0/upstream` every 30 s | the #46 registry entries in compact form: status, detected licence, verified flag, GPL-3.0 decision, integration path, evidence kinds, reuse gate (`may_integrate`) and issues |
| CATALOG (`4`) | `GET /v0/deck/modules` every 30 s | every workspace of the roadmap below with its data badge (`LIVE` / `SIMULATION` / `OFFLINE` / `PLANNED`, plus `STALE`), health, contract and version, what you see, what is missing, evidence, route and issues; then every existing function without a view of its own, with its status, the CLI command or document to use, what is missing and evidence |
| RADIO (`5`) | `GET /v0/radio` every 2 s, `GET /v0/deck/workspaces/radio` every 30 s | rig state as reported (frequency, mode, passband, PTT, backend), the `hf-tx` gates, K1 clone-image info and every action, disabled with its reason. Stage A only, see [RADIO workspace](#radio-workspace-275-stage-a-only). |
| LOG (`6`) | `GET /v0/log` every 10 s, `GET /v0/deck/workspaces/log` every 30 s | the latest logbook entries (#31) with DXCC hint and mismatch flag, counts per band, mode, kind and DXCC check, and every action, disabled with its reason. Stage A only, see [LOG workspace](#log-workspace-275-stage-a-only). |
| SPECTRUM (`7`) | `GET /v0/spectrum` every 5 s, `GET /v0/deck/workspaces/spectrum` every 30 s | one power spectrum of a **simulation** source (synthetic tones or a recorded IQ file) as a static SVG trace, with centre, span, bin width, time and peak, and every action, disabled with its reason. Stage A only, see [SPECTRUM workspace](#spectrum-workspace-275-stage-a-only). |
| ACADEMY (`8`) | `GET /v0/academy` every 30 s, `GET /v0/deck/workspaces/academy` every 30 s | the shipped training scenarios (#52) with emission, step counts, maximum points, what each trains and its reference run (demo score, or stale when the scenario changed), the number of invalid files, and every action, disabled with its reason. All **simulation**. Stage A only, see [ACADEMY workspace](#academy-workspace-52-stage-a-only). |
| IDENTITY (`9`) | `GET /v0/identity` every 10 s, `GET /v0/deck/workspaces/identity` every 30 s | the in-memory identity state (#51): every role with its number of users, the active leases (resource, kind, mode, pseudonymous holder, seconds to expiry, void flag) and the training sessions, and every action, disabled with its reason. Without an identity source (the command line passes none) it shows "no identity source configured (read-only, stage A)" and `UNAVAILABLE/RX`. Stage A only, see [IDENTITY workspace](#identity-workspace-275-stage-a-only). |

A view can also be opened by its fragment: `ui/#nodes`, `ui/#gates`, `ui/#assimilation`, `ui/#catalog`, `ui/#radio`, `ui/#log`, `ui/#spectrum`, `ui/#academy`, `ui/#identity`.

The header always shows:
- the **RX Monitor** link (a separate application, see [RX Monitor link](#rx-monitor-link---rx-monitor-url)) or "not configured"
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
| `GET /v0/deck/modules` | `borg.deck-modules` version 2, the module manifest and catalog (see below). |
| `GET /v0/radio` | `borg.core.radio-view` 0.1, the RADIO view (#275, see below). |
| `GET /v0/log?limit=&offset=&call=&band=&mode=&path=&since=&until=&country=` | `borg.core.log-view` 0.4, the LOG view with search and the recorded country (#275, see below). |
| `GET /v0/spectrum` | `borg.core.spectrum-view` 0.1, the SPECTRUM view (#275, see below). Any query parameter gives 400. |
| `GET /v0/academy` | `borg.core.academy-view` 0.2, the ACADEMY view (#52, see below). Any query parameter gives 400. |
| `GET /v0/identity` | `borg.core.identity-view` 0.1, the IDENTITY view (#51, docs/IDENTITY.md I10). Any query parameter gives 400. |
| `GET /v0/deck/workspaces/radio`, `GET /v0/deck/workspaces/log`, `GET /v0/deck/workspaces/spectrum`, `GET /v0/deck/workspaces/academy`, `GET /v0/deck/workspaces/identity` | `borg.deck-workspace` version 1, the RADIO, LOG, SPECTRUM (#275), ACADEMY (#52) and IDENTITY (#275) workspace descriptors. Every other id gives 404. |
| `GET /ui/`, `/ui/index.html`, `/ui/deck.css`, `/ui/deck.js` | The prototype files. Every other `/ui…` path gives 404, also `/ui` without the slash. |

### Module manifest `GET /v0/deck/modules`
Integrator-neutral catalog for a portal (`src/borg/core/deck.py`, schema [`contracts/deck-modules.v2.schema.json`](../contracts/deck-modules.v2.schema.json), validator `borg.core.deck.validate_manifest`):

```json
{"contract": "borg.deck-modules", "version": 2, "relative_to": "core-root", "read_only": true,
 "modules": [{"id": "radio", "title": "RADIO", "state": "offline", "route": "ui/#radio",
              "version": "0.1", "health": "health", "sources": ["v0/radio", "v0/deck/workspaces/radio"],
              "issues": [6, 7, 10, 11], "role": null,
              "data": "offline", "contract": "borg.core.radio-view", "health_state": "unavailable",
              "stale": false, "what": "UNKNOWN/RX: no rig backend configured",
              "missing": "rig backend: --rigctld-port with a rigctld on 127.0.0.1 and a connected rig",
              "evidence": [{"kind": "pr", "number": 297}]}, ...],
 "functions": [{"id": "rx-monitor", "title": "RX Monitor", "status": "external", ...}, ...],
 "rx_monitor": {"configured": false, "url": null, "note": "..."}}
```

**Version 2.** Every field of version 1 (`id`, `title`, `state`, `route`, `version`, `health`, `sources`, `issues`, `role`) keeps its name, value and meaning; version 2 only adds fields and the top-level `functions` and `rx_monitor`. A consumer of version 1 that ignores unknown keys only has to accept `version: 2`. The deck page accepts only version 2.

- **One entry in `modules` per row of the workspace roadmap** below, in the same order, with the same issues. A test compares both, so a new workspace is added to the roadmap and the manifest together.
- **`state`** (unchanged from version 1):
  - `available`: a read-only view exists in this build (NODES / SYSTEM, RELEASE GATES, ASSIMILATION, RADIO, LOG, SPECTRUM / DSP, IDENTITY).
  - `planned`: nothing of it is implemented yet. `route`, `version` and `health` are `null`, `sources` is empty.
  - `offline`: implemented, but its data source is not configured or cannot be read right now. ASSIMILATION is offline when the upstream registry is unreadable (the same case where `/v0/upstream` gives 503). RADIO is offline when the core has no rig backend (`--rigctld-port` not given); `/v0/radio` then still answers with `UNKNOWN/RX`. LOG is offline when no logbook is configured (`--logbook` not given) or the file cannot be read; `/v0/log` then still answers with `available: false`. SPECTRUM / DSP is offline when no spectrum source is configured (neither `--spectrum-sim` nor `--spectrum-iq`) or the source gives no spectrum; `/v0/spectrum` then still answers with `available: false`. IDENTITY is offline when no identity source is passed (`CoreServer(identity=…)`; the command line passes none) or it cannot be read; `/v0/identity` then still answers with `available: false`. A missing gate register is not offline: the gates view then shows every gate closed.
- **`route`, `health`, `sources`** are relative references against the core root (`relative_to`), never with scheme, host, leading `/` or `..`. The core root is the manifest URL resolved with `../../`. `health` points to the core's `/health`, `sources` to the read-only API paths the view reads, including its workspace descriptor where one exists (RADIO: `v0/radio`, `v0/deck/workspaces/radio`; LOG: `v0/log`, `v0/deck/workspaces/log`; SPECTRUM / DSP: `v0/spectrum`, `v0/deck/workspaces/spectrum`; IDENTITY: `v0/identity`, `v0/deck/workspaces/identity`). `version` is the version of the view contract it shows.
- **`role`** is `null` everywhere: the deck has no login yet and docs/IDENTITY.md (#51) maps no role to a deck module. When #51 is wired into the core, the needed role goes here.
- **`read_only: true`**: nothing in this build of the deck can trigger an action. A module entry is discovery information, not a permission.

## Module catalog and data status
The catalog answers one question for the operator: what does each part of BORG really show right now? (#49, "Visibility First".)

**`data`** (per module) is derived by the core for every request of `/v0/deck/modules`, from its running configuration and from the answer of the module's source at that moment. It is never hard-coded. Each request reads every source once, with the same read-only reads as the views (rigctld: `f`, `m`, `t` only; logbook: SQLite `mode=ro`; spectrum: one computation of the simulation source).

| Value | Meaning |
|-------|---------|
| `live` | real data, read now from its source |
| `simulation` | the source answered, but its data is simulated |
| `offline` | no source configured, or it did not answer |
| `planned` | nothing is implemented (exactly the modules with `state` `planned`) |

| Module | `live` when | `simulation` when | otherwise `offline` (with `missing`) |
|--------|-------------|-------------------|--------------------------------------|
| NODES / SYSTEM | at least one module that an **authenticated node** registered through `POST /v0/nodes/register` (`--node-keys`) has a current heartbeat | only modules registered inside the core (the simulated nodes of `--manifests`) have a current heartbeat | no module has a current heartbeat |
| RELEASE GATES | the register (`contracts/release-gates.v1.json`) loads and is valid | never | register missing or invalid (the view then shows every gate closed) |
| ASSIMILATION | the upstream registry is readable | never | registry unreadable |
| RADIO | a `rigctld` backend (`--rigctld-port`) **answered** `f`, `m` and `t` for this request | never | no backend, or it did not answer (refused, timeout, error reply) |
| LOG | the logbook (`--logbook`) can be read | never | no logbook, or it cannot be read |
| SPECTRUM / DSP | never: the core has no live spectrum source | `--spectrum-sim` or `--spectrum-iq` gives a spectrum | no source, or it gives no spectrum |
| IDENTITY | never: the identity layer is in memory only | an `IdentitySource` is passed and the view is available | no source (the command line passes none), or it cannot be read (e.g. clock behind the lease table) |

`live` for RELEASE GATES and ASSIMILATION means the real repository files as read now; it says nothing about the station. An implemented module without an observation is `offline`; `validate_manifest` refuses `live` for a module whose `state` is `offline` and `live` without a `health_state` of `ok` or `degraded`. Tests check every row of this table against a running core on 127.0.0.1, with a fake rigctld, temporary logbooks and IQ files and a signed test node.

**Further fields per module:**
- `contract`: the view contract (`borg.core.registry-snapshot`, `borg.core.gates-view`, `borg.core.upstream-view`, `borg.core.radio-view`, `borg.core.log-view`, `borg.core.spectrum-view`, `borg.core.identity-view`); `null` when planned. Its version is `version`.
- `health_state`: `ok`, `degraded` (the source answered but reports problems, e.g. registry problems or an invalid gate register), `unavailable` (no answer), `null` when planned.
- `stale`: `true` when the source answered but reports old data (NODES / SYSTEM: a heartbeat is overdue).
- `what`: one short "what you see" line with concrete numbers where there are any (modules, gates, entries, bins).
- `missing`: the missing hardware, configuration or input, or `null` when nothing is missing for the current data. Required for `offline` and `planned`.
- `evidence`: the PRs (or, for planned workspaces, the issue) that hold the tests, as `{kind: "pr"|"issue", number}`.

**Badges in the deck.** `LIVE`, `SIMULATION`, `OFFLINE` and `PLANNED` come from `data`. `STALE` replaces `LIVE` or `SIMULATION` when the manifest says `stale` or the deck's own feed of one of the module's `sources` has had no success for 3 intervals; when that feed is disconnected the badge is `OFFLINE (feed disconnected)`. Any other value is shown as `OFFLINE`, never `LIVE`. When the catalog feed itself is stale or disconnected, the catalog and the overview are emptied, as for every feed.

**Functions without their own view** (`functions`). Existing functions the operator uses outside the deck. Each has a `status`, a `kind` (`application`, `cli`, `library`, `data`, `design`), a "what it does" line, `pointers` (`cli` command, `doc` path in the repository, `view` route, or the RX Monitor `link`), `missing`, `evidence`, `issues`, `view` (the module that shows its data, if any) and `link`. The deck reads none of them, so none is ever `live`:

| `status` | Badge | Meaning |
|----------|-------|---------|
| `external` | `EXTERNAL` | a separate application the deck only links to |
| `tool` | `TOOL (no view)` | a CLI, library or data file used outside the deck |
| `simulation` | `SIMULATION` | works only on simulated data |
| `planned` | `PLANNED` | design or plan only, nothing built |

| Function | `status` | Pointer | Missing (today) |
|----------|----------|---------|-----------------|
| RX Monitor (#20, #6, #23) | `external` | `tools/rx_monitor.py`, docs/AUDIO.md, the link | `--rx-monitor-url` when not given |
| K1 clone (#6, #207, #252) | `tool` | RX Monitor clone panel, `tools/radio_image.py`, docs/UPSTREAM.md, docs/radio/CLONE_TRACE.md | bench evidence on the real radio; `missing` also names the image list of the RADIO view: `--radio-images DIR` not configured, the directory cannot be read, or how many images RADIO lists. The status stays `tool` |
| Logbook CLI (#31) | `tool` | `python3 -m borg.logbook`, docs/LOGBOOK.md; data in LOG | none |
| Academy scenarios (#52) | `simulation` | ACADEMY (`ui/#academy`), docs/ACADEMY.md | a supervisor console (#52) and trainee sessions with a login (#51); `missing` also names the ACADEMY view: how many scenarios it lists and how many files are invalid, or that the scenario directory cannot be read. The status stays `simulation` |
| RF meter design (#191) | `planned` | docs/RF_METER_DESIGN.md, docs/RF_METER.md | hardware; stage B/C measurements |
| Node profiles (#276) | `tool` | `tools/check_node_profile.py`, docs/NODE_PROFILES.md | firmware and an MQTT broker; bench wiring |
| Identity layer (#51), id `identity-layer` | `simulation` | IDENTITY (`ui/#identity`), docs/IDENTITY.md; data in IDENTITY | a persistent identity source for the core and a deck login |
| Upstream registry (#46) | `tool` | ASSIMILATION (`ui/#assimilation`), docs/UPSTREAM.md | none |
| Radio watch ledger and alerts (#252), id `radio-watch` | `tool` | docs/radio/WATCH_LEDGER.md, docs/radio/LOCAL_ALERTS.md | a receiver feed of spans and activity; the bench test window of #252 |
| Repeater identification (#20), id `repeater-ident` | `tool` | docs/CW_RX.md, docs/FIRST_CONTACT_RX.md | a real repeater id with the state observed on K1 recordings; a comparison with Fldigi |

### RX Monitor link (`--rx-monitor-url`)
The RX Monitor (`tools/rx_monitor.py`) is its own application with its own authorisation (#20, #6, #23). The deck does not embed, proxy, check or play it: it shows its address as a plain link in the header (`target="_blank"`, `rel="noopener noreferrer"`) and in the catalog.

- `--rx-monitor-url URL` (optional) sets the link. Only an absolute `http` or `https` URL with a host is accepted: no credentials (`user:pass@` or `user@`), no spaces, control, non-ASCII or unsafe characters (`"`, `<`, `>`, `\`, `{`, `}`, `|`, `^` and the backtick), a valid port, at most 2048 characters. Any other value stops the start with exit code 2; `CoreServer` raises `ValueError`.
- The manifest carries it as `rx_monitor` `{configured, url, note}` and as the `link` of the `rx-monitor` function. The page checks it again (`http:`/`https:` only, no credentials) before it sets `href`.
- Without the flag the header shows **not configured** and the function lists `--rx-monitor-url not configured` as missing.
- The core never connects to the URL (tested with a listening loopback socket). Nothing in the repository names a host, address or tailnet name for it: the operator passes it at start-up.

## Operator access
- The deck is **loopback only**: the core binds to 127.0.0.1 and refuses a non-loopback `Host` header. There is no LAN listener, no TLS and no login in the core.
- The operator reaches it through the **shared local portal** (JAR-JAR, #34) with its prefix proxy, configured as in [Behind a reverse proxy with a path prefix](#behind-a-reverse-proxy-with-a-path-prefix). The portal provides TLS, access control and the single address.
- **There is no new portal** and no second web stack: this repository delivers the deck and its manifest only. The RX Monitor stays a separate entry with its own authorisation; the portal must not route TX, PTT or any write path through the read-only deck routes.
- Deployment, the portal configuration and any host or firewall change are not part of this repository and need their own operator GO.

## Behind a reverse proxy with a path prefix
The deck can be one entry of a shared local portal, for example at `https://<portal>/borg/deck/ui/`. The core stays a separate loopback service (#24). The proxy maps a prefix to the core root and strips it: `<prefix>/ui/` → `/ui/`, `<prefix>/v0/snapshot` → `/v0/snapshot`.

**Relative paths.** `index.html` loads `deck.css` and `deck.js` relative to itself. `deck.js` fetches `../v0/…` relative to the page, so under `<prefix>/ui/` every request stays under `<prefix>/`, and on direct access it resolves to `/v0/…` as before. The manifest uses relative references for the same reason. Nothing in the deck names a host, port or prefix.

**Required proxy configuration:**
- **Strip the prefix** and forward to the core root. The deck page is `<prefix>/ui/` (with the slash); `<prefix>/ui` gives 404.
- **Set the `Host` header to the core's loopback address**, i.e. `127.0.0.1:<core port>` (or `127.0.0.1`, `localhost`, `[::1]`, optionally with the core's port). A proxy that passes the portal's original `Host` through gets 421 for every path (tested). Proxies differ in their default here, so check this setting explicitly.
- **The RX Monitor is not a deck route:** the deck only links to the address given with `--rx-monitor-url`; the portal publishes the RX Monitor as its own entry, never through the deck prefix.
- **Forward only the deck routes,** all GET: `ui/`, `ui/index.html`, `ui/deck.css`, `ui/deck.js`, `health`, `v0/snapshot`, `v0/gates`, `v0/upstream`, `v0/deck/modules`, `v0/radio`, `v0/deck/workspaces/radio`, `v0/log`, `v0/deck/workspaces/log`, `v0/spectrum`, `v0/deck/workspaces/spectrum`, `v0/academy`, `v0/deck/workspaces/academy`, `v0/identity`, `v0/deck/workspaces/identity` (and `v0/capabilities` if wanted). Do not forward `v0/nodes/*`: those are node endpoints, not portal routes. The portal is no universal proxy or admin interface.
- **Pass the response headers through unchanged,** above all the CSP. `connect-src 'self'` then means the portal's own origin, which is where the relative requests go. `frame-ancestors 'none'` stays: the portal links to the deck, it does not embed it in a frame.
- **No CORS rules** are needed or wanted: the browser only talks to the portal origin.

**Host check and proxy.** The core's Host check is not relaxed for arbitrary names. One switch exists: `--allow-host NAME[:PORT]` (see below). With a proxy it protects the loopback port against DNS rebinding, as before. It cannot judge the portal's own name, because the proxy rewrites `Host`. Checking the portal name, TLS and access control are therefore the job of the proxy/portal until #24 and #51 provide authentication in the core. Without a proxy nothing changes.

**One forwarded name (`--allow-host`, #24).** Some local front ends cannot rewrite `Host`; a tailnet HTTPS front end, for example, forwards its own name to `http://127.0.0.1:<core port>`. For that case the operator starts the core with `--allow-host NAME` (or `NAME:PORT` when the front end listens on a non-default port). Then:

- exactly that one name is accepted (case-insensitive, port must match as configured), for **GET only**; every other foreign `Host` still gets 421;
- write methods stay 405, and node POSTs still need a loopback `Host`;
- the core still binds loopback only; it opens no LAN or tailnet listener itself;
- the name must be a DNS name with at least two labels, not an IP literal, wildcard or loopback name; a bad value stops the start (exit 2);
- the name is passed at start-up and never written into the repository.

Whoever can reach the front end can read the deck's read-only data, because the core has no login yet (#51). Access control is therefore the front end's job: a tailnet-only front end limits it to the operator's own devices. Setting up the front end and adding the switch to the service are host changes and need the operator (#24). Tested only on loopback with invented `.test` names (`tests/test_core_allow_host.py`); this is not evidence of browser access through a real front end.

**Tested (stage A, ADR-0016):** `tests/test_deck_portal.py` runs a small reference integrator (`http.server` + `http.client`, loopback only) that forwards `/borg/deck/` to the simulated core and strips the prefix. It checks that the page, `deck.css`, `deck.js` and every API path the deck reads (`snapshot`, `gates`, `upstream`, `deck/modules`, `radio`, `deck/workspaces/radio`, `log`, `deck/workspaces/log`, `spectrum`, `deck/workspaces/spectrum`, `academy`, `deck/workspaces/academy`, `identity`, `deck/workspaces/identity`) answer under the prefix, that every manifest reference resolves there, that direct access still works, that a passed-through `Host` gives 421, that write methods stay 405 and that a stopped core gives an error (502 from the proxy, `DISCONNECTED` in the deck), not old data. It is not a test of any specific proxy product and not evidence of LAN access.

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
- **No controls that trigger anything:** the page has no PTT, rotor, tuner, gate or flash controls, and no forms. Its only buttons are the nine view tabs; its only links are the skip link and the RX Monitor link (an external address from the manifest, not a control). RADIO, LOG, SPECTRUM, ACADEMY and IDENTITY list their actions as text, never as controls.
- **Data is inserted via `textContent`/DOM only.** Tests check that `deck.js` has no `innerHTML`, `eval`, `new Function`, `document.write` or URLs to other hosts, and that it only fetches the fourteen endpoints, with GET, and only through the relative `API_BASE`.
- **Stale data is withheld:** a failed fetch (error, HTTP status or 4 s timeout) shows `DISCONNECTED` with the time of the last success. A feed without a success for 3 intervals shows `STALE`. In both cases its values are removed, so old values are never shown as current.

## Accessibility and visual identity
- **Look:** a dark HF-lab / mission-control look with high information density.
- **Fonts:** system fonts only (system UI and monospace for values).
- **Colour:** one sparing amber accent. No franchise assets, no generic tile dashboard.
- **Keyboard:**
  - Skip link to the content
  - Tab order: header, then tabs, then the active panel
  - `1` to `8` switch views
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
- `gates`: the `hf-tx` gates of the register with the fail-closed `check()` result (docs/RELEASE_GATES.md), and `gate_summary`. An open gate (today `remote/hf-tx` and `assisted-attended/hf-tx`) is shown as "OPEN (precondition only)".
- `k1_image`: the read-only list of saved K1 clone images (`borg.core.k1_images`, #6, #207, #252), see below. Without `--radio-images DIR` it is `available: false`, as before. It never changes `backend`, `rig`, `display_state` or the data status of the RADIO module, which come from the rig backend only.
- `actions`: `ptt`, `tune` and `clone-write`, each with `enabled: false` and its reason. For `ptt` the reason includes the gate summary.
- `read_only: true` and `tx_authority: false`, always.

**Fail safe:** No backend, a backend error or timeout, an unexpected reply, or a PTT state the rig cannot report (Hamlib `RPRT -11`) give `UNKNOWN/RX` with every rig value `null`. `UNKNOWN/RX` means the deck does not know the state and shows the station default, RX. It never means "released" and never "TX allowed". The page shows `UNKNOWN/RX` before the first answer, on every failed or stale fetch and for any `display_state` it does not know. TX authority is always shown as `NONE` and every action as `DISABLED`, whatever the data says.

**Backend:** `borg.core.radio_view.RigReader`, enabled with `--rigctld-port PORT`. It opens a new `RigctldClient` (docs/ADAPTERS.md) on 127.0.0.1 for each read, with `allow_tune=False` and 0.5 s per command, and sends only `f`, `m` and `t` (tested: nothing else reaches the fake daemon). Each poll of `/v0/radio` makes one such read, outside the registry lock.

**K1 clone images** (`--radio-images DIR`, the directory where the RX Monitor saves images with `radio_clone.save_image`):
- `images`: at most the 20 newest images (`limit: 20`), newest first, each with `name`, `size`, `time_utc` (from the name), `sha256` (computed from the file), `sha8_matches_name` and `same_as_other` (the sha256 equals that of another listed image: the "verify equals original" check after an upload, #6). No image bytes and no diff.
- Only names that fullmatch `radio_clone.IMAGE_NAME` (the pattern the RX Monitor uses too) are considered. Only regular files are read: no symlinks (each file is opened with `O_NOFOLLOW` relative to the directory and checked with `fstat`), at most `radio_clone.IMAGE_SIZE + 1` bytes each. A matching entry that is no regular file, is not exactly `IMAGE_SIZE` bytes, has an impossible time or cannot be read is skipped and counted in `skipped`.
- `source`: `{kind, status, error}`; `kind` is `image-dir` or `none`, `status` is `ok`, `none` or `error`, and `error` holds only the exception type. A missing or unreadable directory, or a symlink in its place, gives `available: false`. Neither the view nor an error contains the path.
- The directory is opened read-only (`O_RDONLY | O_DIRECTORY | O_NOFOLLOW`) for each read and never created or changed.
- **Private data:** the images directory holds the memory of a real radio. Never commit it or copy it into the repository; the deck shows only names, sizes, times and sha256 values.
- Stage A only: tested with invented image files of random bytes in a temporary directory, not with images of a real radio.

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

**What it shows** (`GET /v0/log?limit=&offset=`, `borg.core.log-view` 0.4; 0.3 adds `country` to each entry and to the counts, 0.4 adds `dxcc_coverage`):
- `entries`: the latest entries, newest first (`start_utc`, then `id`, descending). `limit` is 1 to 200 (default 50), `offset` 0 or more (default 0); any other value or query parameter gives 400. `total` and `next_offset` (`null` on the last page) page through the rest.
- **Search (0.2):** the criteria of the logbook CLI (`borg.logbook.search`, docs/LOGBOOK.md):
  - `call`: exact, or with `*` and `?`
  - `band`: an ADIF band or `unknown`
  - `mode`: case-insensitive, `unknown` for no mode
  - `path`: `direct`, `repeater`, `network-linked` or `unknown`
  - `since` and `until`: `YYYY-MM-DD` (00:00 UTC) or ISO 8601 with an offset, on the start time, with `until` excluded
  - `country` (0.3): an ISO code of the country catalog or `none`, on the country the operator recorded

  All given criteria must hold. An empty value is no criterion. A value is 1 to 64 printable ASCII characters. A bad value, an unknown parameter, or `until` not after `since` gives 400.
  - `total` and `next_offset` then count the matching entries, and `logbook_total` the whole logbook.
  - `filter` echoes the applied criteria, normalized, or is `null` without criteria.
  - `counts` stay over the whole logbook.
  - A search only selects: it reads the same `mode=ro` connection and never changes an entry.
- Per entry, only these fields: `id`, `kind`, `start_utc`, `call`, `band`, `mode`, `rx_mhz`, `tx_mhz`, `path`, `source`, `operator_confirmed`, `call_checked`, `qsl_rcvd` (booleans), `country` (the ISO code the operator recorded, or null; #31) and `dxcc`.
- `dxcc`: the stored hint of schema 2 (`entity`, `prefix`, `is_dxcc`, `adif_check`, `mismatch`, `cty_version`), or `null` when no hint is stored (schema 1, no CTY table, no callsign). `mismatch` is true when `adif_check` is `mismatch`: the file's `DXCC`/`COUNTRY` and the hint differ, have a look. It is a hint, not a verified country.
- `counts`: over the whole logbook, `band`, `mode` and `kind` as `[{value, count}]` (`unknown` for no band or mode), `country` (the recorded country, `none` where there is none; never derived from the prefix), and `dxcc_check` over the stored hints (`none` for hints without ADIF `DXCC`/`COUNTRY`; empty for schema 1). This is the local operator view, like `stats`: small counts are not suppressed. It is **not** the aggregate export (ADR-0009) and not for publication.
- `dxcc_coverage` (0.4): over the whole logbook, from the stored hints, the number of distinct DXCC entities (by DXCC number) for `qso_operator_confirmed`, `qsl_received` and `received` (`rx_event` + `swl`); candidates, `*` records and hints without a number count for none. `denominator` is 340 only when every counted hint comes from the bundled table (`data/cty/`, pinned sha256), else `null`; `sources` lists the CTY version and sha256 of the counted hints, `basis` says it is a hint from the callsign prefix, not proof of location. No table is loaded by the view. The deck shows one line, `DXCC entities (hint)`, in the LOG status.
- `actions`: `confirm-qso`, `correct` and `import-adif`, each with `enabled: false` and its reason.
- `read_only: true` and `tx_authority: false`, always; `available` and `display_state` (`AVAILABLE` or `UNAVAILABLE/RX`); `source` `{kind, status, error}` with a short fixed reason or the exception type only, never a path; `schema` (the logbook's `user_version`).

**Privacy:** the entry fields above are an allow-list. `owner_id` is never part of the view, and neither are operator names (`operator_confirmed_by`, `call_checked_by`), the own callsign, locators, reports, repeater ids, notes or the extra ADIF fields. The deck has no login yet (#51), so it shows every entry, as the local `list` command does; it is loopback-only like the rest of the core.

**Backend:** `borg.core.log_view.LogReader`, enabled with `--logbook PATH`. For each read it checks that the path is a regular file, opens it with a SQLite `mode=ro` URI (1 s busy timeout), reads and closes it again, outside the registry lock. It never creates, migrates or changes a file (tested: a missing path stays missing, an existing file keeps its bytes and gets no journal). Schemas 1 and 2 are read; a newer schema is refused.

**Fail safe:** no `--logbook`, a missing path, a directory, a file that is not SQLite, a schema newer than 2, an entry that does not load, or any other error give `available: false`, `display_state` `UNAVAILABLE/RX`, no entries and empty counts, never old or partial data. The page shows `UNAVAILABLE/RX` before the first answer and on every failed or stale fetch. `UNAVAILABLE/RX` names the station default: the LOG workspace has no TX path.

**Search on the page (address fragment):** `ui/#log?call=QA*&band=20m` opens the LOG tab and passes the search to `GET /v0/log`. The keys are `call`, `band`, `mode`, `path`, `since`, `until` and `country`.
- Only these keys are passed on, each value at most 64 characters and URL-encoded. The core checks the values; a bad one gives 400, and the page then shows `UNAVAILABLE/RX`.
- The "Search" row shows the applied criteria, and "Entries" shows "matching of total".
- A changed fragment clears the shown entries at once. An answer that arrives for an older search is dropped and asked again, so entries of one search are never shown under another.
- There is no input field and no button: the page keeps its rule of no controls besides the nine tabs (`tests/test_command_deck.py`).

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

## ACADEMY workspace (#52, stage A only)
A **read-only** ACADEMY view of the training scenarios of BORG ACADEMY (#52, [docs/ACADEMY.md](ACADEMY.md)). Before this view the scenarios appeared only as the `academy-scenarios` function in the catalog ("Visibility First", #49).

**Source.** The scenario files shipped in the repository, `contracts/academy-scenarios/*.v1.json` (`borg.academy.scenario` v1). `CoreServer(academy_dir=...)` can point to another directory (tests); there is no command-line option. Every file is loaded with the existing loader `borg.academy.scenario.load` (strict JSON, at most 256 KiB, TX/PTT refusal first, then validation). Only regular files are read, no symlinks; at most 100 files.

**What it shows** (`GET /v0/academy`, `borg.core.academy-view` 0.2):
- `scenarios`: per valid scenario `id`, `title`, `emission` (the mode: `voice` or `cw`), `steps` (all steps), `trainee_steps` (steps that expect a trainee action), `max_points` (the sum of their points, the `total` of a run), `trains` (what the trainee steps practise: tune the simulated rig, set the mode, switch the simulated PTT, call/identify/report, write the log entry, and the DXCC check from the synthetic prefix table where a log step asks for it), `supervised` and `demo`.
- `files` and `invalid`: how many `*.v1.json` files the directory has and how many of them do not load (parse error, invalid, refused for naming real TX/PTT hardware, a repeated id, no regular file). Invalid files are counted, **not shown**, and their errors are not shown either.
- `demo` (the reference run): the core loads the reference action sets `contracts/academy-scenarios/reference/<id>.actions.json` (`borg.academy.reference` v1, [docs/ACADEMY.md](ACADEMY.md#reference-action-sets)) with `academy_view.load_demos()` and passes them to `academy_view.view()` as `demos`; `CoreServer(academy_reference_dir=...)` can point to another directory or to `None` (tests). A reference is replayed with `scenario.run()` in memory against the simulated rig and logbook only when its `scenario_sha256` equals the sha256 of the scenario file bytes the view has just read. `demo` has `available`, `status`, `reason`, `earned`, `total`, `score` and `passed`. `status`:
  - `ok`: the run happened; the page shows e.g. "reference run: 9/9, passed (SIMULATION, not recorded)". Every shipped scenario reaches full points (cw-log-dxcc 9/9, stuck-ptt-drill 4/4, voice-simplex-log 12/12); a test checks that, so a scenario change without an updated reference fails CI.
  - `stale`: the reference was written for other scenario bytes; it is **not run**, no score is shown, the reason gives both short sha256 values.
  - `invalid`: the reference file does not load (parse error, invalid, refused for naming real TX/PTT hardware, wrong file name, no regular file), is for another scenario, or the reference directory cannot be read. The scenarios are still shown.
  - `none`: there is no reference for the scenario (or no reference directory).
  A reference run is not a trainee result.
- `source: "simulation"` on the view, every scenario and every demo run; `recorded: false` and `transmitted: false`: `scenario.record` is never called, nothing is written to a progress file or the logbook, no rig is controlled.
- `actions`: `start-session` and `supervise` (kind `write`), each `enabled: false` with its reason: trainee sessions need a login and a role (#51), the supervisor console is still open (#52).
- `read_only: true` and `tx_authority: false`, always; `available`, `display_state` (`SIMULATION` or `UNAVAILABLE/RX`), `backend` `{kind, status, error}` with a short fixed reason or the exception type only, never a path; `scenario_contract` (`borg.academy.scenario/v1`).

**Fail safe:** a missing directory, a file in its place, a directory that cannot be read, more than 100 scenario files or any other error give `available: false`, `display_state` `UNAVAILABLE/RX`, `source` `none` and no scenarios. The page shows `UNAVAILABLE/RX` before the first answer, on every failed or stale fetch and for any view whose `source` is not `simulation`; a valid view is labelled `SIMULATION (not live)`.

**Catalog:** the `academy-scenarios` function keeps `status` `simulation` and gets a `view` pointer `ui/#academy`; its `missing` names the supervisor console and the login and what the ACADEMY view lists (or that the directory cannot be read). ACADEMY is no module of the #49 roadmap below, so the function's `view` field stays `null`.

**No write path:** the page has no session, supervisor or record control. The core answers every method except GET with 405, also on `/v0/academy` and `/v0/deck/workspaces/academy`. Tests check the served HTML, JS and CSS for POST, PUT, PATCH and DELETE, that the only academy paths are `v0/academy` and its descriptor, and that the ACADEMY view has no button, input, form or event attribute.

**Workspace descriptor:** `GET /v0/deck/workspaces/academy` (`borg.deck-workspace` version 1), panels `academy-status`, `academy-scenarios` and `academy-actions`, `fail_safe` `{display_state: "UNAVAILABLE/RX", tx_authority: false}`. As for the other workspaces, every element id is the panel id, a hyphen and the field id (tested).

**Stage A only (ADR-0016):** tested with the shipped synthetic scenarios and temporary copies on 127.0.0.1. Nothing here is a training result, a QSO or a TX permission.

## IDENTITY workspace (#275, stage A only)
A **read-only** IDENTITY view of the in-memory identity layer (#51, [docs/IDENTITY.md](IDENTITY.md), rule I10). Before this view the identity layer appeared only as a function in the catalog ("Visibility First", #49).

**Source.** `GET /v0/identity` (`borg.core.identity-view` 0.1) of the `IdentitySource` passed as `CoreServer(identity=…)`. `python3 -m borg.core` passes none, so on a normal start the tab shows **"no identity source configured (read-only, stage A)"** with `UNAVAILABLE/RX`.

**What it shows**, exactly the fields of the view, each inserted with `textContent`:
- status: `display_state`, `source`, `backend` `{kind, status, error}`, `counts` (users, leases, sessions) and `truncated`;
- roles: every role with its number of users (no user list);
- active leases: `resource`, `kind`, `mode`, the pseudonymous `holder_id`, `expires_in_s` and `assignment_void` (only for `callsign:` leases, otherwise empty); no fencing token, no site;
- training sessions: `session_id`, `state`, `lock_reason`, `supervised_now`, `instructor_id`, `trainee_id`, `callsign`, `identifier`, `band`, `emission`;
- actions `acquire-lease`, `release-lease`, `start-session`: always listed as `DISABLED` with their reason, also if the data said otherwise.

**Fail safe.** Until the first valid view, on any fetch error, a wrong contract, `available` not true or a `source` other than `simulation` the tab shows `UNAVAILABLE/RX` and removes every value; a stale or disconnected feed does the same. A lease or a session shown here is no TX, PTT or motion permission and opens no gate.

**Catalog:** IDENTITY is a module of the roadmap below (`ui/#identity`). Its `data` is `simulation` when the source answered and `offline` (state `offline`) when no source is configured or it cannot be read; never `live`. The library itself is listed as the function `identity-layer` (status `simulation`) with `view` `identity`.

**No write path:** the page has no login, lease or session control. The core answers every method except GET with 405, also on `/v0/identity` and `/v0/deck/workspaces/identity`. Tests check that the only identity paths are `v0/identity` and its descriptor and that the IDENTITY view has no button, input, form, link or event attribute.

**Workspace descriptor:** `GET /v0/deck/workspaces/identity` (`borg.deck-workspace` version 1), panels `identity-status`, `identity-roles`, `identity-leases`, `identity-sessions` and `identity-actions`, `fail_safe` `{display_state: "UNAVAILABLE/RX", tx_authority: false}`. As for the other workspaces, every element id is the panel id, a hyphen and the field id (tested).

**Stage A only (ADR-0016):** tested with synthetic in-memory profiles (invented callsigns, pseudonymous `u-…` ids, `test-*` bands) on 127.0.0.1. Nothing here is a login, a licence check of a real person or a TX permission.

## Start (development, foreground)
```sh
PYTHONPATH=src python3 -m borg.core --manifests contracts/examples [--rigctld-port 4532] [--radio-images DIR] [--logbook PATH] \
    [--spectrum-sim | --spectrum-iq FILE --spectrum-iq-format cs16 --spectrum-rate HZ] [--spectrum-bins 1024] \
    [--rx-monitor-url URL]
# prints: borg.core read-only API on http://127.0.0.1:<port>/health ...
# open http://127.0.0.1:<port>/ui/ in a browser on the same machine
```
Stop it with Ctrl-C. `--rigctld-port`, `--radio-images`, `--logbook`, `--rx-monitor-url` and the spectrum options are optional. `--rx-monitor-url` is only shown as a link, never requested. `--spectrum-iq` opens the file read-only and never creates it. `--logbook` opens the file read-only and never creates it. `--radio-images` opens the directory read-only and never creates it; it is private data outside the repository. `--rigctld-port` reads a rigctld that is already running on 127.0.0.1 and never starts one. The nodes are simulated (`contracts/examples`). This is not a service installation; that belongs to #24 and needs an operator GO.

## Limits
- **Not a final stack:**
  - no docking, layouts or presets yet; RADIO, LOG, SPECTRUM, ACADEMY and IDENTITY are the only workspaces with a descriptor
  - polling instead of WebSocket
  - no timestamps from the source; the client uses the time of the fetch
- **No auth:** the core is loopback only. LAN, tailnet or TLS access needs #24 and a GO; `--allow-host` only lets one operator-run front end through and adds no login. Putting the core behind a LAN portal makes its read-only data reachable from the LAN; that is a host change and needs the GO, and until #51 is wired in, access control is the portal's job.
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
| IDENTITY | #51, #24 | **Read-only view done (#275, stage A):** role counts, active leases and training sessions of the in-memory identity layer, actions disabled. Still open: a persistent identity source, a deck login and the role per module. No lease or session control in the deck. |
