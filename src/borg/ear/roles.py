# SPDX-FileCopyrightText: 2027 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Structured readings and a role for each callsign candidate (#20).

`readings(candidate)` turns a candidate of `borg.ear.candidates` into its readings
as data: a tuple of readings, each a tuple of callsigns in spoken order. An
unambiguous candidate has one reading with one callsign. The text form of
`alternatives` (callsigns joined by a space, an ambiguous part as `(a | b)`) is
expanded, so `(A | B) C` becomes the readings `(A, C)` and `(B, C)`. A candidate
without any reading gives `()`.

`role(candidate, own=..., repeaters=...)` says which list a heard callsign fits.
It is a lookup, not an observation:

- `repeater`: the callsign is a repeater id of the station profile
  (`borg.ear.ident.expected_from_profile`). Whether the repeater itself was heard
  is decided by `borg.ear.ident.match` (observed/candidate/conflict/unknown); a
  transcript that names DB0SE may just be a station talking about it.
- `own`: the callsign is one of the station's own callsigns.
- `station`: any other callsign, a possible other station. Who called whom is
  not read.
- `unclear`: the readings disagree on the role, a reading holds more than one
  callsign, or there is no reading.

A callsign with a `/` part (`DL1ABC/P`, `DL/DH0KP`) fits a list if the whole call or
one of its parts is on it. An ambiguous candidate gets a role only if every reading
is one callsign and all of them give the same role; its `call` stays None, so the
role never picks a reading. Nothing is looked up from the frequency, no country
is derived and nothing is stored.
"""
from __future__ import annotations

from itertools import product

ROLES = ("repeater", "own", "station", "unclear")
MAX_READINGS = 256            # as borg.ear.callsign: more readings are not listed


def _expand(text: str) -> list[tuple[str, ...]]:
    """`A (B | C D) E` -> [(A, B, E), (A, C, D, E)]. Raises ValueError on bad text."""
    items, i = [], 0
    while i < len(text):
        if text[i] == " ":
            i += 1
        elif text[i] == "(":
            j = text.find(")", i)
            if j < 0:
                raise ValueError(f"unbalanced reading: {text!r}")
            items.append([tuple(o.split()) for o in text[i + 1:j].split(" | ")])
            i = j + 1
        else:
            j = text.find(" ", i)
            j = len(text) if j < 0 else j
            if ")" in text[i:j] or "|" in text[i:j]:
                raise ValueError(f"unbalanced reading: {text!r}")
            items.append([(text[i:j],)])
            i = j
    out = []
    for combo in product(*items):
        out.append(tuple(call for part in combo for call in part))
        if len(out) > MAX_READINGS:
            raise ValueError("too many readings")
    return out


def readings(candidate) -> tuple[tuple[str, ...], ...]:
    """Every reading of the candidate as a tuple of callsigns, in order, no repeats."""
    if candidate.call is not None and not candidate.ambiguous:
        return ((candidate.call,),)
    seen: dict[tuple[str, ...], None] = {}
    for alt in candidate.alternatives:
        for r in _expand(alt):
            if r and r not in seen:
                seen[r] = None
    if len(seen) > MAX_READINGS:
        raise ValueError("too many readings")
    return tuple(seen)


def _norm(calls) -> frozenset[str]:
    return frozenset(c.strip().upper() for c in calls if c and c.strip())


def call_role(call: str, own=(), repeaters=()) -> str:
    """Role of one callsign: repeater, own or station. A repeater id wins over an own
    call only if both lists hold it, which a valid profile does not."""
    forms = {call.upper(), *call.upper().split("/")}
    if forms & _norm(repeaters):
        return "repeater"
    if forms & _norm(own):
        return "own"
    return "station"


def role(candidate, own=(), repeaters=()) -> str:
    """Role of a candidate (see the module text). Never raises on bad readings: a
    candidate whose readings cannot be read is `unclear`."""
    try:
        rs = readings(candidate)
    except ValueError:
        return "unclear"
    if not rs or any(len(r) != 1 for r in rs):
        return "unclear"
    found = {call_role(r[0], own, repeaters) for r in rs}
    return found.pop() if len(found) == 1 else "unclear"
