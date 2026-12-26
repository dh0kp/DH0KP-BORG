# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Versioned radio and repeater profiles as data (#30). Pure, no I/O except
`load_repeaters`.

A repeater profile is either `unverified` (planning values) or
`operator-verified` (an operator checked it against current repeater data, with
date and name). Only RX planning is allowed with an unverified profile. TX
planning with it is refused (`plan`, rule R2 in docs/FIRST_CONTACT_RX.md).

A TX plan is no permission to transmit. Keying stays with the local guard
(#5, docs/GUARD.md) and the release gates (#17). Nothing here sends a 1750 Hz
tone call or CTCSS, so nothing here can open a repeater.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date
from enum import Enum

PROFILES_VERSION = 1
REPEATERS_CONTRACT = "borg.station.repeaters"
MODES = frozenset({"FM", "NFM", "AM", "SSB", "USB", "LSB", "CW", "DIGITAL"})
# CTCSS tones in Hz are written as "ctcss:<Hz>" with one decimal, e.g. "ctcss:88.5".
_CTCSS = re.compile(r"ctcss:(\d{2,3}\.\d)")
CTCSS_RANGE_HZ = (60.0, 260.0)


class ProfileError(ValueError):
    pass


class Status(str, Enum):
    UNVERIFIED = "unverified"
    OPERATOR_VERIFIED = "operator-verified"


class Purpose(str, Enum):
    RX = "rx"
    TX = "tx"


def _hz(name: str, v) -> int:
    if not isinstance(v, int) or isinstance(v, bool) or v <= 0:
        raise ProfileError(f"{name} must be a positive integer in Hz")
    return v


def check_tone_access(v) -> str | None:
    """None (no access tone known), "1750" (tone call) or "ctcss:<Hz>"."""
    if v is None or v == "1750":
        return v
    m = _CTCSS.fullmatch(v) if isinstance(v, str) else None
    if not m or not CTCSS_RANGE_HZ[0] <= float(m.group(1)) <= CTCSS_RANGE_HZ[1]:
        raise ProfileError(f"tone_access must be null, '1750' or 'ctcss:<Hz>', not {v!r}")
    return v


@dataclass(frozen=True)
class RepeaterProfile:
    id: str
    output_hz: int            # repeater transmits here: our RX frequency
    input_hz: int             # repeater listens here: our TX frequency
    mode: str
    tone_access: str | None = None
    status: Status = Status.UNVERIFIED
    verified_on: str | None = None   # ISO date of the operator check
    verified_by: str | None = None
    note: str | None = None
    version: int = PROFILES_VERSION

    @property
    def shift_hz(self) -> int:
        """Computed, never stored separately: input - output (negative = TX below RX)."""
        return self.input_hz - self.output_hz

    def __post_init__(self):
        if not isinstance(self.id, str) or not re.fullmatch(r"[A-Z0-9][A-Z0-9-]{0,15}", self.id):
            raise ProfileError(f"bad repeater id {self.id!r}")
        _hz("output_hz", self.output_hz)
        _hz("input_hz", self.input_hz)
        if self.input_hz == self.output_hz:
            raise ProfileError("input and output frequency are equal: not a repeater")
        if self.mode not in MODES:
            raise ProfileError(f"unknown mode {self.mode!r}")
        check_tone_access(self.tone_access)
        try:
            object.__setattr__(self, "status", Status(self.status))
        except ValueError:
            raise ProfileError(f"unknown status {self.status!r}") from None
        if self.version != PROFILES_VERSION:
            raise ProfileError(f"unsupported profile version {self.version!r}")
        if self.status is Status.OPERATOR_VERIFIED:
            if not isinstance(self.verified_by, str) or not self.verified_by.strip():
                raise ProfileError("operator-verified needs verified_by")
            try:
                date.fromisoformat(self.verified_on)
            except (TypeError, ValueError):
                raise ProfileError("operator-verified needs verified_on (ISO date)") from None
        elif self.verified_on is not None or self.verified_by is not None:
            raise ProfileError("an unverified profile carries no verified_on/verified_by")


@dataclass(frozen=True)
class RadioProfile:
    """What the station software may assume about a radio. Simulated profiles
    claim nothing about a real device beyond what the issue states."""
    id: str
    simulated: bool
    interface: str            # audio/PTT interface, e.g. "K1"
    cat: str | None           # remote control protocol; None = none assumed
    modes: frozenset
    frequency_control: str    # "manual" = set on the radio by hand
    note: str
    version: int = PROFILES_VERSION


RADIO_PROFILES = {
    "uv5r-class-sim": RadioProfile(
        id="uv5r-class-sim", simulated=True, interface="K1", cat=None,
        modes=frozenset({"FM"}), frequency_control="manual",
        note="Simulated handheld of the UV-5R class (#23). Only the K1 audio/PTT "
             "interface is assumed; no CAT. Frequency is set on the radio by hand. "
             "No claim about a real device's ranges, power or behaviour."),
}


@dataclass(frozen=True)
class Plan:
    purpose: Purpose
    repeater_id: str
    frequency_hz: int
    mode: str
    tone_access: str | None   # information for the operator; never sent automatically


def plan(rep: RepeaterProfile, purpose) -> Plan:
    """RX planning listens on the output. TX planning (input frequency) is
    refused unless the profile is operator-verified. Even then it is only a plan."""
    purpose = Purpose(purpose)
    if purpose is Purpose.RX:
        return Plan(purpose, rep.id, rep.output_hz, rep.mode, rep.tone_access)
    if rep.status is not Status.OPERATOR_VERIFIED:
        raise ProfileError(f"{rep.id} is {rep.status.value}: TX planning refused, "
                           f"RX planning only")
    return Plan(purpose, rep.id, rep.input_hz, rep.mode, rep.tone_access)


_REPEATER_KEYS = {"id", "output_hz", "input_hz", "shift_hz", "mode", "tone_access",
                  "tone_access_note", "status", "verified_on", "verified_by", "note"}


def repeater_from_dict(d: dict) -> RepeaterProfile:
    if not isinstance(d, dict):
        raise ProfileError("repeater entry must be an object")
    unknown = set(d) - _REPEATER_KEYS
    if unknown:
        raise ProfileError(f"unknown repeater field(s): {', '.join(sorted(unknown))}")
    missing = {"id", "output_hz", "input_hz", "shift_hz", "mode", "status"} - set(d)
    if missing:
        raise ProfileError(f"missing repeater field(s): {', '.join(sorted(missing))}")
    rep = RepeaterProfile(id=d["id"], output_hz=d["output_hz"], input_hz=d["input_hz"],
                          mode=d["mode"], tone_access=d.get("tone_access"),
                          status=d["status"], verified_on=d.get("verified_on"),
                          verified_by=d.get("verified_by"), note=d.get("note"))
    if d["shift_hz"] != rep.shift_hz:
        raise ProfileError(f"{rep.id}: shift_hz {d['shift_hz']!r} != input - output "
                           f"({rep.shift_hz})")
    return rep


def load_repeaters(path) -> dict[str, RepeaterProfile]:
    with open(path, encoding="utf-8") as f:
        doc = json.load(f)
    if doc.get("contract") != REPEATERS_CONTRACT or doc.get("version") != PROFILES_VERSION:
        raise ProfileError("not a borg.station.repeaters v1 document")
    out: dict[str, RepeaterProfile] = {}
    for d in doc.get("repeaters", []):
        rep = repeater_from_dict(d)
        if rep.id in out:
            raise ProfileError(f"duplicate repeater id {rep.id}")
        out[rep.id] = rep
    return out
