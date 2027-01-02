# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""COMMAND DECK module manifest (#49): GET /v0/deck/modules.

Contract ``borg.deck-modules`` version 2 (schema contracts/deck-modules.v2.schema.json,
validator validate_manifest). One entry in ``modules`` per workspace of the roadmap
in docs/COMMAND_DECK.md; a test keeps both in step. ``functions`` lists existing
functions without a deck view of their own (CLI, separate application, document).

Every ``route``, ``health`` and ``sources`` value is a relative URL reference
against the *core root*, i.e. the URL a reverse proxy maps its prefix to (the
manifest itself is ``v0/deck/modules`` below that root). No value contains a
scheme, host or leading slash, so the manifest stays valid under any prefix.
The only absolute URL is the optional RX Monitor link (``rx_monitor.url``), set
by the operator with --rx-monitor-url; the deck shows it as a plain link and
neither reads nor proxies it.

``state`` (unchanged from version 1):
  * ``available``: a read-only view exists in this build.
  * ``planned``: on the roadmap only; nothing of it is implemented.
  * ``offline``: implemented, but its data source is not configured or cannot be
    read right now (ASSIMILATION: upstream registry unreadable; RADIO: no rig
    backend; LOG: no logbook configured, or it cannot be read; SPECTRUM / DSP:
    no spectrum source configured, or it gives no spectrum; IDENTITY: no identity
    source configured, or it cannot be read).

``data`` (new in version 2) is what the view really shows, derived from the
running configuration and the answer of its source at the time of the request:
  * ``live``: real data, read now from its source (registry with an authenticated
    node, repository register files, a rigctld that answered, a readable logbook).
  * ``simulation``: the source answered, but its data is simulated (simulated
    nodes, synthetic or recorded spectrum, the in-memory identity layer).
  * ``offline``: no source configured, or it did not answer.
  * ``planned``: nothing is implemented.
An implemented module without an observation is ``offline``: nothing is ever
``live`` without a source that answered.

``role`` is the identity role (#51) a module needs. The deck has no login yet
and docs/IDENTITY.md maps no role to a deck module, so it is null everywhere.
"""
from __future__ import annotations

import re
from urllib.parse import urlsplit

CONTRACT = "borg.deck-modules"
VERSION = 2
STATES = ("available", "planned", "offline")
DATA_STATES = ("live", "simulation", "offline", "planned")
HEALTH_STATES = ("ok", "degraded", "unavailable")
FUNCTION_STATUSES = ("external", "tool", "simulation", "planned")
FUNCTION_KINDS = ("application", "cli", "library", "data", "design")
POINTER_KINDS = ("cli", "doc", "view", "link")
EVIDENCE_KINDS = ("issue", "pr")
MANIFEST_KEYS = ("contract", "version", "relative_to", "read_only", "modules", "functions",
                 "rx_monitor")
MODULE_KEYS = ("id", "title", "state", "route", "version", "health", "sources", "issues", "role",
               "data", "contract", "health_state", "stale", "what", "missing", "evidence")
OBSERVATION_KEYS = ("data", "health_state", "stale", "what", "missing")
FUNCTION_KEYS = ("id", "title", "status", "kind", "what", "pointers", "missing", "evidence",
                 "issues", "view", "link")
RX_MONITOR_KEYS = ("configured", "url", "note")
MAX_URL = 2048

# (id, title, depends on issues, route, sources). Built from the roadmap table in
# docs/COMMAND_DECK.md; only rows marked "done" there have a route.
# A module may also list its workspace descriptor (borg.deck-workspace) as a source.
_MODULES = (
    ("nodes-system", "NODES / SYSTEM", (2, 4, 22, 23, 24), "ui/#nodes", ("v0/snapshot",)),
    ("release-gates", "RELEASE GATES", (5, 17), "ui/#gates", ("v0/gates",)),
    ("assimilation", "ASSIMILATION", (46,), "ui/#assimilation", ("v0/upstream",)),
    ("radio", "RADIO", (6, 7, 10, 11), "ui/#radio", ("v0/radio", "v0/deck/workspaces/radio")),
    ("spectrum-dsp", "SPECTRUM / DSP", (9, 11, 15, 46), "ui/#spectrum",
     ("v0/spectrum", "v0/deck/workspaces/spectrum")),
    ("antenna", "ANTENNA", (5, 8, 14), None, ()),
    ("digital", "DIGITAL", (9, 19, 20, 46), None, ()),
    ("lab", "LAB", (15, 39), None, ()),
    ("world", "WORLD", (46,), None, ()),
    ("log", "LOG", (31, 18), "ui/#log", ("v0/log", "v0/deck/workspaces/log")),
    ("intelligence", "INTELLIGENCE", (19, 20), None, ()),
    ("shell", "Shell", (46,), None, ()),
    ("identity", "IDENTITY", (51, 24), "ui/#identity",
     ("v0/identity", "v0/deck/workspaces/identity")),
)
# Version of an available view = version of the read-only view contract it shows.
_VIEW_VERSION = "0.1"
# id -> (view contract, what a planned module would show, evidence)
_DETAILS = {
    "nodes-system": ("borg.core.registry-snapshot", None, (("pr", 55), ("pr", 239))),
    "release-gates": ("borg.core.gates-view", None, (("pr", 55),)),
    "assimilation": ("borg.core.upstream-view", None, (("pr", 55), ("pr", 294))),
    "radio": ("borg.core.radio-view", None, (("pr", 297),)),
    "spectrum-dsp": ("borg.core.spectrum-view", None, (("pr", 301),)),
    "antenna": (None, "rotor set/actual, tuner/switch, SWR and interlocks (mock actuators only)",
                (("issue", 49),)),
    "digital": (None, "decoders, audio routing, packet/APRS (no automatic transmission)",
                (("issue", 49),)),
    "lab": (None, "scope, FFT, VNA, calibration", (("issue", 49),)),
    "world": (None, "DX map, propagation, cluster, locator/great circle", (("issue", 49),)),
    "log": ("borg.core.log-view", None, (("pr", 299),)),
    "intelligence": (None, "assistance and analysis (no AI TX authority)", (("issue", 49),)),
    "shell": (None, "docking, tabs, versioned layouts and presets", (("issue", 49),)),
    "identity": ("borg.core.identity-view", None, (("pr", 314),)),
}


def _ev(pairs) -> list:
    return [{"kind": k, "number": n} for k, n in pairs]


def _obs(data, health, what, missing=None, stale=False) -> dict:
    return {"data": data, "health_state": health, "stale": stale, "what": what, "missing": missing}


# -- observations: data status derived from what a source answered -----------
# Pure functions of the views the core builds anyway, so they are tested without a
# server. None of them returns "live" unless the source answered with real data.

def nodes_observation(snapshot: dict, authenticated) -> dict:
    """``snapshot``: borg.core.registry-snapshot; ``authenticated``: module ids that
    registered through the signed node endpoint (not simulated in-process)."""
    mods = [m for m in snapshot.get("modules", []) if isinstance(m, dict)]
    ok = [m["id"] for m in mods if m.get("health") == "ok"]
    real = [i for i in ok if i in authenticated]
    stale = any(m.get("health") == "stale" for m in mods)
    probs = len(snapshot.get("problems") or [])
    what = (f"{len(mods)} registered modules ({len(ok)} with current heartbeat, "
            f"{len(real)} from authenticated nodes), {probs} problems")
    health = "unavailable" if not ok else "degraded" if probs else "ok"
    if real:
        return _obs("live", health, what, None, stale)
    if ok:
        return _obs("simulation", health, what + "; all current modules are simulated",
                    "an authenticated node (--node-keys) with a current heartbeat", stale)
    return _obs("offline", health, what, "a registered node with a current heartbeat", stale)


def gates_observation(gates_view: dict) -> dict:
    gates = gates_view.get("gates") or []
    opened = sum(1 for g in gates if g.get("open") is True)
    if gates_view.get("register_valid") is not True:
        return _obs("offline", "degraded", f"register missing or invalid: all {len(gates)} gates "
                    "shown closed", "a valid release-gate register (docs/RELEASE_GATES.md)")
    what = (f"{len(gates)} gates of the register, all closed" if not opened else
            f"{len(gates)} gates of the register, {opened} open (precondition only)")
    return _obs("live", "ok", what)


def assimilation_observation(code: int, upstream_view: dict) -> dict:
    if code != 200:
        return _obs("offline", "unavailable", "upstream registry unreadable",
                    "a readable contracts/upstream-registry.v1.json")
    entries = upstream_view.get("entries") or []
    ok = sum(1 for e in entries if e.get("may_integrate") is True)
    probs = len(upstream_view.get("problems") or [])
    return _obs("live", "degraded" if probs else "ok",
                f"{len(entries)} upstream entries, {ok} pass the reuse gate, {probs} problems")


def _k1_line(k1) -> str:
    if isinstance(k1, dict) and k1.get("available") is True:
        return f"{len(k1.get('images') or [])} saved K1 clone images listed (sha256 only)"
    return "no K1 clone image list"


def radio_observation(radio: dict) -> dict:
    """``radio``: borg.core.radio-view. Live only when a rigctld backend answered;
    the K1 image list only adds a line to ``what``, it never sets data or health."""
    be = radio.get("backend") or {}
    if be.get("status") == "ok" and be.get("kind") == "rigctld":
        return _obs("live", "ok", f"rig state as reported by rigctld: {radio.get('display_state')}"
                    f"; every action disabled; {_k1_line(radio.get('k1_image'))}",
                    None)
    if be.get("kind") == "none" or be.get("status") == "none":
        return _obs("offline", "unavailable", "UNKNOWN/RX: no rig backend configured",
                    "rig backend: --rigctld-port with a rigctld on 127.0.0.1 and a connected rig")
    return _obs("offline", "unavailable", "UNKNOWN/RX: the rig backend did not answer",
                f"an answer from the rig backend (error: {be.get('error') or 'unknown'})")


def log_observation(log: dict) -> dict:
    """``log``: borg.core.log-view."""
    if log.get("available") is True:
        return _obs("live", "ok", f"{log.get('total')} logbook entries (schema {log.get('schema')}), "
                    "read-only; latest entries, counts, DXCC hints")
    src = log.get("source") or {}
    if src.get("status") == "none":
        return _obs("offline", "unavailable", "UNAVAILABLE/RX: no logbook configured",
                    "logbook: --logbook PATH (readable SQLite logbook, #31)")
    return _obs("offline", "unavailable", "UNAVAILABLE/RX: the logbook cannot be read",
                f"a readable logbook (error: {src.get('error') or 'unknown'})")


def spectrum_observation(spectrum: dict) -> dict:
    """``spectrum``: borg.core.spectrum-view. Never live: only simulation sources exist."""
    be = spectrum.get("backend") or {}
    if spectrum.get("available") is True and spectrum.get("source") == "simulation":
        kind = {"synthetic": "synthetic test tones",
                "iq-file": "the start of a recorded IQ file"}.get(be.get("kind"), "a simulation source")
        return _obs("simulation", "ok", f"one power spectrum of {kind} "
                    f"({spectrum.get('bin_count')} bins), not the receiver now",
                    "a live receiver or SDR source (none exists in this build)")
    if be.get("status") == "none":
        return _obs("offline", "unavailable", "UNAVAILABLE/RX: no spectrum source configured",
                    "spectrum source: --spectrum-sim or --spectrum-iq FILE")
    return _obs("offline", "unavailable", "UNAVAILABLE/RX: the spectrum source gives no spectrum",
                f"a working spectrum source (error: {be.get('error') or 'unknown'})")


def identity_observation(identity: dict) -> dict:
    """``identity``: borg.core.identity-view. Never live: the identity layer is in
    memory only; without a source (the command line passes none) it is offline."""
    be = identity.get("backend") or {}
    if identity.get("available") is True and identity.get("source") == "simulation":
        c = identity.get("counts") or {}
        return _obs("simulation", "ok", f"in-memory identity state: {c.get('users')} users, "
                    f"{c.get('leases')} leases, {c.get('sessions')} training sessions, read-only; "
                    "no TX, PTT or motion permission",
                    "a persistent identity source for the core and a deck login (#51, #24)")
    if be.get("status") == "none":
        return _obs("offline", "unavailable", "UNAVAILABLE/RX: no identity source configured",
                    "identity source: CoreServer(identity=IdentitySource(...)); the command "
                    "line passes none (#51)")
    return _obs("offline", "unavailable", "UNAVAILABLE/RX: the identity source cannot be read",
                f"a readable identity source (error: {be.get('error') or 'unknown'})")


# -- functions without a deck view of their own --------------------------------
def _fn(fid, title, status, kind, what, pointers, missing, evidence, issues, view=None):
    return {"id": fid, "title": title, "status": status, "kind": kind, "what": what,
            "pointers": [{"kind": k, "ref": r} for k, r in pointers], "missing": missing,
            "evidence": _ev(evidence), "issues": list(issues), "view": view, "link": None}


_K1_EVIDENCE = "bench evidence on the real radio (#6 is merged, awaiting evidence)"


def _k1_missing(k1) -> str:
    """``missing`` of the k1-clone function from the RADIO view's ``k1_image``."""
    if not isinstance(k1, dict) or (k1.get("source") or {}).get("status") == "none":
        return f"{_K1_EVIDENCE}; --radio-images DIR not configured, so RADIO lists no images"
    if k1.get("available") is not True:
        return (f"{_K1_EVIDENCE}; the image directory cannot be read "
                f"(error: {(k1.get('source') or {}).get('error') or 'unknown'})")
    return (f"{_K1_EVIDENCE}; RADIO lists {len(k1.get('images') or [])} saved images "
            "read-only (sha256 only)")


_ACADEMY_OPEN = "a supervisor console (#52) and trainee sessions with a login (#51)"


def _academy_missing(academy) -> str:
    """``missing`` of the academy-scenarios function from the ACADEMY view."""
    if not isinstance(academy, dict):
        return f"{_ACADEMY_OPEN}; the ACADEMY view was not observed"
    if academy.get("available") is not True:
        return (f"{_ACADEMY_OPEN}; the scenario directory cannot be read "
                f"(error: {(academy.get('backend') or {}).get('error') or 'unknown'})")
    return (f"{_ACADEMY_OPEN}; ACADEMY lists {len(academy.get('scenarios') or [])} scenarios "
            f"read-only ({academy.get('invalid')} invalid not shown)")


_FUNCTIONS = (
    _fn("rx-monitor", "RX Monitor", "external", "application",
        "receive audio, level and waterfall in the browser; K1 clone panel; its own "
        "application with its own authorisation, not read by the deck",
        (("cli", "python3 tools/rx_monitor.py --help"), ("doc", "docs/AUDIO.md")),
        None, (("pr", 125), ("pr", 282)), (20, 6, 23)),
    _fn("k1-clone", "K1 clone (UV-5R)", "tool", "cli",
        "read the radio's memory as a raw clone image through the RX Monitor clone panel; "
        "decode and diff images offline",
        (("cli", "python3 tools/radio_image.py IMAGE.img [--diff NEW.img]"),
         ("doc", "docs/UPSTREAM.md"), ("doc", "docs/radio/CLONE_TRACE.md")),
        _k1_missing(None),
        (("pr", 273), ("pr", 282)), (6, 207, 252), "radio"),
    _fn("logbook-cli", "Logbook CLI", "tool", "cli",
        "add, list, import, export, back up and confirm logbook entries; the LOG view reads "
        "the same logbook read-only",
        (("cli", "PYTHONPATH=src python3 -m borg.logbook --db PATH list"),
         ("doc", "docs/LOGBOOK.md")),
        None, (("pr", 288), ("pr", 290)), (31,), "log"),
    _fn("academy-scenarios", "Academy scenarios", "simulation", "library",
        "synthetic training scenarios replayed against a simulated rig and logbook in memory; "
        "TX/PTT on real hardware is refused; listed read-only in the ACADEMY tab",
        (("view", "ui/#academy"), ("doc", "docs/ACADEMY.md")), _academy_missing(None),
        (("pr", 265), ("pr", 296)), (52,)),
    _fn("rf-meter-design", "RF meter design", "planned", "design",
        "design basis only: block diagram, band matrix, BOM status, risk and power budget; "
        "measurement math tested offline",
        (("doc", "docs/RF_METER_DESIGN.md"), ("doc", "docs/RF_METER.md")),
        "hardware: no module is built; stage B/C measurements (#191)",
        (("pr", 289),), (191,)),
    _fn("node-profiles", "Node profiles", "tool", "cli",
        "document check of ESP32 node profiles (buses, peripherals, MQTT topics, discovery); "
        "no firmware reads them yet",
        (("cli", "python3 tools/check_node_profile.py hardware/nodes/*.json"),
         ("doc", "docs/NODE_PROFILES.md")),
        "firmware and an MQTT broker (ADR needed); wiring on the bench",
        (("pr", 298),), (276,)),
    _fn("identity-layer", "Identity layer", "simulation", "library",
        "users, roles, licences, callsign leases, deny by default; in memory only; shown "
        "read-only in the IDENTITY tab when an identity source is passed (none from the "
        "command line)",
        (("view", "ui/#identity"), ("doc", "docs/IDENTITY.md")),
        "a persistent identity source for the core and a deck login (#51, #24)",
        (("pr", 263), ("pr", 285), ("pr", 314)), (51,), "identity"),
    _fn("upstream-registry", "Upstream registry", "tool", "data",
        "registry of upstream projects with licence and reuse gate; shown read-only in "
        "ASSIMILATION",
        (("view", "ui/#assimilation"), ("doc", "docs/UPSTREAM.md")),
        None, (("pr", 294),), (46,), "assimilation"),
    _fn("radio-watch", "Radio watch ledger and alerts", "tool", "library",
        "per-channel observed, active and silent time and measurement gaps from watch "
        "records; local alerts for rare callsigns and unusual activity with a duplicate "
        "filter; nothing is sent; tested on synthetic data only",
        (("doc", "docs/radio/WATCH_LEDGER.md"), ("doc", "docs/radio/LOCAL_ALERTS.md")),
        "a receiver feed of spans and activity; the bench test window of #252",
        (("pr", 340), ("pr", 343)), (252,)),
    _fn("repeater-ident", "Repeater identification", "tool", "library",
        "compares CW decode events with the expected repeater ids (observed, candidate, "
        "conflict, unknown), sums up repetition and support over time and gives the role "
        "of callsign candidates; only the operator confirms",
        (("doc", "docs/CW_RX.md"), ("doc", "docs/FIRST_CONTACT_RX.md")),
        "a real repeater id with the state observed on K1 recordings; a comparison with "
        "Fldigi",
        (("pr", 182), ("pr", 336), ("pr", 344)), (20,)),
)


def check_link_url(url) -> str:
    """The RX Monitor link: an absolute http or https URL with a host and without
    credentials or unsafe characters. Returns it unchanged; raises ValueError."""
    if not isinstance(url, str) or not url:
        raise ValueError("must be a non-empty string")
    if len(url) > MAX_URL:
        raise ValueError(f"longer than {MAX_URL} characters")
    if any(not (0x21 <= ord(c) <= 0x7e) or c in '"<>\\`{}|^' for c in url):
        raise ValueError("contains spaces, control, non-ASCII or unsafe characters")
    parts = urlsplit(url)
    if parts.scheme.lower() not in ("http", "https"):
        raise ValueError("only http and https URLs are allowed")
    if "@" in parts.netloc or parts.username is not None or parts.password is not None:
        raise ValueError("credentials in the URL are not allowed")
    if not parts.hostname:
        raise ValueError("needs a host")
    try:
        parts.port
    except ValueError:
        raise ValueError("invalid port") from None
    return url


def manifest(offline: frozenset | set = frozenset(), observations: dict | None = None,
             rx_monitor_url: str | None = None, k1_image: dict | None = None,
             academy: dict | None = None) -> dict:
    """The manifest. ids in ``offline`` get ``state`` offline (only implemented
    modules can be offline); ``observations`` maps module id -> observation (see
    the *_observation functions). An implemented module without one is reported
    with data offline. ``rx_monitor_url`` is checked with check_link_url.
    ``k1_image`` (the RADIO view's, borg.core.k1_images) only sets ``missing``
    of the k1-clone function; its status stays ``tool``. ``academy`` (the ACADEMY
    view, borg.core.academy-view) only sets ``missing`` of the academy-scenarios
    function; its status stays ``simulation``."""
    observations = observations or {}
    url = check_link_url(rx_monitor_url) if rx_monitor_url is not None else None
    modules = []
    for mid, title, issues, route, sources in _MODULES:
        implemented = route is not None
        state = ("offline" if mid in offline else "available") if implemented else "planned"
        contract, planned_what, evidence = _DETAILS[mid]
        if not implemented:
            obs = _obs("planned", None, f"planned: {planned_what}",
                       "implementation (depends on " + ", ".join(f"#{i}" for i in issues) + ")")
        else:
            obs = observations.get(mid) or _obs("offline", None, "not observed by this core",
                                                 "an observation of the data source")
        modules.append({
            "id": mid, "title": title, "state": state, "route": route,
            "version": _VIEW_VERSION if implemented else None,
            "health": "health" if implemented else None,
            "sources": list(sources), "issues": list(issues), "role": None,
            "data": obs["data"], "contract": contract, "health_state": obs["health_state"],
            "stale": obs["stale"], "what": obs["what"], "missing": obs["missing"],
            "evidence": _ev(evidence),
        })
    functions = [dict(f, pointers=[dict(p) for p in f["pointers"]],
                      evidence=[dict(e) for e in f["evidence"]], issues=list(f["issues"]))
                 for f in _FUNCTIONS]
    for f in functions:
        if f["id"] == "rx-monitor":
            f["link"] = url
            f["missing"] = None if url else "--rx-monitor-url not configured"
            if url:
                f["pointers"].append({"kind": "link", "ref": url})
        elif f["id"] == "k1-clone":
            f["missing"] = _k1_missing(k1_image)
        elif f["id"] == "academy-scenarios":
            f["missing"] = _academy_missing(academy)
    # read_only: nothing in this build of the deck can trigger an action.
    return {"contract": CONTRACT, "version": VERSION, "relative_to": "core-root",
            "read_only": True, "modules": modules, "functions": functions,
            "rx_monitor": {"configured": url is not None, "url": url,
                           "note": "separate application with its own authorisation; the deck "
                                   "links to it and neither reads nor proxies it"}}


def validate_manifest(d) -> list:
    """Errors of a borg.deck-modules 2 manifest; [] when valid. Also enforces the
    rule that a planned module has data planned and an offline one is never live."""
    errors: list = []
    if not _keys(d, MANIFEST_KEYS, "manifest", errors):
        return errors
    if d["contract"] != CONTRACT:
        errors.append("contract: expected borg.deck-modules")
    if d["version"] != VERSION or isinstance(d["version"], bool):
        errors.append("version: unsupported (expected 2)")
    if d["relative_to"] != "core-root":
        errors.append("relative_to: must be core-root")
    if d["read_only"] is not True:
        errors.append("read_only: must be true")
    ids = set()
    for i, m in enumerate(d["modules"] if isinstance(d["modules"], list) else []):
        w = f"modules[{i}]"
        if not _keys(m, MODULE_KEYS, w, errors):
            continue
        if not _ident(m["id"]) or m["id"] in ids:
            errors.append(f"{w}.id: invalid or duplicate")
        ids.add(m["id"])
        if m["state"] not in STATES:
            errors.append(f"{w}.state: unsupported")
        if m["data"] not in DATA_STATES:
            errors.append(f"{w}.data: unsupported")
        if (m["state"] == "planned") != (m["data"] == "planned"):
            errors.append(f"{w}.data: planned exactly when state is planned")
        if m["state"] == "offline" and m["data"] == "live":
            errors.append(f"{w}.data: an offline module is never live")
        if m["health_state"] is not None and m["health_state"] not in HEALTH_STATES:
            errors.append(f"{w}.health_state: unsupported")
        if m["data"] == "live" and m["health_state"] not in ("ok", "degraded"):
            errors.append(f"{w}.health_state: live data needs a source that answered")
        if not isinstance(m["stale"], bool):
            errors.append(f"{w}.stale: must be a boolean")
        if not (isinstance(m["what"], str) and m["what"]):
            errors.append(f"{w}.what: must be a non-empty string")
        if m["missing"] is not None and not (isinstance(m["missing"], str) and m["missing"]):
            errors.append(f"{w}.missing: must be null or a non-empty string")
        if m["data"] in ("offline", "planned") and m["missing"] is None:
            errors.append(f"{w}.missing: required when data is offline or planned")
        for ref in [m["route"], m["health"]] + list(m["sources"] or []):
            if ref is not None and not _rel_ok(ref):
                errors.append(f"{w}: {ref!r} is not a relative reference")
        errors.extend(f"{w}.evidence: {e}" for e in _evidence_errors(m["evidence"]))
    if not isinstance(d["modules"], list) or not d["modules"]:
        errors.append("modules: must be a non-empty list")
    fids = set()
    for i, f in enumerate(d["functions"] if isinstance(d["functions"], list) else []):
        w = f"functions[{i}]"
        if not _keys(f, FUNCTION_KEYS, w, errors):
            continue
        if not _ident(f["id"]) or f["id"] in fids or f["id"] in ids:
            errors.append(f"{w}.id: invalid or duplicate")
        fids.add(f["id"])
        if f["status"] not in FUNCTION_STATUSES:
            errors.append(f"{w}.status: unsupported")
        if f["kind"] not in FUNCTION_KINDS:
            errors.append(f"{w}.kind: unsupported")
        if not (isinstance(f["what"], str) and f["what"]):
            errors.append(f"{w}.what: must be a non-empty string")
        ptrs = f["pointers"]
        if not (isinstance(ptrs, list) and ptrs and all(
                isinstance(p, dict) and set(p) == {"kind", "ref"} and p["kind"] in POINTER_KINDS
                and isinstance(p["ref"], str) and p["ref"] for p in ptrs)):
            errors.append(f"{w}.pointers: non-empty list of {{kind, ref}}")
        if f["view"] is not None and f["view"] not in ids:
            errors.append(f"{w}.view: not a module id")
        if f["link"] is not None:
            try:
                check_link_url(f["link"])
            except ValueError as e:
                errors.append(f"{w}.link: {e}")
        errors.extend(f"{w}.evidence: {e}" for e in _evidence_errors(f["evidence"]))
    if not isinstance(d["functions"], list):
        errors.append("functions: must be a list")
    rx = d["rx_monitor"]
    if _keys(rx, RX_MONITOR_KEYS, "rx_monitor", errors):
        if rx["configured"] is not (rx["url"] is not None):
            errors.append("rx_monitor.configured: true exactly when url is set")
        if rx["url"] is not None:
            try:
                check_link_url(rx["url"])
            except ValueError as e:
                errors.append(f"rx_monitor.url: {e}")
    return errors


def _evidence_errors(ev) -> list:
    if not (isinstance(ev, list) and ev and all(
            isinstance(e, dict) and set(e) == {"kind", "number"} and e["kind"] in EVIDENCE_KINDS
            and isinstance(e["number"], int) and not isinstance(e["number"], bool)
            and e["number"] > 0 for e in ev)):
        return ["must be a non-empty list of {kind: issue|pr, number}"]
    return []


# -- workspace descriptors (borg.deck-workspace 1, #275) ----------------------
# Machine-readable layout and state of one workspace: which read-only sources it
# polls, which panels and fields it shows (a JSON pointer into the source), the
# fail-safe state and the actions it lists, all disabled. Schema:
# contracts/deck-workspace.v1.schema.json; validate_workspace() enforces it.
# RADIO, LOG, SPECTRUM, ACADEMY and IDENTITY have one.
WORKSPACE_CONTRACT = "borg.deck-workspace"
WORKSPACE_VERSION = 1
WORKSPACE_KEYS = ("contract", "version", "id", "title", "stage", "read_only", "route", "issues",
                  "sources", "fail_safe", "layout", "actions")
SOURCE_KEYS = ("id", "path", "contract", "contract_version", "every_ms")
PANEL_KEYS = ("id", "title", "fields")
FIELD_KEYS = ("id", "label", "source", "pointer", "format")
ACTION_KEYS = ("id", "label", "kind", "enabled")
FIELD_FORMATS = ("text", "hz", "table", "object")
ACTION_KINDS = ("tx", "tune", "write")
LAYOUT_KINDS = ("stack",)
STAGES = ("A",)
_ID = re.compile(r"^[a-z][a-z0-9-]*$")


def _field(fid, label, pointer, fmt="text", source="radio"):
    return {"id": fid, "label": label, "source": source, "pointer": pointer, "format": fmt}


def _lfield(fid, label, pointer, fmt="text"):
    return _field(fid, label, pointer, fmt, source="log")


RADIO_WORKSPACE = {
    "contract": WORKSPACE_CONTRACT, "version": WORKSPACE_VERSION, "id": "radio", "title": "RADIO",
    "stage": "A", "read_only": True, "route": "ui/#radio", "issues": [275, 6, 207, 252, 5, 17],
    "sources": [{"id": "radio", "path": "v0/radio", "contract": "borg.core.radio-view",
                 "contract_version": "0.1", "every_ms": 2000}],
    "fail_safe": {"display_state": "UNKNOWN/RX", "tx_authority": False},
    "layout": {"kind": "stack", "panels": [
        {"id": "radio-rig", "title": "Rig state (as reported)", "fields": [
            _field("state", "State", "/display_state"),
            _field("frequency", "Frequency", "/rig/frequency_hz", "hz"),
            _field("mode", "Mode", "/rig/mode"),
            _field("passband", "Passband", "/rig/passband_hz", "hz"),
            _field("ptt", "PTT (reported)", "/rig/ptt"),
            _field("backend", "Backend", "/backend"),
            _field("authority", "TX authority", "/tx_authority"),
        ]},
        {"id": "radio-gates", "title": "Release gates (hf-tx)", "fields": [
            _field("gates", "Gates", "/gates", "table")]},
        {"id": "radio-k1", "title": "K1 clone image", "fields": [
            _field("k1", "K1 clone image", "/k1_image", "object")]},
        {"id": "radio-actions", "title": "Actions (all disabled)", "fields": [
            _field("actions", "Actions", "/actions", "table")]},
    ]},
    "actions": [{"id": "ptt", "label": "PTT / key transmitter", "kind": "tx", "enabled": False},
                {"id": "tune", "label": "Set frequency / mode", "kind": "tune", "enabled": False},
                {"id": "clone-write", "label": "Write K1 clone image", "kind": "write",
                 "enabled": False}],
}
# LOG (#275, #31): latest logbook entries with DXCC hint and counts; no write path.
LOG_WORKSPACE = {
    "contract": WORKSPACE_CONTRACT, "version": WORKSPACE_VERSION, "id": "log", "title": "LOG",
    "stage": "A", "read_only": True, "route": "ui/#log", "issues": [275, 31, 18],
    "sources": [{"id": "log", "path": "v0/log", "contract": "borg.core.log-view",
                 "contract_version": "0.4", "every_ms": 10000}],
    "fail_safe": {"display_state": "UNAVAILABLE/RX", "tx_authority": False},
    "layout": {"kind": "stack", "panels": [
        {"id": "log-status", "title": "Logbook", "fields": [
            _lfield("state", "State", "/display_state"),
            _lfield("source", "Source", "/source", "object"),
            _lfield("schema", "Schema", "/schema"),
            _lfield("total", "Entries", "/total"),
            _lfield("page", "Page (offset, limit)", "/offset"),
        ]},
        {"id": "log-entries", "title": "Latest entries", "fields": [
            _lfield("entries", "Entries", "/entries", "table")]},
        {"id": "log-counts", "title": "Counts (whole logbook)", "fields": [
            _lfield("band", "By band", "/counts/band", "table"),
            _lfield("mode", "By mode", "/counts/mode", "table"),
            _lfield("kind", "By kind", "/counts/kind", "table"),
            _lfield("country", "By country", "/counts/country", "table"),
            _lfield("dxcc", "By DXCC check", "/counts/dxcc_check", "table"),
        ]},
        {"id": "log-actions", "title": "Actions (all disabled)", "fields": [
            _lfield("actions", "Actions", "/actions", "table")]},
    ]},
    "actions": [{"id": "confirm-qso", "label": "Confirm QSO", "kind": "write", "enabled": False},
                {"id": "correct", "label": "Correct entry", "kind": "write", "enabled": False},
                {"id": "import-adif", "label": "Import ADIF", "kind": "write", "enabled": False}],
}

def _sfield(fid, label, pointer, fmt="text"):
    return _field(fid, label, pointer, fmt, source="spectrum")


# SPECTRUM (#275, #9, #11, #15, #46): one power spectrum of a simulation source
# (synthetic or recorded IQ file); no live source exists. No tune or record path.
SPECTRUM_WORKSPACE = {
    "contract": WORKSPACE_CONTRACT, "version": WORKSPACE_VERSION, "id": "spectrum",
    "title": "SPECTRUM", "stage": "A", "read_only": True, "route": "ui/#spectrum",
    "issues": [275, 9, 11, 15, 46],
    "sources": [{"id": "spectrum", "path": "v0/spectrum", "contract": "borg.core.spectrum-view",
                 "contract_version": "0.1", "every_ms": 5000}],
    "fail_safe": {"display_state": "UNAVAILABLE/RX", "tx_authority": False},
    "layout": {"kind": "stack", "panels": [
        {"id": "spectrum-status", "title": "Spectrum source", "fields": [
            _sfield("state", "State", "/display_state"),
            _sfield("source", "Source kind", "/source"),
            _sfield("backend", "Backend", "/backend", "object"),
            _sfield("centre", "Centre", "/centre_hz", "hz"),
            _sfield("span", "Span", "/span_hz", "hz"),
            _sfield("resolution", "Bin width", "/bin_hz", "hz"),
            _sfield("timestamp", "Computed (UTC)", "/timestamp"),
            _sfield("peak", "Peak (information only)", "/peak", "object"),
        ]},
        {"id": "spectrum-plot", "title": "Power spectrum (dBFS)", "fields": [
            _sfield("bins", "Bins", "/bins", "table")]},
        {"id": "spectrum-actions", "title": "Actions (all disabled)", "fields": [
            _sfield("actions", "Actions", "/actions", "table")]},
    ]},
    "actions": [{"id": "tune-to-peak", "label": "Tune to peak", "kind": "tune", "enabled": False},
                {"id": "record", "label": "Record IQ", "kind": "write", "enabled": False}],
}


def _afield(fid, label, pointer, fmt="text"):
    return _field(fid, label, pointer, fmt, source="academy")


# ACADEMY (#52, #49): the shipped training scenarios and their demo runs, all
# simulation; no session, supervisor or record path.
ACADEMY_WORKSPACE = {
    "contract": WORKSPACE_CONTRACT, "version": WORKSPACE_VERSION, "id": "academy",
    "title": "ACADEMY", "stage": "A", "read_only": True, "route": "ui/#academy",
    "issues": [52, 51, 49],
    "sources": [{"id": "academy", "path": "v0/academy", "contract": "borg.core.academy-view",
                 "contract_version": "0.2", "every_ms": 30000}],
    "fail_safe": {"display_state": "UNAVAILABLE/RX", "tx_authority": False},
    "layout": {"kind": "stack", "panels": [
        {"id": "academy-status", "title": "Scenario directory", "fields": [
            _afield("state", "State", "/display_state"),
            _afield("source", "Source kind", "/source"),
            _afield("backend", "Backend", "/backend", "object"),
            _afield("contract", "Scenario format", "/scenario_contract"),
            _afield("files", "Files", "/files"),
            _afield("invalid", "Invalid (not shown)", "/invalid"),
        ]},
        {"id": "academy-scenarios", "title": "Scenarios and demo runs (simulation)", "fields": [
            _afield("scenarios", "Scenarios", "/scenarios", "table")]},
        {"id": "academy-actions", "title": "Actions (all disabled)", "fields": [
            _afield("actions", "Actions", "/actions", "table")]},
    ]},
    "actions": [{"id": "start-session", "label": "Start trainee session", "kind": "write",
                 "enabled": False},
                {"id": "supervise", "label": "Supervise a session", "kind": "write",
                 "enabled": False}],
}


def _ifield(fid, label, pointer, fmt="text"):
    return _field(fid, label, pointer, fmt, source="identity")


# IDENTITY (#51, #275): role counts, live leases and training sessions of the
# in-memory identity layer, read only; no login, lease or session path.
IDENTITY_WORKSPACE = {
    "contract": WORKSPACE_CONTRACT, "version": WORKSPACE_VERSION, "id": "identity",
    "title": "IDENTITY", "stage": "A", "read_only": True, "route": "ui/#identity",
    "issues": [51, 275, 49],
    "sources": [{"id": "identity", "path": "v0/identity", "contract": "borg.core.identity-view",
                 "contract_version": "0.1", "every_ms": 10000}],
    "fail_safe": {"display_state": "UNAVAILABLE/RX", "tx_authority": False},
    "layout": {"kind": "stack", "panels": [
        {"id": "identity-status", "title": "Identity source", "fields": [
            _ifield("state", "State", "/display_state"),
            _ifield("source", "Source kind", "/source"),
            _ifield("backend", "Backend", "/backend", "object"),
            _ifield("counts", "Counts", "/counts", "object"),
            _ifield("truncated", "Lists cut", "/truncated"),
        ]},
        {"id": "identity-roles", "title": "Roles (number of users)", "fields": [
            _ifield("roles", "Roles", "/roles", "table")]},
        {"id": "identity-leases", "title": "Active leases", "fields": [
            _ifield("leases", "Leases", "/leases", "table")]},
        {"id": "identity-sessions", "title": "Training sessions", "fields": [
            _ifield("sessions", "Sessions", "/sessions", "table")]},
        {"id": "identity-actions", "title": "Actions (all disabled)", "fields": [
            _ifield("actions", "Actions", "/actions", "table")]},
    ]},
    "actions": [{"id": "acquire-lease", "label": "Acquire a lease", "kind": "write",
                 "enabled": False},
                {"id": "release-lease", "label": "Release a lease", "kind": "write",
                 "enabled": False},
                {"id": "start-session", "label": "Start a training session", "kind": "write",
                 "enabled": False}],
}
WORKSPACES = {"radio": RADIO_WORKSPACE, "log": LOG_WORKSPACE, "spectrum": SPECTRUM_WORKSPACE,
              "academy": ACADEMY_WORKSPACE, "identity": IDENTITY_WORKSPACE}


def _rel_ok(ref) -> bool:
    return (isinstance(ref, str) and bool(ref) and not ref.startswith("/") and ".." not in ref
            and ":" not in ref.split("#")[0] and "//" not in ref)


def _keys(obj, keys, where, errors) -> bool:
    if not isinstance(obj, dict):
        errors.append(f"{where}: not an object")
        return False
    if set(obj) != set(keys):
        errors.append(f"{where}: keys must be exactly {sorted(keys)}")
        return False
    return True


def _ident(v) -> bool:
    return isinstance(v, str) and _ID.fullmatch(v) is not None


def validate_workspace(d) -> list:
    """Errors of a borg.deck-workspace 1 descriptor; [] when valid."""
    errors: list = []
    if not _keys(d, WORKSPACE_KEYS, "workspace", errors):
        return errors
    if d["contract"] != WORKSPACE_CONTRACT:
        errors.append("contract: expected borg.deck-workspace")
    if d["version"] != WORKSPACE_VERSION or isinstance(d["version"], bool):
        errors.append("version: unsupported (expected 1)")
    if not _ident(d["id"]):
        errors.append("id: must match ^[a-z][a-z0-9-]*$")
    if not (isinstance(d["title"], str) and d["title"]):
        errors.append("title: must be a non-empty string")
    if d["stage"] not in STAGES:
        errors.append("stage: only stage A workspaces exist")
    if d["read_only"] is not True:
        errors.append("read_only: must be true")
    if not _rel_ok(d["route"]):
        errors.append("route: must be a relative reference against the core root")
    if not (isinstance(d["issues"], list) and d["issues"]
            and all(isinstance(i, int) and not isinstance(i, bool) and i > 0 for i in d["issues"])):
        errors.append("issues: must be a non-empty list of issue numbers")
    fs = d["fail_safe"]
    if _keys(fs, ("display_state", "tx_authority"), "fail_safe", errors):
        if fs["tx_authority"] is not False:
            errors.append("fail_safe.tx_authority: must be false")
        if not (isinstance(fs["display_state"], str) and "RX" in fs["display_state"]):
            errors.append("fail_safe.display_state: must name RX")
    sources = set()
    if not (isinstance(d["sources"], list) and d["sources"]):
        errors.append("sources: must be a non-empty list")
    else:
        for i, s in enumerate(d["sources"]):
            w = f"sources[{i}]"
            if not _keys(s, SOURCE_KEYS, w, errors):
                continue
            if not _ident(s["id"]) or s["id"] in sources:
                errors.append(f"{w}.id: invalid or duplicate")
            sources.add(s["id"])
            if not (_rel_ok(s["path"]) and s["path"].startswith("v0/") and "#" not in s["path"]):
                errors.append(f"{w}.path: must be a relative v0/ API path")
            if not (isinstance(s["contract"], str) and s["contract"].startswith("borg.")):
                errors.append(f"{w}.contract: must be a borg.* contract")
            if not (isinstance(s["contract_version"], str) and s["contract_version"]):
                errors.append(f"{w}.contract_version: must be a string")
            ms = s["every_ms"]
            if not (isinstance(ms, int) and not isinstance(ms, bool) and 1000 <= ms <= 600000):
                errors.append(f"{w}.every_ms: must be 1000..600000")
    lay = d["layout"]
    ids = set()
    if _keys(lay, ("kind", "panels"), "layout", errors):
        if lay["kind"] not in LAYOUT_KINDS:
            errors.append("layout.kind: unsupported")
        if not (isinstance(lay["panels"], list) and lay["panels"]):
            errors.append("layout.panels: must be a non-empty list")
        else:
            for i, p in enumerate(lay["panels"]):
                w = f"layout.panels[{i}]"
                if not _keys(p, PANEL_KEYS, w, errors):
                    continue
                if not _ident(p["id"]) or p["id"] in ids:
                    errors.append(f"{w}.id: invalid or duplicate")
                ids.add(p["id"])
                if not (isinstance(p["title"], str) and p["title"]):
                    errors.append(f"{w}.title: must be a non-empty string")
                if not (isinstance(p["fields"], list) and p["fields"]):
                    errors.append(f"{w}.fields: must be a non-empty list")
                    continue
                fids = set()
                for j, f in enumerate(p["fields"]):
                    wf = f"{w}.fields[{j}]"
                    if not _keys(f, FIELD_KEYS, wf, errors):
                        continue
                    if not _ident(f["id"]) or f["id"] in fids:
                        errors.append(f"{wf}.id: invalid or duplicate")
                    fids.add(f["id"])
                    if f["source"] not in sources:
                        errors.append(f"{wf}.source: not a declared source")
                    if not (isinstance(f["pointer"], str) and f["pointer"].startswith("/")):
                        errors.append(f"{wf}.pointer: must be a JSON pointer")
                    if f["format"] not in FIELD_FORMATS:
                        errors.append(f"{wf}.format: unsupported")
                    if not (isinstance(f["label"], str) and f["label"]):
                        errors.append(f"{wf}.label: must be a non-empty string")
    if not isinstance(d["actions"], list):
        errors.append("actions: must be a list")
    else:
        aids = set()
        for i, a in enumerate(d["actions"]):
            w = f"actions[{i}]"
            if not _keys(a, ACTION_KEYS, w, errors):
                continue
            if not _ident(a["id"]) or a["id"] in aids:
                errors.append(f"{w}.id: invalid or duplicate")
            aids.add(a["id"])
            if a["kind"] not in ACTION_KINDS:
                errors.append(f"{w}.kind: unsupported")
            if a["enabled"] is not False:
                errors.append(f"{w}.enabled: must be false (stage A, read-only)")
            if not (isinstance(a["label"], str) and a["label"]):
                errors.append(f"{w}.label: must be a non-empty string")
    return errors
