# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""LOG workspace data for the COMMAND DECK (#275): GET /v0/log.

Contract ``borg.core.log-view`` 0.1. Stage A (ADR-0016): read-only.

The view shows the latest entries of the station logbook (#31, docs/LOGBOOK.md),
newest first, with the stored DXCC hint and its ADIF comparison (schema 2), and
counts per band, mode, kind and DXCC check over the whole logbook.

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

from borg.logbook import dxcc
from borg.logbook.store import MIN_VERIFY_VERSION, SCHEMA_VERSION, _load

CONTRACT = "borg.core.log-view"
VERSION = "0.1"
UNAVAILABLE_RX = "UNAVAILABLE/RX"
AVAILABLE = "AVAILABLE"
DEFAULT_LIMIT = 50
MAX_LIMIT = 200
MAX_OFFSET = 10**9
ENTRY_FIELDS = ("id", "kind", "start_utc", "call", "band", "mode", "rx_mhz", "tx_mhz", "path",
                "source", "operator_confirmed", "call_checked", "qsl_rcvd", "dxcc")
HINT_FIELDS = ("entity", "prefix", "is_dxcc", "adif_check", "mismatch", "cty_version")
COUNT_KEYS = ("band", "mode", "kind", "dxcc_check")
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

    def read(self, limit: int, offset: int) -> dict:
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
            rows = con.execute("SELECT id, data FROM entries ORDER BY start_utc DESC, id DESC"
                               " LIMIT ? OFFSET ?", (limit, offset)).fetchall()
            hints = {}
            if version >= 2:
                counts["dxcc_check"] = _count_rows(con.execute(
                    "SELECT adif_check, COUNT(*) FROM dxcc_hints GROUP BY adif_check"),
                    none="none")
                ids = [r[0] for r in rows]
                if ids:
                    q = ("SELECT entry_id, entity, prefix, is_dxcc, adif_check, cty_version"
                         f" FROM dxcc_hints WHERE entry_id IN ({','.join('?' * len(ids))})")
                    hints = {r[0]: r[1:] for r in con.execute(q, ids)}
            else:
                counts["dxcc_check"] = []  # schema 1: no hint table yet
            entries = []
            for eid, data in rows:
                e = _load(data)
                if e.id != eid:
                    raise LogUnavailable("stored entry id does not match")
                entries.append(_entry(e, hints.get(eid)))
        finally:
            con.close()
        return {"schema": version, "total": total, "entries": entries, "counts": counts}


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
           "dxcc": h}


def available(reader) -> bool:
    """True when the logbook can be read right now (for the module manifest)."""
    return view(reader, 1, 0)["available"]


def view(reader, limit: int = DEFAULT_LIMIT, offset: int = 0) -> dict:
    """Build the log view. ``reader`` is None or has ``kind`` and ``read(limit, offset)``."""
    data = {"schema": None, "total": 0, "entries": [], "counts": {k: [] for k in COUNT_KEYS}}
    if reader is None:
        source = {"kind": "none", "status": "none", "error": "no logbook configured"}
    else:
        source = {"kind": str(getattr(reader, "kind", "unknown")), "status": "ok", "error": None}
        try:
            data = reader.read(limit, offset)
        except LogUnavailable as e:
            source.update(status="error", error=str(e))
        except Exception as e:  # any failure: unavailable, never old or partial data
            source.update(status="error", error=type(e).__name__)
        if source["status"] == "error":
            data = {"schema": None, "total": 0, "entries": [],
                    "counts": {k: [] for k in COUNT_KEYS}}
    ok = source["status"] == "ok"
    shown = len(data["entries"])
    nxt = offset + shown if ok and offset + shown < data["total"] else None
    actions = [{"id": aid, "label": label, "kind": kind, "enabled": False,
                "reason": f"{DECK_REASON}; {_ACTION_REASON[aid]}"} for aid, label, kind in ACTIONS]
    return {"contract": CONTRACT, "version": VERSION, "stage": "A", "read_only": True,
            "tx_authority": False, "available": ok,
            "display_state": AVAILABLE if ok else UNAVAILABLE_RX, "source": source,
            "schema": data["schema"], "total": data["total"], "limit": limit, "offset": offset,
            "next_offset": nxt, "entries": data["entries"], "counts": data["counts"],
            "actions": actions}
