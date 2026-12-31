# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""COMMAND DECK module manifest (#49): GET /v0/deck/modules.

Contract ``borg.deck-modules`` version 1. One entry per workspace of the
roadmap in docs/COMMAND_DECK.md; a test keeps both in step.

Every ``route``, ``health`` and ``sources`` value is a relative URL reference
against the *core root*, i.e. the URL a reverse proxy maps its prefix to (the
manifest itself is ``v0/deck/modules`` below that root). No value contains a
scheme, host or leading slash, so the manifest stays valid under any prefix.

``state``:
  * ``available``: a read-only view exists in this build.
  * ``planned``: on the roadmap only; nothing of it is implemented.
  * ``offline``: implemented, but its data source cannot be read right now
    (ASSIMILATION: upstream registry unreadable; RADIO: no rig backend;
    LOG: no logbook configured, or it cannot be read; SPECTRUM / DSP: no
    spectrum source configured, or it gives no spectrum).
``role`` is the identity role (#51) a module needs. The deck has no login yet
and docs/IDENTITY.md maps no role to a deck module, so it is null everywhere.
"""
from __future__ import annotations

import re

CONTRACT = "borg.deck-modules"
VERSION = 1
STATES = ("available", "planned", "offline")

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
)
# Version of an available view = version of the read-only view contract it shows.
_VIEW_VERSION = "0.1"


def manifest(offline: frozenset | set = frozenset()) -> dict:
    """The manifest; ids in ``offline`` are reported as offline (only
    implemented modules can be offline)."""
    modules = []
    for mid, title, issues, route, sources in _MODULES:
        implemented = route is not None
        state = ("offline" if mid in offline else "available") if implemented else "planned"
        modules.append({
            "id": mid, "title": title, "state": state, "route": route,
            "version": _VIEW_VERSION if implemented else None,
            "health": "health" if implemented else None,
            "sources": list(sources), "issues": list(issues), "role": None,
        })
    # read_only: nothing in this build of the deck can trigger an action.
    return {"contract": CONTRACT, "version": VERSION, "relative_to": "core-root",
            "read_only": True, "modules": modules}


# -- workspace descriptors (borg.deck-workspace 1, #275) ----------------------
# Machine-readable layout and state of one workspace: which read-only sources it
# polls, which panels and fields it shows (a JSON pointer into the source), the
# fail-safe state and the actions it lists, all disabled. Schema:
# contracts/deck-workspace.v1.schema.json; validate_workspace() enforces it.
# RADIO, LOG and SPECTRUM have one.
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
                 "contract_version": "0.1", "every_ms": 10000}],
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
WORKSPACES = {"radio": RADIO_WORKSPACE, "log": LOG_WORKSPACE, "spectrum": SPECTRUM_WORKSPACE}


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
