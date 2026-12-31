# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""ACADEMY workspace data for the COMMAND DECK (#52, #49): GET /v0/academy.

Contract ``borg.core.academy-view`` 0.2. Stage A (ADR-0016): read-only.

The view lists the training scenarios shipped in ``contracts/academy-scenarios/``
(``borg.academy.scenario`` v1, docs/ACADEMY.md): id, title, emission, step
counts, maximum points and what each scenario trains. Each ``*.v1.json`` file is
loaded with the existing loader (``scenario.load``: strict JSON, TX/PTT refusal,
validation); a file that does not load, or repeats an id, is counted in
``invalid`` and not shown.

Demo run (reference run): ``view()`` takes reference actions per scenario id
from its caller (``demos``). The core loads the reference files
``borg.academy.reference`` v1 from ``contracts/academy-scenarios/reference/``
(``reference.load_dir``) and passes them. A ``reference.Reference`` is run only
when its ``scenario_sha256`` equals the sha256 of the scenario file bytes read
here; otherwise ``demo.status`` is ``stale`` and nothing is run. The actions are
replayed with ``scenario.run()`` in memory against the simulated rig and
logbook, and only the score is shown ("reference run: 9/9"). A plain list of
actions is replayed without the sha check (tests). ``demo.status`` is ``ok``,
``none`` (no reference), ``stale`` or ``invalid``. Nothing is recorded
(``scenario.record`` is never called), nothing is transmitted.

Everything is ``source`` ``"simulation"``. Fail safe: a missing or unreadable
directory, or any other error, gives ``available`` false, ``display_state``
``UNAVAILABLE/RX``, ``source`` ``"none"`` and no scenarios. Every action is
disabled with its reason: there is no session, supervisor or record path.
"""
from __future__ import annotations

import os

from borg.academy import reference, scenario

CONTRACT = "borg.core.academy-view"
VERSION = "0.2"
UNAVAILABLE_RX = "UNAVAILABLE/RX"
SIMULATION = "SIMULATION"
MAX_FILES = 100
SUFFIX = ".v1.json"
NO_DEMO = "no demo run: no reference actions (borg.academy.reference v1) for this scenario"
DECK_REASON = ("COMMAND DECK is read-only (stage A, #52): no training session, supervisor "
               "or record path")
ACTIONS = (
    ("start-session", "Start trainee session", "write"),
    ("supervise", "Supervise a session", "write"),
)
_ACTION_REASON = {
    "start-session": "trainee sessions need a login and a role (#51), not wired into the core",
    "supervise": "the supervisor console is still open (#52)",
}
# What a trainee step practises, in the order of TRAINEE_KINDS.
_TRAINS = {
    "tune": "tune the simulated rig",
    "mode": "set the mode",
    "ptt": "switch the simulated PTT",
    "say": "call, identify and give a report",
    "log": "write the log entry",
}
_DXCC = "DXCC check from the synthetic prefix table"


class AcademyUnavailable(Exception):
    """The scenario directory cannot be shown; the message is a short fixed reason."""


def _files(directory) -> list:
    """Names of the scenario files, sorted; raises when the directory cannot be read."""
    path = os.fspath(directory)
    if not os.path.isdir(path):
        raise AcademyUnavailable("scenario directory not found")
    with os.scandir(path) as it:
        names = sorted(e.name for e in it if e.name.endswith(SUFFIX))
    if len(names) > MAX_FILES:
        raise AcademyUnavailable(f"more than {MAX_FILES} scenario files")
    return names


def _trains(steps) -> list:
    kinds = {s["kind"] for s in steps}
    out = [_TRAINS[k] for k in scenario.TRAINEE_KINDS if k in kinds]
    if any(s["kind"] == "log" and s["expect"]["dxcc"] for s in steps):
        out.append(_DXCC)
    return out


def _no_run(status, reason) -> dict:
    return {"available": False, "status": status, "reason": reason, "source": "simulation",
            "recorded": False, "earned": None, "total": None, "score": None, "passed": None}


def _demo(sc, demo, data: bytes) -> dict:
    """``demo`` is None, a reference.Reference, a reference.Invalid or a list of actions;
    ``data`` are the scenario file bytes the scenario was loaded from."""
    if demo is None:
        return _no_run("none", NO_DEMO)
    if isinstance(demo, reference.Invalid):
        return _no_run("invalid", f"no demo run: {demo.reason}")
    if isinstance(demo, reference.Reference):
        if demo.scenario_id != sc.id:
            return _no_run("invalid", "no demo run: the reference is for another scenario")
        try:
            actions = reference.demo_actions(demo, data)
        except reference.Stale as e:
            return _no_run("stale", f"stale, not run: {e}; the reference must be updated")
    else:
        actions = demo
    try:
        r = scenario.run(sc, actions)
    except scenario.ScenarioError:
        return _no_run("invalid", "no demo run: the reference actions are invalid")
    return {"available": True, "status": "ok",
            "reason": f"reference run: {r['earned']}/{r['total']} (simulation, not recorded); "
                      "replayed in memory with scenario.run(), not a trainee result",
            "source": "simulation", "recorded": False,
            "earned": r["earned"], "total": r["total"], "score": round(r["score"], 4),
            "passed": r["passed"]}


def _entry(sc, demo, data) -> dict:
    meta, steps = sc.doc["scenario"], sc.doc["steps"]
    trainee = [s for s in steps if s["kind"] in scenario.TRAINEE_KINDS]
    return {"id": sc.id, "title": meta["title"], "emission": meta["emission"],
            "steps": len(steps), "trainee_steps": len(trainee),
            "max_points": sum(s.get("points", 1) for s in trainee),
            "trains": _trains(steps), "supervised": meta["trainee"] is True,
            "source": "simulation", "demo": _demo(sc, demo, data)}


def _read(directory, demos) -> dict:
    names = _files(directory)
    shown, invalid, seen = [], 0, set()
    for name in names:
        path = os.path.join(os.fspath(directory), name)
        try:
            if os.path.islink(path) or not os.path.isfile(path):
                raise scenario.ScenarioError("not a regular file")
            data = scenario.read_limited(path)
            sc = scenario.loads(data)
            if sc.id in seen:
                raise scenario.ScenarioError("duplicate scenario id")
        except scenario.ScenarioError:  # includes ScenarioRefused
            invalid += 1
            continue
        seen.add(sc.id)
        shown.append(_entry(sc, demos.get(sc.id), data))
    return {"files": len(names), "invalid": invalid, "scenarios": shown}


def load_demos(directory=reference.REFERENCE_DIR) -> dict:
    """The reference files for ``view(demos=...)``; {} when there are none. An
    unreadable reference directory marks every scenario's demo invalid, never
    the scenario list unavailable."""
    if directory is None:
        return {}
    try:
        return reference.load_dir(directory)
    except (OSError, scenario.ScenarioError):
        return _AllInvalid()


class _AllInvalid(dict):
    def get(self, key, default=None):
        return reference.Invalid("the reference directory cannot be read")


def available(directory) -> bool:
    """True when the scenario directory can be read right now."""
    return view(directory)["available"]


def view(directory=scenario.SCENARIO_DIR, demos=None) -> dict:
    """Build the academy view. ``directory`` is None or the scenario directory;
    ``demos`` maps scenario id -> reference.Reference, reference.Invalid or a list of
    actions (the core passes ``load_demos()``)."""
    data = {"files": 0, "invalid": 0, "scenarios": []}
    if directory is None:
        backend = {"kind": "none", "status": "none", "error": "no scenario directory configured"}
    else:
        backend = {"kind": "scenario-dir", "status": "ok", "error": None}
        try:
            data = _read(directory, demos if demos is not None else {})
        except AcademyUnavailable as e:
            backend.update(status="error", error=str(e))
        except Exception as e:  # any failure: unavailable, never old or partial data
            backend.update(status="error", error=type(e).__name__)
        if backend["status"] == "error":
            data = {"files": 0, "invalid": 0, "scenarios": []}
    ok = backend["status"] == "ok"
    actions = [{"id": aid, "label": label, "kind": kind, "enabled": False,
                "reason": f"{DECK_REASON}; {_ACTION_REASON[aid]}"} for aid, label, kind in ACTIONS]
    return {"contract": CONTRACT, "version": VERSION, "stage": "A", "read_only": True,
            "tx_authority": False, "available": ok,
            "display_state": SIMULATION if ok else UNAVAILABLE_RX,
            "source": "simulation" if ok else "none", "backend": backend,
            "scenario_contract": f"{scenario.CONTRACT}/v{scenario.VERSION}",
            "files": data["files"], "invalid": data["invalid"],
            "scenarios": data["scenarios"], "recorded": False, "transmitted": False,
            "note": "synthetic training scenarios; demo runs are replayed in memory, nothing "
                    "is recorded or transmitted and no rig is controlled",
            "actions": actions}
