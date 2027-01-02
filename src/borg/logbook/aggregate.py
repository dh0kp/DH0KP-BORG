# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Aggregate export of the logbook: data contract `borg.logbook.aggregate` v2 (#31, #25).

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
candidates are counted separately and never as reached.

Countries (v2, ADR-0009 amendment 1): the countries of the catalog
`borg.logbook.countries` reached by operator-confirmed QSOs, taken only from the
country the operator recorded on the entry (`country`), never from a callsign prefix
or a DXCC hint. The document lists ISO codes, reached and with QSL received, with no
count per country. QSOs without a country, or with a code the catalog lists as an
edge case, are only counted. DXCC entities are not part of the document.
"""
from __future__ import annotations

import re
from collections import Counter
from datetime import datetime, timezone

from . import countries as _countries
from .model import _BANDS, Entry, Kind, Path

CONTRACT, VERSION = "borg.logbook.aggregate", 2
# Closed value sets: band and mode come from typed input or foreign ADIF files, so
# only known names may reach the document (a free-text BAND/MODE could carry a
# callsign or locator). Anything else becomes "unknown" / "OTHER".
BANDS = frozenset(b[0] for b in _BANDS) | {"unknown"}
# ADIF 3.1 Mode enumeration (adif.org, "Mode"). Common submodes are mapped to their
# mode by SUBMODES below; any other value becomes "OTHER".
MODES = frozenset({
    "AM", "ARDOP", "ATV", "CHIP", "CLO", "CONTESTI", "CW", "DIGITALVOICE", "DOMINO",
    "DYNAMIC", "FAX", "FM", "FSK441", "FT8", "HELL", "ISCAT", "JT4", "JT6M", "JT9", "JT44",
    "JT65", "MFSK", "MSK144", "MT63", "OLIVIA", "OPERA", "PAC", "PAX", "PKT", "PSK",
    "PSK2K", "Q15", "QRA64", "ROS", "RTTY", "RTTYM", "SSB", "SSTV", "T10", "THOR", "THRB",
    "TOR", "V4", "VOI", "WINMOR", "WSPR"}) | {"OTHER", "unknown"}
PATHS = frozenset(p.value for p in Path)
# ADIF 3.1 submodes that people commonly type or other programs write as MODE.
SUBMODES = {
    "FT4": "MFSK", "FST4": "MFSK", "FST4W": "MFSK", "JS8": "MFSK", "Q65": "MFSK",
    "USB": "SSB", "LSB": "SSB",
    "PSK31": "PSK", "PSK63": "PSK", "PSK125": "PSK", "BPSK31": "PSK", "QPSK31": "PSK",
    "DMR": "DIGITALVOICE", "DSTAR": "DIGITALVOICE", "C4FM": "DIGITALVOICE",
    "FREEDV": "DIGITALVOICE", "M17": "DIGITALVOICE",
}
_COUNTRIES_KEYS = {"catalog", "catalog_version", "denominator", "reached", "qsl_received",
                   "qso_without_country", "qso_not_counted_code"}
_MONTH = re.compile(r"[0-9]{4}-(0[1-9]|1[0-2])")


def normalize_mode(raw) -> str:
    """Closed-list mode for the aggregate: ADIF mode, mapped submode, OTHER or unknown."""
    m = (raw or "").strip().upper()
    if not m:
        return "unknown"
    m = SUBMODES.get(m, m)
    return m if m in MODES else "OTHER"


DEFAULT_MIN_CELL = 3
_KINDS = tuple(k.value for k in Kind)
_TOP = {"contract", "version", "generated_utc", "period", "publication", "min_cell",
        "totals", "reached", "cells", "suppressed", "countries"}
_CELL = {"kind", "band", "mode", "path", "count"}


def _month(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m")


def _country_block(qsos, catalog: dict) -> dict:
    counted = {c["code"] for c in catalog["countries"]}
    reached, qsl, without, edge = set(), set(), 0, 0
    for e in qsos:
        code = (e.country or "").strip().upper()
        if not code:
            without += 1
        elif code in counted:
            reached.add(code)
            if e.qsl_rcvd:
                qsl.add(code)
        else:   # the model only admits catalog codes: this is a listed edge case
            edge += 1
    return {"catalog": catalog["contract"], "catalog_version": catalog["version"],
            "denominator": catalog["denominator"], "reached": sorted(reached),
            "qsl_received": sorted(qsl), "qso_without_country": without,
            "qso_not_counted_code": edge}


def build(entries, *, generated_utc: datetime, min_cell: int = DEFAULT_MIN_CELL,
          catalog: dict | None = None) -> dict:
    """Aggregate `entries` (Entry objects) into a v2 document. `catalog` is the
    country catalog (default: the shipped `borg.logbook.countries`)."""
    if not isinstance(min_cell, int) or isinstance(min_cell, bool) or min_cell < 1:
        raise ValueError("min_cell must be a positive integer")
    if generated_utc.tzinfo is None:
        raise ValueError("generated_utc must be timezone-aware")
    cat = _countries.load() if catalog is None else catalog
    es: list[Entry] = [e.validated() for e in entries]
    totals = Counter({k: 0 for k in _KINDS})
    cells: Counter = Counter()
    qsl = 0
    for e in es:
        totals[e.kind.value] += 1
        band = e.band if e.band in BANDS else "unknown"
        mode = normalize_mode(e.mode)
        cells[(e.kind.value, band, mode, e.path.value)] += 1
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
        "countries": _country_block([e for e in es if e.kind is Kind.QSO], cat),
    }
    errors = validate(doc, catalog=cat)
    if errors:   # a bug here must never produce a document
        raise AssertionError(errors)
    return doc


def _nat(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v >= 0


def validate(doc, *, catalog: dict | None = None) -> list[str]:
    """Structural and privacy checks of a v2 document against the country catalog
    (default: the shipped one). Empty list = valid. Never raises on malformed input;
    it reports it."""
    try:
        return _validate(doc, _countries.load() if catalog is None else catalog)
    except (TypeError, AttributeError, KeyError, ValueError, IndexError) as exc:
        return [f"malformed document: {type(exc).__name__}: {exc}"]


def _codes(v) -> bool:
    return (isinstance(v, list) and all(isinstance(c, str) for c in v)
            and v == sorted(set(v)))


def _validate(doc, catalog: dict) -> list[str]:
    err: list[str] = []
    if not isinstance(doc, dict):
        return ["document must be an object"]
    if set(doc) != _TOP:
        err.append(f"top-level keys must be exactly {sorted(_TOP)}, got {sorted(doc)}")
        return err
    if doc["contract"] != CONTRACT or doc["version"] != VERSION:
        err.append("wrong contract or version")
    g = doc["generated_utc"]
    try:
        ok = (isinstance(g, str) and len(g) == 20
              and datetime.strptime(g, "%Y-%m-%dT%H:%M:%SZ") is not None)
    except ValueError:
        ok = False
    if not ok:
        err.append("generated_utc must be YYYY-MM-DDTHH:MM:SSZ")
    for name, keys in (("reached", {"qso_operator_confirmed", "qsl_received"}),
                       ("suppressed", {"cells", "entries"}),
                       ("countries", _COUNTRIES_KEYS),
                       ("publication", {"approved", "gate"})):
        if not isinstance(doc[name], dict) or set(doc[name]) != keys:
            err.append(f"{name} must have exactly the keys {sorted(keys)}")
    if not isinstance(doc["cells"], list):
        err.append("cells must be a list")
    if not isinstance(doc["totals"], dict):
        err.append("totals must be an object")
    if err:
        return err
    if doc["publication"] != {"approved": False,
                              "gate": "#25 privacy gate, decided by a person"}:
        err.append("publication.approved must be false; approval happens only in the #25 gate")
    m = doc["min_cell"]
    if not _nat(m) or m < 1:
        err.append("min_cell must be a positive integer")
        return err
    if set(doc["totals"]) != set(_KINDS) or not all(_nat(v) for v in doc["totals"].values()):
        err.append("totals must have a non-negative count for each kind")
        return err
    rq = doc["reached"]["qso_operator_confirmed"]
    if not _nat(rq) or rq != doc["totals"]["qso"]:
        err.append("reached counts only operator-confirmed QSOs")
    q = doc["reached"]["qsl_received"]
    if not _nat(q) or q > doc["totals"]["qso"]:
        err.append("qsl_received must be between 0 and the number of QSOs")
    shown = 0
    for c in doc["cells"]:
        if not isinstance(c, dict) or set(c) != _CELL:
            err.append(f"cell keys must be exactly {sorted(_CELL)}")
            continue
        if c["kind"] not in _KINDS:
            err.append(f"unknown kind {c['kind']!r}")
        if c["band"] not in BANDS:
            err.append(f"band not in the closed band list: {c['band']!r}")
        if c["mode"] not in MODES:
            err.append(f"mode not in the closed mode list: {c['mode']!r}")
        if c["path"] not in PATHS:
            err.append(f"unknown path {c['path']!r}")
        if not _nat(c["count"]) or c["count"] < m:
            err.append(f"cell below min_cell: {c}")
        else:
            shown += c["count"]
    s = doc["suppressed"]
    if not (_nat(s["cells"]) and _nat(s["entries"])):
        err.append("suppressed counts must be non-negative integers")
    elif (s["cells"] == 0) != (s["entries"] == 0):
        err.append("suppressed cells and entries must both be zero or both be positive")
    elif shown + s["entries"] != sum(doc["totals"].values()):
        err.append("cells plus suppressed entries must add up to the totals")
    err += _validate_countries(doc["countries"], doc["totals"]["qso"], catalog)
    p = doc["period"]
    if (p is None) != (sum(doc["totals"].values()) == 0):
        err.append("period is given exactly when there are entries")
    elif p is not None and (set(p) != {"first_month", "last_month"} or not all(
            isinstance(v, str) and _MONTH.fullmatch(v) for v in p.values())):
        err.append("period must be months YYYY-MM only")
    elif p is not None and p["first_month"] > p["last_month"]:
        err.append("period.first_month must not be after last_month")
    return err


def _validate_countries(c: dict, qsos: int, catalog: dict) -> list[str]:
    err: list[str] = []
    if (c["catalog"] != catalog["contract"] or not _nat(c["catalog_version"])
            or not _nat(c["denominator"]) or c["catalog_version"] != catalog["version"]
            or c["denominator"] != catalog["denominator"]):
        err.append("countries must name the catalog, its version and its denominator")
    counted = {x["code"] for x in catalog["countries"]}
    if not _codes(c["reached"]) or not set(c["reached"]) <= counted:
        err.append("countries.reached must be sorted, distinct codes of the catalog")
        return err
    if not _codes(c["qsl_received"]) or not set(c["qsl_received"]) <= set(c["reached"]):
        err.append("countries.qsl_received must be sorted, distinct codes among reached")
    w, n = c["qso_without_country"], c["qso_not_counted_code"]
    if not (_nat(w) and _nat(n)):
        err.append("countries counters must be non-negative integers")
    elif len(c["reached"]) + w + n > qsos:
        err.append("countries cannot come from more QSOs than there are")
    return err
