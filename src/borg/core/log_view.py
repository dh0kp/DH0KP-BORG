# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""LOG workspace data for the COMMAND DECK (#275): GET /v0/log.

Contract ``borg.core.log-view`` 0.4. Stage A (ADR-0016): read-only.

The view shows the latest entries of the station logbook (#31, docs/LOGBOOK.md),
newest first, with the stored DXCC hint and its ADIF comparison (schema 2), and
counts per band, mode, kind and DXCC check over the whole logbook.

Search (0.2): the criteria of the logbook CLI (``borg.logbook.search``):
``call`` (exact or with ``*``/``?``), ``band``, ``mode``, ``path``, ``since`` and
``until``. All given criteria must hold; ``total`` then counts the matching
entries, ``logbook_total`` the whole logbook, and the counts stay over the
whole logbook. A filter only selects; it never changes an entry.

DXCC coverage (0.4): ``dxcc_coverage`` counts the distinct DXCC numbers of the
stored hints over the whole logbook, for confirmed QSOs, QSOs with a QSL
received and receptions (rx_event + swl) apart; candidates count for none. The
denominator is given only when every counted hint comes from the bundled table
(data/cty/, ``borg.logbook.cty.BUNDLED_DXCC_ENTITIES``), else it is null. The
hints come from the callsign prefix: a hint, not proof of location, and no
table is loaded here.

Read-only: ``LogReader`` opens the file with a SQLite ``mode=ro`` URI for each
read and closes it again. It never creates, migrates or changes a file; a
missing path is reported, not created. No write path exists: confirming,
correcting and importing stay with the logbook CLI and API, and every action
in ``actions`` is disabled with its reason.

Fail safe: no logbook configured, a missing, unreadable or foreign file, a
schema newer than this code knows, or any other error give ``available``
false, no entries and no counts, never old or partial data.

Privacy: each entry is reduced to a fixed allow-list of fields
(``ENTRY_FIELDS``). ``owner_id``, operator names (``operator_confirmed_by``,
``call_checked_by``), the own callsign, locators, notes, reports, repeater ids
and the extra ADIF fields are never part of the view.
"""
from __future__ import annotations

import os
import sqlite3
import urllib.parse

from borg.logbook import cty, dxcc, search
from borg.logbook.store import MIN_VERIFY_VERSION, SCHEMA_VERSION, _load

CONTRACT = "borg.core.log-view"
VERSION = "0.4"
UNAVAILABLE_RX = "UNAVAILABLE/RX"
AVAILABLE = "AVAILABLE"
DEFAULT_LIMIT = 50
MAX_LIMIT = 200
MAX_OFFSET = 10**9
FILTER_KEYS = ("call", "band", "mode", "path", "since", "until", "country")
MAX_FILTER_VALUE = 64
ENTRY_FIELDS = ("id", "kind", "start_utc", "call", "band", "mode", "rx_mhz", "tx_mhz", "path",
                "source", "operator_confirmed", "call_checked", "qsl_rcvd", "country", "dxcc")
HINT_FIELDS = ("entity", "prefix", "is_dxcc", "adif_check", "mismatch", "cty_version")
COUNT_KEYS = ("band", "mode", "kind", "country", "dxcc_check")
COVERAGE_GROUPS = ("qso_operator_confirmed", "qsl_received", "received")
COVERAGE_BASIS = "stored DXCC hints from the callsign prefix; a hint, not proof of location"
DECK_REASON = ("COMMAND DECK is read-only (stage A, #275): the logbook is changed only "
               "through its CLI/API by the operator (#31)")
ACTIONS = (
    ("confirm-qso", "Confirm QSO", "write"),
    ("correct", "Correct entry", "write"),
    ("import-adif", "Import ADIF", "write"),
)
_ACTION_REASON = {
    "confirm-qso": "only an operator action through Logbook.confirm_qso() creates a QSO",
    "correct": "corrections need by and reason through Logbook.correct()",
    "import-adif": "import with python3 -m borg.logbook import-adif",
}


class LogUnavailable(Exception):
    """The logbook cannot be shown; the message is a short fixed reason."""


def parse_page(query: dict) -> tuple[int, int]:
    """``limit`` (1..MAX_LIMIT, default DEFAULT_LIMIT) and ``offset`` (0..MAX_OFFSET)
    from the query; ValueError with the reason otherwise."""
    unknown = set(query) - {"limit", "offset"}
    if unknown:
        raise ValueError(f"unknown query: {', '.join(sorted(unknown))}")
    out = []
    for name, default, lo, hi in (("limit", DEFAULT_LIMIT, 1, MAX_LIMIT),
                                  ("offset", 0, 0, MAX_OFFSET)):
        raw = query.get(name)
        if raw is None:
            out.append(default)
            continue
        if not (raw.isascii() and raw.isdigit() and len(raw) <= 10) or not lo <= int(raw) <= hi:
            raise ValueError(f"{name} must be an integer {lo}..{hi}")
        out.append(int(raw))
    return out[0], out[1]


def parse_query(query: dict):
    """``(limit, offset, filter)`` from the query; ``filter`` is a checked
    ``search.Filter`` or None without criteria. ValueError with the reason otherwise."""
    page = {k: v for k, v in query.items() if k in ("limit", "offset")}
    crit = {k: v for k, v in query.items() if k not in page}
    unknown = set(crit) - set(FILTER_KEYS)
    if unknown:
        raise ValueError(f"unknown query: {', '.join(sorted(unknown))}")
    limit, offset = parse_page(page)
    for k, v in crit.items():
        if not (isinstance(v, str) and v.isascii() and v.isprintable() and 0 < len(v) <= MAX_FILTER_VALUE):
            raise ValueError(f"{k} must be 1..{MAX_FILTER_VALUE} printable ASCII characters")
    if not crit:
        return limit, offset, None
    try:
        flt = search.Filter(**crit).checked()
    except (ValueError, TypeError) as e:
        raise ValueError(str(e) or "bad filter") from None
    return limit, offset, flt


def filter_doc(flt) -> dict | None:
    """The applied criteria for the view (normalized), None without a filter."""
    if flt is None:
        return None
    return {"call": flt.call, "band": flt.band, "mode": flt.mode,
            "path": None if flt.path is None else flt.path.value,
            "since": None if flt.since is None else flt.since.isoformat(),
            "until": None if flt.until is None else flt.until.isoformat(),
            "country": flt.country}


class LogReader:
    """Read-only logbook backend: a ``mode=ro`` SQLite connection per read."""

    kind = "sqlite"

    def __init__(self, path, timeout: float = 1.0):
        self.path = os.path.abspath(os.fspath(path))
        self.timeout = timeout

    def _connect(self) -> sqlite3.Connection:
        # Checked first: never let SQLite decide what a missing path means.
        if not os.path.isfile(self.path):
            raise LogUnavailable("logbook file not found")
        uri = f"file:{urllib.parse.quote(self.path)}?mode=ro"
        return sqlite3.connect(uri, uri=True, timeout=self.timeout)

    def read(self, limit: int, offset: int, flt=None) -> dict:
        con = self._connect()
        try:
            (version,) = con.execute("PRAGMA user_version").fetchone()
            if not MIN_VERIFY_VERSION <= version <= SCHEMA_VERSION:
                raise LogUnavailable(f"unsupported logbook schema {version}")
            (total,) = con.execute("SELECT COUNT(*) FROM entries").fetchone()
            counts = {}
            for key in ("band", "mode", "kind"):
                rows = con.execute(f"SELECT {key}, COUNT(*) FROM entries GROUP BY {key}")
                counts[key] = _count_rows(rows)
            # country as recorded by the operator (#31), kept in the entry's JSON
            counts["country"] = _count_rows(con.execute(
                "SELECT json_extract(data, '$.country'), COUNT(*) FROM entries GROUP BY 1"),
                none="none")
            logbook_total = total
            if flt is None:
                rows = con.execute("SELECT id, data FROM entries ORDER BY start_utc DESC, id DESC"
                                   " LIMIT ? OFFSET ?", (limit, offset)).fetchall()
                loaded = [(eid, _load(data)) for eid, data in rows]
            else:
                every = [(eid, _load(data)) for eid, data in con.execute(
                    "SELECT id, data FROM entries ORDER BY start_utc DESC, id DESC")]
                matched = [(eid, e) for eid, e in every if flt.matches(e)]
                total = len(matched)
                loaded = matched[offset:offset + limit]
            hints = {}
            if version >= 2:
                counts["dxcc_check"] = _count_rows(con.execute(
                    "SELECT adif_check, COUNT(*) FROM dxcc_hints GROUP BY adif_check"),
                    none="none")
                ids = [r[0] for r in loaded]
                if ids:
                    q = ("SELECT entry_id, entity, prefix, is_dxcc, adif_check, cty_version"
                         f" FROM dxcc_hints WHERE entry_id IN ({','.join('?' * len(ids))})")
                    hints = {r[0]: r[1:] for r in con.execute(q, ids)}
                coverage = _coverage(con.execute(
                    "SELECT e.kind, json_extract(e.data, '$.qsl_rcvd'), h.dxcc_number,"
                    " h.cty_version, h.cty_sha256 FROM entries e JOIN dxcc_hints h"
                    " ON h.entry_id = e.id WHERE h.is_dxcc = 1 AND h.dxcc_number IS NOT NULL"))
            else:
                counts["dxcc_check"] = []  # schema 1: no hint table yet
                coverage = _coverage([])
            entries = []
            for eid, e in loaded:
                if e.id != eid:
                    raise LogUnavailable("stored entry id does not match")
                entries.append(_entry(e, hints.get(eid)))
        finally:
            con.close()
        return {"schema": version, "total": total, "logbook_total": logbook_total,
                "entries": entries, "counts": counts, "dxcc_coverage": coverage}


def _coverage(rows) -> dict:
    """dxcc_coverage from (kind, qsl_rcvd, dxcc_number, cty_version, cty_sha256) rows."""
    got = {g: set() for g in COVERAGE_GROUPS}
    sources = set()
    for kind, qsl, number, version, sha in rows:
        if kind == "qso":
            got["qso_operator_confirmed"].add(number)
            if qsl:
                got["qsl_received"].add(number)
        elif kind in ("rx_event", "swl"):
            got["received"].add(number)
        else:
            continue
        sources.add((version, sha))
    bundled = sources == {(cty.BUNDLED_VERSION, cty.BUNDLED_SHA256)}
    doc = {g: len(got[g]) for g in COVERAGE_GROUPS}
    doc.update(denominator=cty.BUNDLED_DXCC_ENTITIES if bundled else None,
               sources=[{"cty_version": v, "cty_sha256": s}
                        for v, s in sorted(sources, key=lambda x: (str(x[0]), str(x[1])))],
               basis=COVERAGE_BASIS)
    return doc


def _empty() -> dict:
    return {"schema": None, "total": 0, "logbook_total": 0, "entries": [],
            "counts": {k: [] for k in COUNT_KEYS}, "dxcc_coverage": _coverage([])}


def _count_rows(rows, none: str = "unknown") -> list:
    merged: dict = {}
    for value, n in rows:
        key = str(value) if value not in (None, "") else none
        merged[key] = merged.get(key, 0) + n
    return [{"value": k, "count": merged[k]} for k in sorted(merged)]


def _entry(e, hint) -> dict:
    """The allow-listed fields of one entry (ENTRY_FIELDS); nothing else."""
    h = None
    if hint is not None:
        entity, prefix, is_dxcc, check, cty_version = hint
        h = {"entity": entity, "prefix": prefix,
             "is_dxcc": None if is_dxcc is None else bool(is_dxcc),
             "adif_check": check, "mismatch": check == dxcc.MISMATCH, "cty_version": cty_version}
    return {"id": e.id, "kind": e.kind.value, "start_utc": e.start_utc.isoformat(),
           "call": e.call, "band": e.band, "mode": e.mode, "rx_mhz": e.rx_mhz, "tx_mhz": e.tx_mhz,
           "path": e.path.value, "source": e.source,
           "operator_confirmed": e.operator_confirmed_at is not None,
           "call_checked": e.call_checked_at is not None, "qsl_rcvd": e.qsl_rcvd is True,
           "country": e.country, "dxcc": h}


def available(reader) -> bool:
    """True when the logbook can be read right now (for the module manifest)."""
    return view(reader, 1, 0)["available"]


def view(reader, limit: int = DEFAULT_LIMIT, offset: int = 0, flt=None) -> dict:
    """Build the log view. ``reader`` is None or has ``kind`` and ``read(limit, offset[, flt])``;
    ``flt`` is a checked ``search.Filter`` (see parse_query) or None."""
    data = _empty()
    if reader is None:
        source = {"kind": "none", "status": "none", "error": "no logbook configured"}
    else:
        source = {"kind": str(getattr(reader, "kind", "unknown")), "status": "ok", "error": None}
        try:
            data = reader.read(limit, offset) if flt is None else reader.read(limit, offset, flt)
        except LogUnavailable as e:
            source.update(status="error", error=str(e))
        except Exception as e:  # any failure: unavailable, never old or partial data
            source.update(status="error", error=type(e).__name__)
        if source["status"] == "error":
            data = _empty()
    ok = source["status"] == "ok"
    shown = len(data["entries"])
    nxt = offset + shown if ok and offset + shown < data["total"] else None
    actions = [{"id": aid, "label": label, "kind": kind, "enabled": False,
                "reason": f"{DECK_REASON}; {_ACTION_REASON[aid]}"} for aid, label, kind in ACTIONS]
    return {"contract": CONTRACT, "version": VERSION, "stage": "A", "read_only": True,
            "tx_authority": False, "available": ok,
            "display_state": AVAILABLE if ok else UNAVAILABLE_RX, "source": source,
            "schema": data["schema"], "total": data["total"],
            "logbook_total": data.get("logbook_total", data["total"]), "filter": filter_doc(flt),
            "limit": limit, "offset": offset,
            "next_offset": nxt, "entries": data["entries"], "counts": data["counts"],
            "dxcc_coverage": data.get("dxcc_coverage", _coverage([])), "actions": actions}
