# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Regulatory release gates (#17): deny by default.

A gate is open only if the register entry is `"status": "released"` AND
carries `decided_by` (operator), `decided_on` (ISO date), and at least one
`evidence` reference (e.g. a written authority answer or organiser ruling,
stored outside this public repo). Anything else, including unknown modes or
purposes, a malformed register or a missing file, is closed.

An open gate is a *precondition*, never a permission to key: TX still needs
the local guard (#5) and its local authorization. Simulation never opens a gate.
"""
from __future__ import annotations

import datetime as _dt
import json
import pathlib
from dataclasses import dataclass

MODES = ("manual-attended", "assisted-attended", "remote", "unattended-automatic", "autonomous-ai")
PURPOSES = ("hf-tx", "contest-scoring")
DEFAULT_REGISTER = pathlib.Path(__file__).resolve().parents[2] / "contracts" / "release-gates.v1.json"


@dataclass(frozen=True)
class Decision:
    open: bool
    reason: str


def _released_ok(g: dict) -> str | None:
    """Return None if a 'released' entry is complete, else the reason it is not."""
    if not isinstance(g.get("decided_by"), str) or not g["decided_by"].strip():
        return "released without decided_by"
    try:
        _dt.date.fromisoformat(g.get("decided_on", ""))
    except (TypeError, ValueError):
        return "released without valid decided_on"
    ev = g.get("evidence")
    if not isinstance(ev, list) or not ev or not all(isinstance(e, str) and e.strip() for e in ev):
        return "released without evidence"
    if g.get("simulation") is True:
        return "simulation never opens a gate"
    return None


def validate(register: dict) -> list[str]:
    """Problems in the register; an empty list means it is well-formed."""
    problems = []
    if not isinstance(register, dict) or register.get("contract") != "borg.release-gates" \
            or register.get("version") != 1:
        return ["not a borg.release-gates v1 register"]
    gates = register.get("gates")
    if not isinstance(gates, list):
        return ["gates must be a list"]
    seen = set()
    for i, g in enumerate(gates):
        if not isinstance(g, dict):
            problems.append(f"gate {i}: not an object")
            continue
        key = (g.get("mode"), g.get("purpose"))
        if key[0] not in MODES or key[1] not in PURPOSES:
            problems.append(f"gate {i}: unknown mode/purpose {key}")
        if key in seen:
            problems.append(f"gate {i}: duplicate {key}")
        seen.add(key)
        if g.get("status") not in ("closed", "released"):
            problems.append(f"gate {i}: status must be closed or released")
        elif g["status"] == "released" and (why := _released_ok(g)):
            problems.append(f"gate {i}: {why}")
    for key in ((m, p) for m in MODES for p in PURPOSES):
        if key not in seen:
            problems.append(f"missing gate {key}")
    return problems


def load(path=DEFAULT_REGISTER) -> dict | None:
    try:
        return json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def check(mode: str, purpose: str, register: dict | None = None) -> Decision:
    """Fail closed: open only for a complete, operator-released gate in a valid register."""
    if register is None:
        register = load()
    if register is None:
        return Decision(False, "register missing or unreadable")
    problems = validate(register)
    if problems:
        return Decision(False, "register invalid: " + problems[0])
    for g in register["gates"]:
        if g["mode"] == mode and g["purpose"] == purpose:
            if g["status"] == "released":
                return Decision(True, f"released by operator on {g['decided_on']}")
            return Decision(False, "gate closed")
    return Decision(False, f"unknown gate ({mode}, {purpose})")
