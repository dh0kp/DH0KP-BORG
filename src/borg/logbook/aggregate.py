# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Aggregate export of the logbook: data contract `borg.logbook.aggregate` v1 (#31, #25).

What it is for: the input of the public WORLD MAP / status pages (#25). What it
is not: a publication. Every document says `publication.approved: false`; only
the privacy gate of #25, run by a person, may approve one. Nothing here uploads,
commits or publishes anything.

Deliberately left out: callsigns, locators, notes, ids, owners, repeater ids,
APP fields and exact times. The period is given as months. Counts are per
(kind, band, mode, path); a cell with fewer than `min_cell` entries is not shown
and only added to `suppressed`, so a single rare contact cannot be singled out.

"Reached" means an operator-confirmed QSO (kind `qso`, which the model only
allows with operator and confirmation time). Receptions (rx_event, swl) and QSO
candidates are counted separately and never as reached. Countries and DXCC
entities are `unknown` until a catalogue with clear licence exists (#31).
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone

from .model import Entry, Kind

CONTRACT, VERSION = "borg.logbook.aggregate", 1
DEFAULT_MIN_CELL = 3
_KINDS = tuple(k.value for k in Kind)
_TOP = {"contract", "version", "generated_utc", "period", "publication", "min_cell",
        "totals", "reached", "cells", "suppressed", "countries"}
_CELL = {"kind", "band", "mode", "path", "count"}


def _month(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m")


def build(entries, *, generated_utc: datetime, min_cell: int = DEFAULT_MIN_CELL) -> dict:
    """Aggregate `entries` (Entry objects) into a v1 document."""
    if not isinstance(min_cell, int) or isinstance(min_cell, bool) or min_cell < 1:
        raise ValueError("min_cell must be a positive integer")
    if generated_utc.tzinfo is None:
        raise ValueError("generated_utc must be timezone-aware")
    es: list[Entry] = [e.validated() for e in entries]
    totals = Counter({k: 0 for k in _KINDS})
    cells: Counter = Counter()
    qsl = 0
    for e in es:
        totals[e.kind.value] += 1
        cells[(e.kind.value, e.band or "unknown", (e.mode or "unknown").upper(),
               e.path.value)] += 1
        if e.kind is Kind.QSO and e.qsl_rcvd:
            qsl += 1
    shown, hidden_cells, hidden_entries = [], 0, 0
    for (kind, band, mode, path), n in sorted(cells.items()):
        if n >= min_cell:
            shown.append({"kind": kind, "band": band, "mode": mode, "path": path, "count": n})
        else:
            hidden_cells += 1
            hidden_entries += n
    months = sorted(_month(e.start_utc) for e in es)
    doc = {
        "contract": CONTRACT,
        "version": VERSION,
        "generated_utc": generated_utc.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "period": {"first_month": months[0], "last_month": months[-1]} if months else None,
        "publication": {"approved": False, "gate": "#25 privacy gate, decided by a person"},
        "min_cell": min_cell,
        "totals": dict(totals),
        "reached": {"qso_operator_confirmed": totals["qso"], "qsl_received": qsl},
        "cells": shown,
        "suppressed": {"cells": hidden_cells, "entries": hidden_entries},
        "countries": {"status": "unknown",
                      "reason": "no country/DXCC catalogue with clear licence yet (#31)"},
    }
    errors = validate(doc)
    if errors:   # a bug here must never produce a document
        raise AssertionError(errors)
    return doc


def validate(doc) -> list[str]:
    """Structural and privacy checks of a v1 document. Empty list = valid."""
    err: list[str] = []
    if not isinstance(doc, dict):
        return ["document must be an object"]
    if set(doc) != _TOP:
        err.append(f"top-level keys must be exactly {sorted(_TOP)}, got {sorted(doc)}")
        return err
    if doc["contract"] != CONTRACT or doc["version"] != VERSION:
        err.append("wrong contract or version")
    if doc["publication"] != {"approved": False,
                              "gate": "#25 privacy gate, decided by a person"}:
        err.append("publication.approved must be false; approval happens only in the #25 gate")
    m = doc["min_cell"]
    if not isinstance(m, int) or isinstance(m, bool) or m < 1:
        err.append("min_cell must be a positive integer")
        return err
    if set(doc["totals"]) != set(_KINDS) or not all(
            isinstance(v, int) and v >= 0 for v in doc["totals"].values()):
        err.append("totals must have a non-negative count for each kind")
        return err
    if doc["reached"].get("qso_operator_confirmed") != doc["totals"]["qso"]:
        err.append("reached counts only operator-confirmed QSOs")
    if not 0 <= doc["reached"].get("qsl_received", -1) <= doc["totals"]["qso"]:
        err.append("qsl_received must be between 0 and the number of QSOs")
    shown = 0
    for c in doc["cells"]:
        if not isinstance(c, dict) or set(c) != _CELL:
            err.append(f"cell keys must be exactly {sorted(_CELL)}")
            continue
        if c["kind"] not in _KINDS:
            err.append(f"unknown kind {c['kind']!r}")
        if not isinstance(c["count"], int) or c["count"] < m:
            err.append(f"cell below min_cell: {c}")
        else:
            shown += c["count"]
    s = doc["suppressed"]
    if shown + s.get("entries", -1) != sum(doc["totals"].values()):
        err.append("cells plus suppressed entries must add up to the totals")
    if doc["countries"].get("status") != "unknown":
        err.append("countries must stay 'unknown' until a licensed catalogue exists")
    p = doc["period"]
    if (p is None) != (sum(doc["totals"].values()) == 0):
        err.append("period is given exactly when there are entries")
    elif p is not None and (set(p) != {"first_month", "last_month"} or not all(
            isinstance(v, str) and len(v) == 7 and v[4] == "-" for v in p.values())):
        err.append("period must be months YYYY-MM only")
    return err
