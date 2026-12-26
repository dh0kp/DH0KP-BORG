# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Node profile contract (#22): what each node profile must declare.

A profile fixes the capabilities, interfaces and safety classes a node of that
kind declares. `manifest_for` builds a capability manifest that passes
`borg.manifest.validate`; it is always `simulated` with simulation evidence,
because nothing here was measured on a board (gate E1, docs/CONTRACTS.md).
"""
from __future__ import annotations

import datetime
from dataclasses import dataclass

from borg.manifest import MODULE_ID, REQUIRED_DEFAULT, validate


@dataclass(frozen=True)
class CapSpec:
    id: str
    interface: str
    interface_version: str
    safety_class: str


@dataclass(frozen=True)
class Profile:
    name: str
    capabilities: tuple

    @property
    def needs_guard(self) -> bool:
        return any(c.safety_class != "none" for c in self.capabilities)

    @property
    def safety_classes(self) -> set:
        return {c.safety_class for c in self.capabilities}


_HEALTH = CapSpec("node.health", "borg.node.health", "0.1", "none")

PROFILES = {
    "vfo": Profile("vfo", (
        CapSpec("vfo.cat", "borg.radio.cat", "0.1", "tx"),         # CAT can key: bound to tx (S3)
        CapSpec("vfo.status", "borg.radio.status", "0.1", "none"),  # read-only telemetry (exempt)
        _HEALTH)),
    "audio-ptt": Profile("audio-ptt", (
        CapSpec("audio.rx", "borg.audio.stream", "0.1", "none"),
        CapSpec("ptt", "borg.radio.ptt", "0.1", "tx"),
        _HEALTH)),
    "rotor-io": Profile("rotor-io", (
        CapSpec("rotor.position", "borg.rotor.position", "0.1", "actuator"),
        _HEALTH)),
    "telemetry": Profile("telemetry", (
        CapSpec("telemetry.sensors", "borg.telemetry.sensors", "0.1", "none"),
        _HEALTH)),
}

EVIDENCE_REF = "tests/test_node.py (reference model, simulation only)"


def _evidence(date: str) -> list:
    return [{"kind": "simulation", "date": date, "ref": EVIDENCE_REF}]


def _cap(spec: CapSpec, guard_ref: str, date: str) -> dict:
    cap = {"id": spec.id, "interface": spec.interface, "interface_version": spec.interface_version,
           "safety_class": spec.safety_class, "default_state": REQUIRED_DEFAULT[spec.safety_class],
           "status": "simulated", "evidence": _evidence(date),
           "notes": "Reference model only; awaiting bench evidence."}
    if spec.safety_class != "none":
        cap["guard_ref"] = guard_ref
    return cap


def manifest_for(profile: str, module_id: str, *, guard_ref: str | None = None,
                 firmware_version: str = "0.0.0-sim", board_profile: str = "sim-esp32 (no board)",
                 date: str | None = None) -> dict:
    """Capability manifest for `profile`; raises ValueError if it would be invalid."""
    p = PROFILES[profile]
    date = date or datetime.date.today().isoformat()
    if p.needs_guard and not (isinstance(guard_ref, str) and MODULE_ID.fullmatch(guard_ref)):
        raise ValueError(f"profile {profile} needs a guard_ref (S2)")
    doc = {"contract": "borg.capability-manifest", "schema_version": 1,
           "module": {"id": module_id, "role": "node", "board_profile": board_profile,
                      "firmware_version": firmware_version},
           "capabilities": [_cap(c, guard_ref, date) for c in p.capabilities]}
    errors = validate(doc) + check_manifest(profile, doc)
    if errors:
        raise ValueError("; ".join(errors))
    return doc


def guard_manifest(guard_id: str, profile: str, *, date: str | None = None) -> dict:
    """Manifest of the node-local guard (role 'guard') that S2 references."""
    date = date or datetime.date.today().isoformat()
    classes = PROFILES[profile].safety_classes
    caps = []
    if "tx" in classes:
        caps.append(_cap(CapSpec("tx.inhibit", "borg.guard.tx", "0.1", "tx"), guard_id, date))
    if "actuator" in classes:
        caps.append(_cap(CapSpec("motor.inhibit", "borg.motor.inhibit", "0.1", "actuator"), guard_id, date))
    if not caps:
        raise ValueError(f"profile {profile} has no tx/actuator capability; no guard needed")
    doc = {"contract": "borg.capability-manifest", "schema_version": 1,
           "module": {"id": guard_id, "role": "guard"}, "capabilities": caps}
    errors = validate(doc)
    if errors:
        raise ValueError("; ".join(errors))
    return doc


def check_manifest(profile: str, doc: dict) -> list[str]:
    """Profile rules on top of borg.manifest.validate: every capability the
    profile demands is present with its interface and safety class; nothing
    extra that could key or move is declared."""
    p = PROFILES[profile]
    errors = []
    caps = {c.get("id"): c for c in doc.get("capabilities", []) if isinstance(c, dict)}
    if doc.get("module", {}).get("role") != "node":
        errors.append(f"profile {profile}: module.role must be 'node'")
    for spec in p.capabilities:
        c = caps.get(spec.id)
        if c is None:
            errors.append(f"profile {profile}: missing capability '{spec.id}'")
            continue
        for k in ("interface", "safety_class"):
            if c.get(k) != getattr(spec, k):
                errors.append(f"profile {profile}: {spec.id}.{k} must be '{getattr(spec, k)}'")
    allowed = {s.id for s in p.capabilities}
    for cid, c in caps.items():
        if cid not in allowed and c.get("safety_class") != "none":
            errors.append(f"profile {profile}: undeclared {c.get('safety_class')} capability '{cid}'")
    return errors
