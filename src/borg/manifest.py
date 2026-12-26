# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Validate BORG capability manifests (contract borg.capability-manifest v1).

Standard library only. Enforces the structural schema in
contracts/capability-manifest.v1.schema.json plus the normative safety and
evidence rules from docs/CONTRACTS.md, which JSON Schema cannot express.

Library module; the CLI wrapper is tools/validate_manifest.py.
Usage: validate_manifest.py FILE [FILE ...]   (exit 0 = all valid)
"""
from __future__ import annotations

import datetime
import json
import re
import sys
from pathlib import Path

ROLES = {"core", "node", "radio", "rotor", "guard", "audio", "actuator"}
SAFETY_CLASSES = {"none", "tx", "actuator"}
DEFAULT_STATES = {"idle", "rx-inhibited", "stopped"}
STATUSES = {"planned", "simulated", "bench-pending", "physically-accepted", "blocked", "deprecated"}
EVIDENCE_KINDS = {"simulation", "ci", "bench"}
# Fail-safe default demanded per safety class (SECURITY.md, AGENTS.md).
REQUIRED_DEFAULT = {"none": "idle", "tx": "rx-inhibited", "actuator": "stopped"}
# Safety rule S3: interfaces that can key a transmitter or move hardware have a
# fixed safety class, so a module cannot declare itself out of S1/S2.
# Deny by default: a whole namespace is bound to a class, and only interfaces
# listed in INTERFACE_SAFETY_EXEMPT are free. A forgotten name is therefore
# protected, not unprotected. Keys match the name itself and "<key>.*";
# the longest matching key wins.
INTERFACE_SAFETY_CLASS = {
    "borg.radio": "tx",       # includes ptt, tx, cat, key, ... and unknown names
    "borg.amp": "tx",
    "borg.ptt": "tx",
    "borg.tx": "tx",
    "borg.guard.tx": "tx",
    "borg.rotor": "actuator", # includes position: a position setpoint moves the rotor
    "borg.actuator": "actuator",
    "borg.relay": "actuator",
    "borg.motor": "actuator",
}
# Read-only interfaces inside bound namespaces. EXACT names only: sub-names
# such as borg.radio.rx.ptt stay bound. Adding one needs a justification in the
# PR that the interface can neither key nor move anything.
INTERFACE_SAFETY_EXEMPT = frozenset({
    "borg.radio.status",  # read-only telemetry (frequency, mode, S-meter); no setters
    "borg.radio.rx",      # receive-audio stream from the radio; carries no control
})


def _matches(interface: str, key: str) -> bool:
    return interface == key or interface.startswith(key + ".")


def required_safety_class(interface):
    """Return the fixed safety class for an interface, or None if unconstrained."""
    if not isinstance(interface, str) or interface in INTERFACE_SAFETY_EXEMPT:
        return None
    best_len, best = -1, None
    for key, cls in INTERFACE_SAFETY_CLASS.items():
        if _matches(interface, key) and len(key) > best_len:
            best_len, best = len(key), cls
    return best


MODULE_ID = re.compile(r"^BORG-[A-Z0-9-]+$")
CAP_ID = re.compile(r"^[a-z][a-z0-9_.-]*$")
INTERFACE = re.compile(r"^borg\.[a-z][a-z0-9_.]*$")
IFACE_VERSION = re.compile(r"^[0-9]+\.[0-9]+$")
DATE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")

MODULE_KEYS = {"id", "role", "board_profile", "firmware_version"}
CAP_KEYS = {"id", "interface", "interface_version", "safety_class", "default_state",
            "guard_ref", "status", "evidence", "blocker", "notes"}
EVIDENCE_KEYS = {"kind", "date", "ref", "hardware_revision", "test_setup", "measurements", "log_ref"}
BENCH_REQUIRED = ("hardware_revision", "test_setup", "measurements", "log_ref")
BLOCKER_KEYS = {"missing", "owner", "next_step"}


def _in(v, allowed) -> bool:
    """Membership test that never raises on unhashable JSON values."""
    return isinstance(v, (str, int)) and not isinstance(v, bool) and v in allowed


def _date(v) -> bool:
    if not (isinstance(v, str) and DATE.fullmatch(v)):
        return False
    try:
        datetime.date.fromisoformat(v)
    except ValueError:
        return False
    return True


def _nonempty_str(v) -> bool:
    return isinstance(v, str) and v.strip() != ""


def _unknown(obj: dict, allowed: set, where: str, errors: list) -> None:
    for k in sorted(set(obj) - allowed):
        errors.append(f"{where}: unknown field '{k}'")


def _check_evidence(ev, where: str, errors: list) -> None:
    if not isinstance(ev, dict):
        errors.append(f"{where}: must be an object")
        return
    _unknown(ev, EVIDENCE_KEYS, where, errors)
    if not _in(ev.get("kind"), EVIDENCE_KINDS):
        errors.append(f"{where}.kind: must be one of {sorted(EVIDENCE_KINDS)}")
    if not _date(ev.get("date")):
        errors.append(f"{where}.date: must be a valid YYYY-MM-DD date")
    if not _nonempty_str(ev.get("ref")):
        errors.append(f"{where}.ref: required non-empty string")
    if "measurements" in ev and not (isinstance(ev["measurements"], list)
                                     and all(_nonempty_str(m) for m in ev["measurements"])):
        errors.append(f"{where}.measurements: must be a list of non-empty strings")
    for k in ("hardware_revision", "test_setup", "log_ref"):
        if k in ev and not _nonempty_str(ev[k]):
            errors.append(f"{where}.{k}: must be a non-empty string")


def _is_complete_bench(ev) -> bool:
    return (isinstance(ev, dict) and ev.get("kind") == "bench"
            and all(_nonempty_str(ev.get(k)) for k in ("hardware_revision", "test_setup", "log_ref"))
            and isinstance(ev.get("measurements"), list) and len(ev["measurements"]) > 0
            and all(_nonempty_str(m) for m in ev["measurements"]))


def _check_capability(cap, where: str, errors: list) -> None:
    if not isinstance(cap, dict):
        errors.append(f"{where}: must be an object")
        return
    _unknown(cap, CAP_KEYS, where, errors)
    if not (isinstance(cap.get("id"), str) and CAP_ID.fullmatch(cap["id"])):
        errors.append(f"{where}.id: must match {CAP_ID.pattern}")
    if not (isinstance(cap.get("interface"), str) and INTERFACE.fullmatch(cap["interface"])):
        errors.append(f"{where}.interface: must match {INTERFACE.pattern}")
    if not (isinstance(cap.get("interface_version"), str) and IFACE_VERSION.fullmatch(cap["interface_version"])):
        errors.append(f"{where}.interface_version: must be MAJOR.MINOR")

    sc, ds, st = cap.get("safety_class"), cap.get("default_state"), cap.get("status")
    if not _in(sc, SAFETY_CLASSES):
        errors.append(f"{where}.safety_class: must be one of {sorted(SAFETY_CLASSES)}")
    if not _in(ds, DEFAULT_STATES):
        errors.append(f"{where}.default_state: must be one of {sorted(DEFAULT_STATES)}")
    if not _in(st, STATUSES):
        errors.append(f"{where}.status: must be one of {sorted(STATUSES)}")

    # Safety rule S1: fail-safe default per safety class.
    if _in(sc, REQUIRED_DEFAULT) and _in(ds, DEFAULT_STATES) and ds != REQUIRED_DEFAULT[sc]:
        errors.append(f"{where}: safety_class '{sc}' requires default_state '{REQUIRED_DEFAULT[sc]}' (S1)")
    # Safety rule S3: interface-bound safety class.
    floor = required_safety_class(cap.get("interface"))
    if floor is not None and _in(sc, SAFETY_CLASSES) and sc != floor:
        errors.append(f"{where}: interface '{cap['interface']}' requires safety_class '{floor}' (S3)")
    # Safety rule S2: TX and actuator capabilities name the local guard that inhibits them.
    # Only the reference format is checked here; that it resolves to a module with
    # role 'guard' is a registry-level check (core registry, #2).
    if sc in ("tx", "actuator"):
        if not (isinstance(cap.get("guard_ref"), str) and MODULE_ID.fullmatch(cap["guard_ref"])):
            errors.append(f"{where}: safety_class '{sc}' requires guard_ref to a BORG guard module (S2)")
    elif "guard_ref" in cap and not (isinstance(cap["guard_ref"], str) and MODULE_ID.fullmatch(cap["guard_ref"])):
        errors.append(f"{where}.guard_ref: must match {MODULE_ID.pattern}")

    if "notes" in cap and not isinstance(cap["notes"], str):
        errors.append(f"{where}.notes: must be a string")

    evidence = cap.get("evidence", [])
    if not isinstance(evidence, list):
        errors.append(f"{where}.evidence: must be a list")
        evidence = []
    for i, ev in enumerate(evidence):
        _check_evidence(ev, f"{where}.evidence[{i}]", errors)

    # Evidence gate E1: physical acceptance needs complete bench evidence; simulation never counts.
    if st == "physically-accepted" and not any(_is_complete_bench(ev) for ev in evidence):
        errors.append(f"{where}: status 'physically-accepted' requires bench evidence with "
                      f"{', '.join(BENCH_REQUIRED)} (E1)")
    # Evidence gate E2: 'simulated' must point at a simulation or CI result.
    if st == "simulated" and not any(isinstance(ev, dict) and ev.get("kind") in ("simulation", "ci")
                                     for ev in evidence):
        errors.append(f"{where}: status 'simulated' requires simulation or ci evidence (E2)")
    # Workflow rule W1: a blocked capability names missing input, owner and next step.
    blocker = cap.get("blocker")
    if st == "blocked":
        if not (isinstance(blocker, dict) and all(_nonempty_str(blocker.get(k)) for k in BLOCKER_KEYS)):
            errors.append(f"{where}: status 'blocked' requires blocker with missing, owner, next_step (W1)")
    elif "blocker" in cap:
        errors.append(f"{where}.blocker: only allowed with status 'blocked' (W1)")
    if isinstance(blocker, dict):
        _unknown(blocker, BLOCKER_KEYS, f"{where}.blocker", errors)
    elif "blocker" in cap:
        errors.append(f"{where}.blocker: must be an object")


def validate(doc) -> list[str]:
    """Return a list of human-readable errors; empty means valid."""
    errors: list[str] = []
    if not isinstance(doc, dict):
        return ["manifest: must be a JSON object"]
    _unknown(doc, {"contract", "schema_version", "module", "capabilities"}, "manifest", errors)
    if doc.get("contract") != "borg.capability-manifest":
        errors.append("contract: must be 'borg.capability-manifest'")
    if doc.get("schema_version") != 1 or isinstance(doc.get("schema_version"), bool):
        errors.append("schema_version: unsupported (expected 1)")

    module = doc.get("module")
    if not isinstance(module, dict):
        errors.append("module: required object")
    else:
        _unknown(module, MODULE_KEYS, "module", errors)
        if not (isinstance(module.get("id"), str) and MODULE_ID.fullmatch(module["id"])):
            errors.append(f"module.id: must match {MODULE_ID.pattern}")
        if not _in(module.get("role"), ROLES):
            errors.append(f"module.role: must be one of {sorted(ROLES)}")
        for k in ("board_profile", "firmware_version"):
            if k in module and not _nonempty_str(module[k]):
                errors.append(f"module.{k}: must be a non-empty string")

    caps = doc.get("capabilities")
    if not isinstance(caps, list) or not caps:
        errors.append("capabilities: required non-empty list")
        return errors
    seen = set()
    for i, cap in enumerate(caps):
        _check_capability(cap, f"capabilities[{i}]", errors)
        cid = cap.get("id") if isinstance(cap, dict) else None
        if isinstance(cid, str):
            if cid in seen:
                errors.append(f"capabilities[{i}].id: duplicate '{cid}'")
            seen.add(cid)
    return errors


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__.strip(), file=sys.stderr)
        return 2
    rc = 0
    for name in argv:
        try:
            doc = json.loads(Path(name).read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            print(f"{name}: cannot read: {exc}")
            rc = 1
            continue
        errs = validate(doc)
        if errs:
            rc = 1
            for e in errs:
                print(f"{name}: {e}")
        else:
            print(f"{name}: ok")
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
