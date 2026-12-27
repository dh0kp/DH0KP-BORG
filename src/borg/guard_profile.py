# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Station guard profiles: timeout values per station, checked (#5).

Format borg.guard-profile 0.1 (JSON):
    {"format": "borg.guard-profile", "version": "0.1", "station": "<id>",
     "tick_s": 0.5,
     "tx":    {"arm_timeout_s": .., "tx_timeout_s": .., "link_timeout_s": .., "lockout_on_tx_timeout": true},
     "motor": {"enable_timeout_s": .., "motion_timeout_s": .., "link_timeout_s": .., "reverse_dead_time_s": ..},
     "radio_tot_s": 15, "motor_full_turn_s": null,
     "sources": {"<field>": "<where the value comes from>"}, "notes": ".."}

tx and motor are optional (one of them required); omitted keys use the
TxConfig/MotorConfig defaults. Every value that enters a relation with the
outside world (radio_tot_s, motor_full_turn_s) needs an entry in "sources", so
an assumed value is never mistaken for a measured one. A valid profile is a
consistent configuration, not a release and not a measurement.
"""
from __future__ import annotations

import dataclasses
import json
import math
import pathlib
import re

from .guard import MotorConfig, TxConfig, timeout_findings

FORMAT, VERSION = "borg.guard-profile", "0.1"
TOP = {"format", "version", "station", "tick_s", "tx", "motor", "radio_tot_s",
       "motor_full_turn_s", "sources", "notes"}
STATION = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
NEEDS_SOURCE = ("radio_tot_s", "motor_full_turn_s")


def _num(v):
    """A finite number; bool, NaN and +-Infinity are not."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return False
    try:
        return math.isfinite(v)          # a huge int raises OverflowError: not usable
    except OverflowError:
        return False


def _name(k) -> str:
    return k if isinstance(k, str) and k.isprintable() else repr(k)


def _config(cls, raw, where, errors):
    if not isinstance(raw, dict):
        errors.append(f"{where}: must be an object")
        return None
    names = {f.name: f.type for f in dataclasses.fields(cls)}
    for k in raw:
        if k not in names:
            errors.append(f"{where}.{_name(k)}: unknown key")
    kw = {}
    for k, v in raw.items():
        if k not in names:
            continue
        if k == "lockout_on_tx_timeout":
            if not isinstance(v, bool):
                errors.append(f"{where}.{k}: must be true or false")
                continue
        elif not _num(v):
            errors.append(f"{where}.{k}: must be a finite number")
            continue
        kw[k] = v
    try:
        return cls(**kw)
    except ValueError as e:
        errors.append(f"{where}: {e}")
        return None


def check(doc) -> list[str]:
    """Errors in a profile (empty = format valid and timeouts consistent)."""
    if not isinstance(doc, dict):
        return ["profile: must be a JSON object"]
    errors = [f"{_name(k)}: unknown key" for k in doc if k not in TOP]
    if doc.get("format") != FORMAT or doc.get("version") != VERSION:
        errors.append(f"format/version: expected {FORMAT} {VERSION}")
    if not (isinstance(doc.get("station"), str) and STATION.fullmatch(doc["station"])):
        errors.append("station: required short id")
    tick = doc.get("tick_s")
    if not (_num(tick) and tick > 0):
        errors.append("tick_s: required number > 0")
    if "tx" not in doc and "motor" not in doc:
        errors.append("profile: needs tx or motor")
    tx = _config(TxConfig, doc["tx"], "tx", errors) if "tx" in doc else None
    motor = _config(MotorConfig, doc["motor"], "motor", errors) if "motor" in doc else None
    sources = doc.get("sources", {})
    if not isinstance(sources, dict) or not all(
            isinstance(k, str) and isinstance(v, str) and v.strip() for k, v in sources.items()):
        errors.append("sources: must map field names to non-empty strings")
        sources = {}
    known = set(TOP) | {f.name for f in dataclasses.fields(TxConfig)} | {
        f.name for f in dataclasses.fields(MotorConfig)}
    for k in sources:
        if k not in known:
            errors.append(f"sources.{_name(k)}: not a profile field")
    extra = {}
    for k in NEEDS_SOURCE:
        v = doc.get(k)
        if v is None:
            continue
        if not (_num(v) and v > 0):
            errors.append(f"{k}: must be a finite number > 0 or null")
            continue
        if k not in sources:
            errors.append(f"{k}: needs an entry in sources (measured, set on the radio, or assumed)")
        extra[k] = v
    if "tx" in doc and doc.get("radio_tot_s") is None:
        errors.append("radio_tot_s: required with tx (null is not allowed: state the TOT set on the radio)")
    if "notes" in doc and not isinstance(doc["notes"], str):
        errors.append("notes: must be a string")
    if errors:
        return errors
    return timeout_findings(tx, motor, tick_s=tick, **extra)


def _no_constant(name):
    raise ValueError(f"{name} is not allowed (not JSON per RFC 8259)")


def load(path) -> dict:
    """Read a profile; NaN and +-Infinity are refused, not parsed."""
    return json.loads(pathlib.Path(path).read_text(encoding="utf-8"), parse_constant=_no_constant)
