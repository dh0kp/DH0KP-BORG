# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Hardware pool register `borg.hardware-pool` 0.1 (#144).

One public, versioned file (hardware/pool.json) holds every lot with its count per
state. `validate(doc)` returns a list of problems (empty = valid):

- every state is one of STATES; counts are non-negative integers;
- with a known quantity the state counts add up to it; "unknown" skips that sum;
- claims name a repo issue (owner/repo#n). Firm claims (provisional false) hold
  exactly the units that are reserved or in use, so every held unit has a holder
  and nothing else is held firmly. Provisional claims (reservation on future
  arrival, #144 C) may only use units that are ordered or arrived but not yet
  qualified, so a claim stays provisional through arrival until QA
  (docs/HARDWARE_POOL.md). With a known quantity all
  claims together never exceed it, so ordered material cannot be overbooked;
- no MAC address, IPv4 address, device path or serial number anywhere, because
  the register is public.
"""
from __future__ import annotations

import re
from datetime import date

FORMAT, VERSION = "borg.hardware-pool", "0.1"
STATES = ("ordered", "arrived-unverified", "qualified", "reserved", "in-use",
          "consumed", "defective", "returned")
HELD = ("reserved", "in-use")
_ID = re.compile(r"[A-Z0-9][A-Z0-9-]{1,40}")
_ISSUE = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+#[0-9]+")
_PRIVATE = [
    (re.compile(r"\b[0-9A-Fa-f]{2}([:-])[0-9A-Fa-f]{2}(\1[0-9A-Fa-f]{2}){4}\b"), "MAC address"),
    (re.compile(r"(?<![\w.])(25[0-5]|2[0-4]\d|1?\d?\d)(\.(25[0-5]|2[0-4]\d|1?\d?\d)){3}(?![\w.])"),
     "IPv4 address"),
    (re.compile(r"/dev/|\bCOM\d+\b", re.I), "device path"),
    (re.compile(r"\b(serial(\s*(no|number))?|s/n|sn)\s*[:=#]", re.I), "serial number"),
]


def _strings(obj):
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for k, v in obj.items():
            yield from _strings(k)
            yield from _strings(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _strings(v)


def _date(v: str) -> bool:
    try:
        date.fromisoformat(v)
        return len(v) == 10
    except ValueError:
        return False


def _count(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v >= 0


def validate(doc) -> list[str]:
    if not isinstance(doc, dict):
        return ["document must be an object"]
    p = []
    if doc.get("format") != FORMAT or doc.get("version") != VERSION:
        p.append(f"expected {FORMAT} {VERSION}")
    extra = set(doc) - {"format", "version", "updated", "entry_point", "note", "lots"}
    if extra:
        p.append(f"unknown top-level keys {sorted(extra)}")
    if not (isinstance(doc.get("updated"), str) and _date(doc["updated"])):
        p.append("updated must be a date YYYY-MM-DD")
    lots = doc.get("lots")
    if not isinstance(lots, list) or not lots:
        return p + ["lots must be a non-empty list"]
    seen = set()
    for i, lot in enumerate(lots):
        w = f"lots[{i}]"
        if not isinstance(lot, dict):
            p.append(f"{w}: must be an object")
            continue
        lid = lot.get("id")
        if not isinstance(lid, str) or not _ID.fullmatch(lid):
            p.append(f"{w}: id must be upper-case letters, digits and '-'")
        elif lid in seen:
            p.append(f"{w}: duplicate id {lid}")
        else:
            seen.add(lid)
            w = lid
        for key in ("name", "source"):
            if not isinstance(lot.get(key), str) or not lot[key].strip():
                p.append(f"{w}: {key} missing")
        unknown = set(lot) - {"id", "name", "quantity", "states", "source", "notes", "claims", "assets"}
        if unknown:
            p.append(f"{w}: unknown keys {sorted(unknown)}")
        states = lot.get("states")
        if not isinstance(states, dict):
            p.append(f"{w}: states must be an object")
            continue
        for s, n in states.items():
            if s not in STATES:
                p.append(f"{w}: unknown state {s!r}")
            elif not _count(n):
                p.append(f"{w}: count of {s} must be a non-negative integer")
        counts = {s: n for s, n in states.items() if s in STATES and _count(n)}
        q = lot.get("quantity")
        if q != "unknown":
            if not _count(q):
                p.append(f"{w}: quantity must be a non-negative integer or 'unknown'")
            elif sum(counts.values()) != q:
                p.append(f"{w}: states add up to {sum(counts.values())}, quantity is {q}")
        assets = lot.get("assets", [])
        if not (isinstance(assets, list) and all(isinstance(a, str) and _ID.fullmatch(a) for a in assets)):
            p.append(f"{w}: assets must be a list of asset ids (upper case, digits, '-')")
        claims = lot.get("claims", [])
        if not isinstance(claims, list):
            p.append(f"{w}: claims must be a list")
            continue
        held = sum(counts.get(s, 0) for s in HELD)
        pending = counts.get("ordered", 0) + counts.get("arrived-unverified", 0)
        firm = provisional = 0
        for j, c in enumerate(claims):
            cw = f"{w}: claims[{j}]"
            if not (isinstance(c, dict) and set(c) <= {"by", "quantity", "provisional", "until", "notes"}):
                p.append(f"{cw}: must be an object with by, quantity, provisional")
                continue
            if not isinstance(c.get("by"), str) or not _ISSUE.fullmatch(c["by"]):
                p.append(f"{cw}: by must name an issue as owner/repo#n")
            if "until" in c and not (isinstance(c["until"], str) and _date(c["until"])):
                p.append(f"{cw}: until must be a date YYYY-MM-DD")
            n = c.get("quantity")
            if not _count(n) or n == 0:
                p.append(f"{cw}: quantity must be a positive integer")
                n = 0
            if not isinstance(c.get("provisional"), bool):
                p.append(f"{cw}: provisional must be true or false")
            elif c["provisional"]:
                provisional += n
            else:
                firm += n
        if firm != held:
            p.append(f"{w}: firm claims hold {firm} units, but {held} are reserved or in use")
        if provisional > pending:
            p.append(f"{w}: provisional claims want {provisional} units, only {pending} "
                     "ordered or arrived-unverified")
        if q != "unknown" and _count(q) and firm + provisional > q:
            p.append(f"{w}: claims want {firm + provisional} units, quantity is {q}")
    for s in _strings(doc):
        for rx, what in _PRIVATE:
            if rx.search(s):
                p.append(f"looks like a {what}, not allowed in the public register: {s[:40]!r}")
    return p
