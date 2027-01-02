// SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
// SPDX-License-Identifier: GPL-3.0-or-later
// BORG COMMAND DECK, read-only prototype (#49).
// Rules: only same-origin GET requests to the core API; data is inserted with
// textContent / DOM nodes only; no control in this page triggers anything.
// A feed whose last successful fetch is too old is STALE, a failed fetch is
// DISCONNECTED; in both cases its values are removed instead of being shown
// as current.
// Every API path is relative to the page (served at <core root>/ui/), so the
// deck works directly on the core and behind a reverse proxy with a path
// prefix that maps <prefix>/ to the core root (docs/COMMAND_DECK.md).
"use strict";

(function () {
  const API_BASE = "../"; // the core root, relative to this page
  const FEEDS = {
    snapshot: { path: "v0/snapshot", every: 2000, render: renderSnapshot, clear: ["modules", "caps", "problems"] },
    gates: { path: "v0/gates", every: 10000, render: renderGates, clear: ["gates"] },
    upstream: { path: "v0/upstream", every: 30000, render: renderUpstream, clear: ["upstream", "assim-summary"] },
    // Module catalog (borg.deck-modules 2): data status per module, functions without
    // a view, and the RX Monitor link (a plain link, never fetched).
    catalog: { path: "v0/deck/modules", every: 30000, render: renderCatalog,
               clear: ["catalog", "functions", "overview"] },
    // RADIO workspace (#275): read-only, stage A. No TX, PTT, tune or write path.
    radio: { path: "v0/radio", every: 2000, render: renderRadio,
             clear: ["radio-gates-gates", "radio-k1-k1", "radio-actions-actions"] },
    workspace: { path: "v0/deck/workspaces/radio", every: 30000, render: renderWorkspace, clear: ["radio-layout"] },
    // LOG workspace (#275, #31): read-only, stage A. No confirm, correct or import path.
    log: { path: "v0/log", query: logQuery, every: 10000, render: renderLog,
           clear: ["log-entries-entries", "log-counts-band", "log-counts-mode", "log-counts-kind",
                   "log-counts-dxcc", "log-actions-actions"] },
    logws: { path: "v0/deck/workspaces/log", every: 30000, render: renderLogWorkspace, clear: ["log-layout"] },
    // SPECTRUM workspace (#275): read-only, stage A, simulation source only. No tune or record path.
    spectrum: { path: "v0/spectrum", every: 5000, render: renderSpectrum, clear: ["spectrum-actions-actions"] },
    spectrumws: { path: "v0/deck/workspaces/spectrum", every: 30000, render: renderSpectrumWorkspace,
                  clear: ["spectrum-layout"] },
    // ACADEMY workspace (#52): read-only, stage A, simulation only. No session or record path.
    academy: { path: "v0/academy", every: 30000, render: renderAcademy,
               clear: ["academy-scenarios-scenarios", "academy-actions-actions"] },
    academyws: { path: "v0/deck/workspaces/academy", every: 30000, render: renderAcademyWorkspace,
                 clear: ["academy-layout"] },
    // IDENTITY workspace (#51, #275): read-only, stage A. No login, lease or session path.
    identity: { path: "v0/identity", every: 10000, render: renderIdentity,
                clear: ["identity-roles-roles", "identity-leases-leases", "identity-sessions-sessions",
                        "identity-actions-actions"] },
    identityws: { path: "v0/deck/workspaces/identity", every: 30000, render: renderIdentityWorkspace,
                  clear: ["identity-layout"] },
  };
  const TIMEOUT_MS = 4000;
  const STALE_FACTOR = 3; // stale after 3 missed intervals

  const $ = (id) => document.getElementById(id);

  function fmtTime(d) {
    if (!d) return "never";
    const p = (n) => String(n).padStart(2, "0");
    return p(d.getHours()) + ":" + p(d.getMinutes()) + ":" + p(d.getSeconds());
  }

  function text(v) {
    if (v === null || v === undefined || v === "") return "\u2014";
    if (Array.isArray(v)) return v.length ? v.map(String).join(", ") : "\u2014";
    return String(v);
  }

  function cell(v, cls) {
    const td = document.createElement("td");
    td.textContent = text(v);
    if (cls) td.className = cls;
    return td;
  }

  function row(cells) {
    const tr = document.createElement("tr");
    for (const c of cells) tr.appendChild(c);
    return tr;
  }

  function clearEl(id) {
    const el = $(id);
    while (el.firstChild) el.removeChild(el.firstChild);
  }

  function setState(el, label, cls) {
    el.textContent = label;
    el.className = "state " + cls;
  }

  // -- renderers ----------------------------------------------------------
  function healthCls(h) { return h === "ok" ? "ok" : h === "stale" ? "stale" : "bad"; }

  function renderSnapshot(d) {
    clearEl("modules");
    for (const m of d.modules || []) {
      $("modules").appendChild(row([cell(m.id), cell(m.role), cell(String(m.health).toUpperCase(), healthCls(m.health))]));
    }
    clearEl("caps");
    for (const c of d.capabilities || []) {
      const g = c.guard;
      $("caps").appendChild(row([
        cell(c.module), cell(c.capability), cell(c.interface + " v" + c.interface_version),
        cell(c.safety_class), cell(c.status),
        cell(String(g).toUpperCase(), g === "ok" || g === "n/a" ? "ok" : "bad"),
        cell(c.available ? "yes" : "no", c.available ? "" : "muted"),
      ]));
    }
    clearEl("problems");
    const probs = d.problems || [];
    if (!probs.length) {
      const li = document.createElement("li");
      li.className = "ok";
      li.textContent = "none";
      $("problems").appendChild(li);
    }
    for (const p of probs) {
      const li = document.createElement("li");
      li.className = "bad";
      li.textContent = p;
      $("problems").appendChild(li);
    }
    setState($("core-state"), probs.length ? "DEGRADED (" + probs.length + ")" : "OK", probs.length ? "bad" : "ok");
  }

  function renderGates(d) {
    clearEl("gates");
    for (const g of d.gates || []) {
      $("gates").appendChild(row([
        cell(g.mode), cell(g.purpose), cell(g.status),
        cell(g.open ? "OPEN" : "CLOSED", g.open ? "stale" : "ok"), cell(g.reason, "muted"),
      ]));
    }
    const open = (d.gates || []).filter((g) => g.open).length;
    if (!d.register_valid) setState($("gates-state"), "REGISTER INVALID (closed)", "bad");
    else if (open) setState($("gates-state"), "OPEN: " + open, "stale");
    else setState($("gates-state"), "ALL CLOSED", "ok");
  }

  function renderUpstream(d) {
    clearEl("upstream");
    const entries = d.entries || [];
    const byStatus = {};
    for (const e of entries) {
      byStatus[e.status] = (byStatus[e.status] || 0) + 1;
      $("upstream").appendChild(row([
        cell(e.id), cell(e.area), cell(e.status),
        cell(e.license), cell(e.license_verified ? "yes" : "no", e.license_verified ? "ok" : "muted"),
        cell(e.gpl3_compatible), cell(e.integration), cell(e.evidence),
        cell(e.may_integrate ? "PASS" : "BLOCKED", e.may_integrate ? "ok" : "muted"),
        cell((e.issues || []).map((i) => "#" + i)),
      ]));
    }
    const parts = Object.keys(byStatus).sort().map((k) => k + " " + byStatus[k]);
    const probs = (d.problems || []).length;
    $("assim-summary").textContent = entries.length + " entries (" + (parts.join(", ") || "none") + ")" +
      (d.generated ? ", data of " + d.generated : "") + (probs ? ", " + probs + " validation problems" : "");
  }

  // CATALOG: badges LIVE / SIMULATION / OFFLINE / PLANNED from the manifest's
  // "data"; STALE when the manifest says so or the deck's own feed of one of the
  // module's sources is overdue, OFFLINE when that feed is disconnected. An
  // unknown value is OFFLINE, so nothing unknown is ever shown as LIVE.
  const DATA_BADGE = { live: ["LIVE", "ok"], simulation: ["SIMULATION", "sim"],
                       offline: ["OFFLINE", "bad"], planned: ["PLANNED", "muted"] };
  const FUNCTION_BADGE = { external: ["EXTERNAL", "sim"], tool: ["TOOL (no view)", "muted"],
                           simulation: ["SIMULATION", "sim"], planned: ["PLANNED", "muted"] };
  let badges = []; // [{td, module}] of the rendered catalog, repainted every second

  function feedsOf(m) {
    const keys = [];
    for (const k of Object.keys(FEEDS)) if ((m.sources || []).indexOf(FEEDS[k].path) >= 0) keys.push(k);
    return keys;
  }

  function dataBadge(m) {
    const b = DATA_BADGE[m.data] || DATA_BADGE.offline;
    if (m.data !== "live" && m.data !== "simulation") return b;
    const st = feedsOf(m).map(feedStatus);
    if (st.indexOf("bad") >= 0) return ["OFFLINE (feed disconnected)", "bad"];
    if (m.stale === true || st.indexOf("stale") >= 0) return ["STALE", "stale"];
    return b;
  }

  function paintBadges() {
    for (const { td, module } of badges) {
      const [label, cls] = dataBadge(module);
      td.textContent = label;
      td.className = cls;
    }
  }

  function evidence(ev) {
    return (ev || []).map((e) => (e.kind === "pr" ? "PR #" : "#") + e.number);
  }

  function safeLink(u) {
    // Only an absolute http(s) URL without credentials becomes a link.
    if (typeof u !== "string" || u.length > 2048) return null;
    let x;
    try { x = new URL(u); } catch (e) { return null; }
    if ((x.protocol !== "http:" && x.protocol !== "https:") || x.username || x.password) return null;
    return x.href;
  }

  function renderRxMonitor(rx) {
    const a = $("rxmon-link"), st = $("rxmon-state");
    const href = rx && rx.configured === true ? safeLink(rx.url) : null;
    if (href) {
      a.setAttribute("href", href);
      a.textContent = href;
      a.hidden = false;
      setState(st, "linked, not checked by the deck", "unknown");
    } else {
      a.removeAttribute("href");
      a.textContent = "";
      a.hidden = true;
      setState(st, rx && rx.configured === true ? "invalid link ignored" : "not configured", "unknown");
    }
  }

  function renderCatalog(d) {
    if (d.contract !== "borg.deck-modules" || d.version !== 2) throw new Error("unsupported manifest");
    clearEl("catalog");
    clearEl("functions");
    clearEl("overview");
    badges = [];
    for (const m of d.modules || []) {
      const b1 = cell(""), b2 = cell("");
      badges.push({ td: b1, module: m }, { td: b2, module: m });
      $("catalog").appendChild(row([
        cell(m.title), b1, cell(m.health_state, m.health_state === "ok" ? "ok" : "muted"),
        cell(m.contract ? m.contract + " " + text(m.version) : null), cell(m.what),
        cell(m.missing, "muted"), cell(evidence(m.evidence)), cell(m.route),
        cell((m.issues || []).map((i) => "#" + i)),
      ]));
      $("overview").appendChild(row([cell(m.title), b2, cell(m.what, "muted")]));
    }
    for (const f of d.functions || []) {
      const [label, cls] = FUNCTION_BADGE[f.status] || ["UNKNOWN", "muted"];
      const where = (f.pointers || []).filter((p) => p.kind !== "link").map((p) => p.kind + ": " + p.ref);
      $("functions").appendChild(row([
        cell(f.title), cell(label, cls), cell(f.kind), cell(f.what), cell(where.join("; ")),
        cell(f.missing, "muted"), cell(evidence(f.evidence)),
      ]));
      $("overview").appendChild(row([cell(f.title), cell(label, cls), cell(f.missing || f.what, "muted")]));
    }
    renderRxMonitor(d.rx_monitor);
    paintBadges();
  }

  // RADIO: the deck's own fail-safe state. Anything it does not recognise is
  // UNKNOWN/RX; nothing here ever shows TX as allowed.
  const UNKNOWN_RX = "UNKNOWN/RX";
  const RIG_FIELDS = ["frequency", "mode", "passband", "backend"];

  function fmtHz(v) {
    if (typeof v !== "number" || !isFinite(v)) return "\u2014";
    return v >= 1000000 ? (v / 1000000).toFixed(6) + " MHz" : String(v) + " Hz";
  }

  function radioUnknown() {
    const st = $("radio-rig-state");
    st.textContent = UNKNOWN_RX;
    st.className = "stale";
    for (const f of RIG_FIELDS) $("radio-rig-" + f).textContent = "\u2014";
    $("radio-rig-ptt").textContent = "unknown";
    $("radio-rig-authority").textContent = "NONE";
    clearEl("radio-actions-actions");
    $("radio-actions-actions").appendChild(row([cell("all actions"), cell("\u2014"), cell("DISABLED", "muted"),
                        cell("radio view unavailable; read-only workspace", "muted")]));
  }

  function renderRadio(d) {
    if (d.contract !== "borg.core.radio-view") throw new Error("unexpected contract");
    const rig = d.rig || {}, be = d.backend || {};
    const known = d.display_state === "RX" || d.display_state === "TX (reported)";
    const ds = known ? d.display_state : UNKNOWN_RX;
    const st = $("radio-rig-state");
    st.textContent = ds;
    st.className = ds === "RX" ? "ok" : "stale";
    $("radio-rig-frequency").textContent = fmtHz(rig.frequency_hz);
    $("radio-rig-mode").textContent = text(rig.mode);
    $("radio-rig-passband").textContent = fmtHz(rig.passband_hz);
    $("radio-rig-ptt").textContent = rig.ptt === "rx" || rig.ptt === "tx" ? rig.ptt : "unknown";
    $("radio-rig-backend").textContent = text(be.kind) + ": " + text(be.status) + (be.error ? " (" + be.error + ")" : "");
    $("radio-rig-authority").textContent = d.tx_authority === false ? "NONE" : "NONE (invalid value ignored)";
    clearEl("radio-gates-gates");
    for (const g of d.gates || []) {
      $("radio-gates-gates").appendChild(row([cell(g.mode), cell(g.purpose),
        cell(g.open === true ? "OPEN (precondition only)" : "CLOSED", g.open === true ? "stale" : "ok"),
        cell(g.reason, "muted")]));
    }
    clearEl("radio-k1-k1");
    const k1 = d.k1_image || {}, li = document.createElement("li");
    li.textContent = (k1.available === true ? "available" : "not available") + ": " + text(k1.reason) +
      " (" + (k1.issues || []).map((i) => "#" + i).join(", ") + ")";
    $("radio-k1-k1").appendChild(li);
    if (k1.available === true) {
      for (const im of k1.images || []) {
        const e = document.createElement("li");
        e.textContent = text(im.name) + ", " + text(im.size) + " B, " + text(im.time_utc) + ", sha256 " +
          text(im.sha256) + (im.sha8_matches_name === true ? "" : " (does not match the name)") +
          (im.same_as_other === true ? ", same sha256 as another listed image" : "");
        $("radio-k1-k1").appendChild(e);
      }
      if (k1.skipped) {
        const e = document.createElement("li");
        e.textContent = k1.skipped + " entries skipped (no regular file, wrong size or unreadable)";
        $("radio-k1-k1").appendChild(e);
      }
    }
    clearEl("radio-actions-actions");
    for (const a of d.actions || []) {
      // Always DISABLED: the deck has no action path, whatever the data says.
      $("radio-actions-actions").appendChild(row([cell(a.label), cell(a.kind),
        cell(a.enabled === false ? "DISABLED" : "DISABLED (invalid flag ignored)", "muted"), cell(a.reason, "muted")]));
    }
  }

  function layoutLine(d) {
    if (d.contract !== "borg.deck-workspace" || d.version !== 1) throw new Error("unsupported descriptor");
    const panels = ((d.layout || {}).panels || []).map((p) => p.title);
    return "Layout " + d.contract + " " + d.version + ", stage " + text(d.stage) +
      (d.read_only === true ? ", read-only" : "") + ", panels: " + text(panels);
  }

  function renderWorkspace(d) { $("radio-layout").textContent = layoutLine(d); }
  function renderLogWorkspace(d) { $("log-layout").textContent = layoutLine(d); }
  function renderSpectrumWorkspace(d) { $("spectrum-layout").textContent = layoutLine(d); }
  function renderAcademyWorkspace(d) { $("academy-layout").textContent = layoutLine(d); }
  function renderIdentityWorkspace(d) { $("identity-layout").textContent = layoutLine(d); }

  // LOG: anything but an available view of the known contract is UNAVAILABLE/RX,
  // with every value removed; actions are always listed as DISABLED.
  const UNAVAILABLE_RX = "UNAVAILABLE/RX";
  const LOG_FIELDS = ["source", "schema", "total", "page", "filter", "dxcc"];
  // Search from the address fragment, e.g. ui/#log?call=QA*&band=20m (GET /v0/log 0.4). No input
  // element: only the keys below are passed on, each at most 64 characters; the core checks them.
  const LOG_SEARCH_KEYS = ["call", "band", "mode", "path", "since", "until", "country"];
  let logSearch = "";
  function logQuery() { return logSearch; }
  function setLogSearch(raw) {
    const p = new URLSearchParams(raw), out = [];
    for (const k of LOG_SEARCH_KEYS) {
      const v = p.get(k);
      if (v !== null && v !== "" && v.length <= 64) out.push(k + "=" + encodeURIComponent(v));
    }
    const q = out.length ? "?" + out.join("&") : "";
    const changed = q !== logSearch;
    logSearch = q;
    return changed;
  }
  function fmtFilter(f) {
    if (!f) return "none (whole logbook)";
    return LOG_SEARCH_KEYS.filter((k) => f[k] !== null && f[k] !== undefined).map((k) => k + "=" + f[k]).join(", ");
  }
  // DXCC coverage (log-view 0.4): from stored hints, a hint and no award claim.
  function fmtCoverage(c) {
    if (!c || typeof c !== "object") return "\u2014";
    const n = (v) => (Number.isInteger(v) && v >= 0 ? String(v) : "?");
    const of = Number.isInteger(c.denominator) && c.denominator > 0 ? " of " + c.denominator : "";
    return "QSO " + n(c.qso_operator_confirmed) + of + ", QSL " + n(c.qsl_received) + of +
      ", received " + n(c.received) + of + (of ? "" : " (no common table, no total)") +
      " \u2014 callsign prefix, not proof of location";
  }
  const LOG_COUNTS = [["band", "band"], ["mode", "mode"], ["kind", "kind"], ["country", "country"],
    ["dxcc", "dxcc_check"]];

  function logUnavailable(reason) {
    const st = $("log-status-state");
    st.textContent = UNAVAILABLE_RX;
    st.className = "stale";
    for (const f of LOG_FIELDS) $("log-status-" + f).textContent = "\u2014";
    if (reason) $("log-status-source").textContent = reason;
    for (const [id] of LOG_COUNTS) clearEl("log-counts-" + id);
    clearEl("log-entries-entries");
    clearEl("log-actions-actions");
    $("log-actions-actions").appendChild(row([cell("all actions"), cell("write"), cell("DISABLED", "muted"),
                        cell("read-only workspace; the logbook is changed only through its CLI/API", "muted")]));
  }

  function fmtMhz(e) {
    const v = typeof e.tx_mhz === "number" ? e.tx_mhz : e.rx_mhz;
    return typeof v === "number" && isFinite(v) ? v.toFixed(6) : "\u2014";
  }

  function renderLog(d) {
    if (d.contract !== "borg.core.log-view") throw new Error("unexpected contract");
    const src = d.source || {};
    const srcText = text(src.kind) + ": " + text(src.status) + (src.error ? " (" + src.error + ")" : "");
    if (d.available !== true) {
      logUnavailable(srcText);
      return;
    }
    const st = $("log-status-state");
    st.textContent = "AVAILABLE";
    st.className = "ok";
    $("log-status-source").textContent = srcText;
    $("log-status-schema").textContent = text(d.schema);
    $("log-status-total").textContent = d.filter ? text(d.total) + " of " + text(d.logbook_total) : text(d.total);
    $("log-status-filter").textContent = fmtFilter(d.filter);
    $("log-status-dxcc").textContent = fmtCoverage(d.dxcc_coverage);
    $("log-status-page").textContent = text(d.offset) + ", " + text(d.limit) +
      (d.next_offset === null || d.next_offset === undefined ? "" : " (more from offset " + d.next_offset + ")");
    clearEl("log-entries-entries");
    for (const e of d.entries || []) {
      const h = e.dxcc || null;
      const conf = e.kind === "qso" && e.operator_confirmed === true ? "operator" :
        e.call_checked === true ? "call checked" : "\u2014";
      $("log-entries-entries").appendChild(row([cell(e.start_utc, "mono"), cell(e.kind), cell(e.call),
        cell(e.band), cell(e.mode), cell(fmtMhz(e)), cell(e.path), cell(conf), cell(e.country),
        cell(h ? text(h.entity) + (h.prefix ? " (" + h.prefix + ")" : "") : "\u2014", "muted"),
        h && h.mismatch === true ? cell("MISMATCH", "stale") : cell(h ? h.adif_check : null, "muted")]));
    }
    const counts = d.counts || {};
    for (const [id, key] of LOG_COUNTS) {
      clearEl("log-counts-" + id);
      for (const c of counts[key] || []) $("log-counts-" + id).appendChild(row([cell(c.value), cell(c.count)]));
    }
    clearEl("log-actions-actions");
    for (const a of d.actions || []) {
      // Always DISABLED: the deck has no write path, whatever the data says.
      $("log-actions-actions").appendChild(row([cell(a.label), cell(a.kind),
        cell(a.enabled === false ? "DISABLED" : "DISABLED (invalid flag ignored)", "muted"), cell(a.reason, "muted")]));
    }
  }

  // SPECTRUM: only an available view of the known contract whose source is
  // "simulation" is drawn; anything else is UNAVAILABLE/RX with the trace removed.
  // This build knows no live source, so nothing is ever shown as live.
  const MAX_BINS = 4096;
  const SPECTRUM_FIELDS = ["source", "backend", "centre", "span", "resolution", "timestamp", "peak"];
  const DB_TOP = 0, DB_BOTTOM = -120;

  function spectrumUnavailable(reason) {
    const st = $("spectrum-status-state");
    st.textContent = UNAVAILABLE_RX;
    st.className = "stale";
    for (const f of SPECTRUM_FIELDS) $("spectrum-status-" + f).textContent = "\u2014";
    if (reason) $("spectrum-status-backend").textContent = reason;
    $("spectrum-trace").setAttribute("points", "");
    clearEl("spectrum-actions-actions");
    $("spectrum-actions-actions").appendChild(row([cell("all actions"), cell("\u2014"), cell("DISABLED", "muted"),
                        cell("spectrum view unavailable; read-only workspace", "muted")]));
  }

  function tracePoints(bins) {
    const n = bins.length, pts = [];
    for (let i = 0; i < n; i++) {
      const db = Math.max(DB_BOTTOM, Math.min(DB_TOP, bins[i]));
      const x = n > 1 ? (i * 1024) / (n - 1) : 0;
      const y = ((DB_TOP - db) * 256) / (DB_TOP - DB_BOTTOM);
      pts.push(x.toFixed(1) + "," + y.toFixed(1));
    }
    return pts.join(" ");
  }

  function renderSpectrum(d) {
    if (d.contract !== "borg.core.spectrum-view") throw new Error("unexpected contract");
    const be = d.backend || {};
    const beText = text(be.kind) + ": " + text(be.status) + (be.error ? " (" + be.error + ")" : "");
    const bins = d.bins;
    const binsOk = Array.isArray(bins) && bins.length > 0 && bins.length <= MAX_BINS &&
      bins.every((v) => typeof v === "number" && isFinite(v));
    if (d.available !== true || d.source !== "simulation" || !binsOk) {
      spectrumUnavailable(beText);
      return;
    }
    const st = $("spectrum-status-state");
    st.textContent = "SIMULATION (not live)";
    st.className = "stale";
    $("spectrum-status-source").textContent = "simulation";
    $("spectrum-status-backend").textContent = beText;
    $("spectrum-status-centre").textContent = fmtHz(d.centre_hz);
    $("spectrum-status-span").textContent = fmtHz(d.span_hz);
    $("spectrum-status-resolution").textContent = fmtHz(d.bin_hz) + ", " + bins.length + " bins";
    $("spectrum-status-timestamp").textContent = text(d.timestamp);
    const pk = d.peak || {};
    $("spectrum-status-peak").textContent = fmtHz(pk.hz) + ", " + text(pk.db) + " dBFS (" + text(pk.note) + ")";
    $("spectrum-trace").setAttribute("points", tracePoints(bins));
    clearEl("spectrum-actions-actions");
    for (const a of d.actions || []) {
      // Always DISABLED: the deck has no tune or record path, whatever the data says.
      $("spectrum-actions-actions").appendChild(row([cell(a.label), cell(a.kind),
        cell(a.enabled === false ? "DISABLED" : "DISABLED (invalid flag ignored)", "muted"), cell(a.reason, "muted")]));
    }
  }

  // ACADEMY: only an available view of the known contract whose source is
  // "simulation" is shown; anything else is UNAVAILABLE/RX with every value removed.
  const ACADEMY_FIELDS = ["source", "backend", "contract", "files", "invalid"];

  function academyUnavailable(reason) {
    const st = $("academy-status-state");
    st.textContent = UNAVAILABLE_RX;
    st.className = "stale";
    for (const f of ACADEMY_FIELDS) $("academy-status-" + f).textContent = "\u2014";
    if (reason) $("academy-status-backend").textContent = reason;
    clearEl("academy-scenarios-scenarios");
    clearEl("academy-actions-actions");
    $("academy-actions-actions").appendChild(row([cell("all actions"), cell("write"), cell("DISABLED", "muted"),
                        cell("academy view unavailable; read-only workspace", "muted")]));
  }

  function demoText(dm) {
    if (!dm || dm.available !== true || dm.status !== "ok") {
      return (dm && dm.status === "stale" ? "STALE: " : "") + text(dm && dm.reason ? dm.reason : "no demo run");
    }
    return "reference run: " + text(dm.earned) + "/" + text(dm.total) +
      (dm.passed === true ? ", passed" : ", not passed") + " (SIMULATION, not recorded)";
  }

  function renderAcademy(d) {
    if (d.contract !== "borg.core.academy-view") throw new Error("unexpected contract");
    const be = d.backend || {};
    const beText = text(be.kind) + ": " + text(be.status) + (be.error ? " (" + be.error + ")" : "");
    if (d.available !== true || d.source !== "simulation") {
      academyUnavailable(beText);
      return;
    }
    const st = $("academy-status-state");
    st.textContent = "SIMULATION (not live)";
    st.className = "stale";
    $("academy-status-source").textContent = "simulation";
    $("academy-status-backend").textContent = beText;
    $("academy-status-contract").textContent = text(d.scenario_contract);
    $("academy-status-files").textContent = text(d.files);
    $("academy-status-invalid").textContent = text(d.invalid);
    clearEl("academy-scenarios-scenarios");
    for (const s of d.scenarios || []) {
      $("academy-scenarios-scenarios").appendChild(row([cell(s.id, "mono"), cell(s.title), cell(s.emission),
        cell(text(s.steps) + " (" + text(s.trainee_steps) + ")"), cell(s.max_points), cell(s.trains),
        cell(demoText(s.demo), "muted")]));
    }
    clearEl("academy-actions-actions");
    for (const a of d.actions || []) {
      // Always DISABLED: the deck has no session or record path, whatever the data says.
      $("academy-actions-actions").appendChild(row([cell(a.label), cell(a.kind),
        cell(a.enabled === false ? "DISABLED" : "DISABLED (invalid flag ignored)", "muted"), cell(a.reason, "muted")]));
    }
  }

  // IDENTITY: only an available view of the known contract whose source is
  // "simulation" is shown; anything else is UNAVAILABLE/RX with every value removed.
  const IDENTITY_FIELDS = ["source", "backend", "counts", "truncated"];
  const IDENTITY_TABLES = ["identity-roles-roles", "identity-leases-leases", "identity-sessions-sessions"];
  const IDENTITY_NONE = "no identity source configured (read-only, stage A)";

  function identityUnavailable(reason) {
    const st = $("identity-status-state");
    st.textContent = UNAVAILABLE_RX;
    st.className = "stale";
    for (const f of IDENTITY_FIELDS) $("identity-status-" + f).textContent = "\u2014";
    if (reason) $("identity-status-backend").textContent = reason;
    for (const id of IDENTITY_TABLES) clearEl(id);
    clearEl("identity-actions-actions");
    $("identity-actions-actions").appendChild(row([cell("all actions"), cell("write"), cell("DISABLED", "muted"),
                         cell("identity view unavailable; read-only workspace", "muted")]));
  }

  function yesNo(v) { return v === true ? "yes" : v === false ? "no" : null; }

  function renderIdentity(d) {
    if (d.contract !== "borg.core.identity-view") throw new Error("unexpected contract");
    const be = d.backend || {};
    if (be.status === "none" || be.kind === "none") {
      identityUnavailable(IDENTITY_NONE);
      return;
    }
    const beText = text(be.kind) + ": " + text(be.status) + (be.error ? " (" + be.error + ")" : "");
    if (d.available !== true || d.source !== "simulation") {
      identityUnavailable(beText);
      return;
    }
    const st = $("identity-status-state");
    st.textContent = "SIMULATION (in memory, not live)";
    st.className = "stale";
    const c = d.counts || {};
    $("identity-status-source").textContent = "simulation";
    $("identity-status-backend").textContent = beText;
    $("identity-status-counts").textContent = text(c.users) + " users, " + text(c.leases) + " leases, " +
      text(c.sessions) + " sessions";
    $("identity-status-truncated").textContent = d.truncated === true ? "yes (at most 200 per list shown)" : "no";
    clearEl("identity-roles-roles");
    for (const r of d.roles || []) {
      $("identity-roles-roles").appendChild(row([cell(r.role, "mono"), cell(r.users)]));
    }
    clearEl("identity-leases-leases");
    for (const l of d.leases || []) {
      $("identity-leases-leases").appendChild(row([cell(l.resource, "mono"), cell(l.kind), cell(l.mode),
        cell(l.holder_id, "mono"), cell(l.expires_in_s), cell(yesNo(l.assignment_void), l.assignment_void === true ? "bad" : "")]));
    }
    clearEl("identity-sessions-sessions");
    for (const s of d.sessions || []) {
      $("identity-sessions-sessions").appendChild(row([cell(s.session_id, "mono"), cell(s.state), cell(s.lock_reason),
        cell(yesNo(s.supervised_now), s.supervised_now === true ? "" : "muted"), cell(s.instructor_id, "mono"),
        cell(s.trainee_id, "mono"), cell(s.callsign, "mono"), cell(s.identifier, "mono"), cell(s.band), cell(s.emission)]));
    }
    clearEl("identity-actions-actions");
    for (const a of d.actions || []) {
      // Always DISABLED: the deck has no login, lease or session path, whatever the data says.
      $("identity-actions-actions").appendChild(row([cell(a.label), cell(a.kind),
        cell(a.enabled === false ? "DISABLED" : "DISABLED (invalid flag ignored)", "muted"), cell(a.reason, "muted")]));
    }
  }

  // -- feeds --------------------------------------------------------------
  const state = {};
  for (const k of Object.keys(FEEDS)) state[k] = { lastOk: null, error: null, busy: false, shown: false };

  function invalidate(key) {
    const f = FEEDS[key];
    for (const id of f.clear) clearEl(id);
    if (key === "snapshot") setState($("core-state"), "UNKNOWN", "unknown");
    if (key === "gates") setState($("gates-state"), "UNKNOWN", "unknown");
    if (key === "radio") radioUnknown();
    if (key === "log") logUnavailable(null);
    if (key === "spectrum") spectrumUnavailable(null);
    if (key === "academy") academyUnavailable(null);
    if (key === "identity") identityUnavailable(null);
    if (key === "catalog") {
      badges = [];
      $("overview").appendChild(row([cell("catalog"), cell("STALE / DISCONNECTED", "stale"),
                                   cell("v0/deck/modules did not answer in time; values withheld", "muted")]));
    }
    state[key].shown = false;
  }

  function feedStatus(key) {
    const s = state[key];
    if (s.error) return "bad";
    if (!s.lastOk) return "unknown";
    return Date.now() - s.lastOk.getTime() > FEEDS[key].every * STALE_FACTOR ? "stale" : "ok";
  }

  function paint() {
    let worst = "ok";
    const rank = { ok: 0, unknown: 1, stale: 2, bad: 3 };
    let newest = null;
    for (const key of Object.keys(FEEDS)) {
      const st = feedStatus(key), s = state[key], el = $("feed-" + key);
      if (rank[st] > rank[worst]) worst = st;
      if (s.lastOk && (!newest || s.lastOk > newest)) newest = s.lastOk;
      if ((st === "bad" || st === "stale") && s.shown) invalidate(key);
      const base = FEEDS[key].path + ": ";
      if (st === "ok") el.textContent = base + "LIVE, last OK " + fmtTime(s.lastOk);
      else if (st === "stale") el.textContent = base + "STALE, last OK " + fmtTime(s.lastOk) + ", values withheld";
      else if (st === "bad") el.textContent = base + "DISCONNECTED (" + s.error + "), last OK " + fmtTime(s.lastOk) + ", values withheld";
      else el.textContent = base + "waiting for first response";
      el.className = "feed " + st;
    }
    const label = { ok: "LIVE", unknown: "CONNECTING", stale: "STALE", bad: "DISCONNECTED" }[worst];
    setState($("link-state"), label, worst);
    paintBadges();
    $("link-time").textContent = fmtTime(newest);
  }

  async function poll(key) {
    const f = FEEDS[key], s = state[key];
    if (s.busy) return;
    s.busy = true;
    const asked = f.query ? f.query() : "";  // the search this request is for
    let stale = false;
    const ctl = new AbortController();
    const timer = setTimeout(() => ctl.abort(), TIMEOUT_MS);
    try {
      const r = await fetch(API_BASE + f.path + (f.query ? f.query() : ""), { method: "GET", cache: "no-store", credentials: "same-origin",
                                      redirect: "error", signal: ctl.signal });
      if (!r.ok) throw new Error("HTTP " + r.status);
      const data = await r.json();
      // The search changed while this request ran: drop the answer, ask again below.
      if (f.query && f.query() !== asked) { stale = true; invalidate(key); return; }
      f.render(data);
      s.lastOk = new Date();
      s.error = null;
      s.shown = true;
    } catch (e) {
      s.error = e && e.name === "AbortError" ? "timeout" : (e && e.message) || "error";
      invalidate(key);
    } finally {
      clearTimeout(timer);
      s.busy = false;
      paint();
      if (stale) poll(key);
    }
  }

  // -- views and keyboard -------------------------------------------------
  const tabs = ["tab-nodes", "tab-gates", "tab-assim", "tab-catalog", "tab-radio", "tab-log", "tab-spectrum", "tab-academy", "tab-identity"].map((id) => $(id));
  // Fragment per view; the manifest routes (ui/#nodes ...) point here.
  const HASHES = ["#nodes", "#gates", "#assimilation", "#catalog", "#radio", "#log", "#spectrum", "#academy", "#identity"];

  function select(i, focus) {
    tabs.forEach((t, j) => {
      const on = i === j;
      t.setAttribute("aria-selected", on ? "true" : "false");
      t.tabIndex = on ? 0 : -1;
      $(t.getAttribute("aria-controls")).hidden = !on;
    });
    if (focus) tabs[i].focus();
  }

  tabs.forEach((t, i) => {
    t.addEventListener("click", () => select(i, false));
    t.addEventListener("keydown", (ev) => {
      let n = null;
      if (ev.key === "ArrowRight") n = (i + 1) % tabs.length;
      else if (ev.key === "ArrowLeft") n = (i + tabs.length - 1) % tabs.length;
      else if (ev.key === "Home") n = 0;
      else if (ev.key === "End") n = tabs.length - 1;
      if (n !== null) { ev.preventDefault(); select(n, true); }
    });
  });

  document.addEventListener("keydown", (ev) => {
    if (ev.ctrlKey || ev.altKey || ev.metaKey) return;
    const i = ["1", "2", "3", "4", "5", "6", "7", "8", "9"].indexOf(ev.key);
    if (i >= 0) { ev.preventDefault(); select(i, true); }
  });

  function fromHash() {
    const h = location.hash, q = h.indexOf("?");
    const base = q < 0 ? h : h.slice(0, q);
    const i = HASHES.indexOf(base);
    if (i >= 0) select(i, false);
    if (base === "#log" && setLogSearch(q < 0 ? "" : h.slice(q + 1))) {
      invalidate("log");   // never show entries of the previous search under the new one
      poll("log");
    }
  }
  window.addEventListener("hashchange", fromHash);
  fromHash();

  radioUnknown(); // fail-safe state until the first radio view arrives
  logUnavailable(null); // and until the first log view arrives
  spectrumUnavailable(null); // and until the first spectrum view arrives
  academyUnavailable(null); // and until the first academy view arrives
  identityUnavailable(null); // and until the first identity view arrives
  for (const key of Object.keys(FEEDS)) {
    poll(key);
    setInterval(() => poll(key), FEEDS[key].every);
  }
  setInterval(paint, 1000);
  paint();
})();
