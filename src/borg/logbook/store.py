# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""SQLite-backed logbook with revision history and migrations."""
from __future__ import annotations

import json
import os
import sqlite3
import urllib.parse
import uuid
from dataclasses import asdict, replace
from datetime import datetime, timezone

from . import dxcc
from .model import ADIF_CORE_FIELDS, SOURCED_FIELDS, Entry, Kind, Path, parse_utc

SCHEMA_VERSION = 2
# Oldest schema verify() and restore() accept; restore migrates it to SCHEMA_VERSION.
MIN_VERIFY_VERSION = 1
_MIGRATIONS = {
    1: """
    CREATE TABLE entries (
        id TEXT PRIMARY KEY,
        kind TEXT NOT NULL CHECK (kind IN ('rx_event','swl','qso_candidate','qso')),
        call TEXT,
        start_utc TEXT NOT NULL,
        band TEXT,
        mode TEXT,
        data TEXT NOT NULL,
        created_utc TEXT NOT NULL,
        updated_utc TEXT NOT NULL
    );
    CREATE INDEX entries_call ON entries(call);
    CREATE INDEX entries_start ON entries(start_utc);
    CREATE TABLE revisions (
        rev INTEGER PRIMARY KEY AUTOINCREMENT,
        entry_id TEXT NOT NULL REFERENCES entries(id),
        at_utc TEXT NOT NULL,
        by TEXT NOT NULL,
        reason TEXT NOT NULL,
        before TEXT,
        after TEXT NOT NULL
    );
    """,
    # 2 (#31): DXCC entity hint from the callsign prefix (CTY.DAT), derived data kept
    # apart from the entry and its revisions. Old entries get a row only by
    # backfill_dxcc_hints(). No semicolons inside: the script is split on them.
    2: """
    CREATE TABLE dxcc_hints (
        entry_id TEXT PRIMARY KEY REFERENCES entries(id),
        call TEXT NOT NULL,
        entity TEXT,
        dxcc_number INTEGER,
        is_dxcc INTEGER CHECK (is_dxcc IN (0, 1)),
        prefix TEXT,
        exact INTEGER CHECK (exact IN (0, 1)),
        continent TEXT,
        cq_zone INTEGER,
        itu_zone INTEGER,
        cty_version TEXT,
        cty_sha256 TEXT,
        adif_dxcc TEXT,
        adif_country TEXT,
        adif_check TEXT CHECK (adif_check IN ('match', 'mismatch', 'unchecked')),
        basis TEXT NOT NULL,
        computed_utc TEXT NOT NULL
    );
    CREATE INDEX dxcc_hints_check ON dxcc_hints(adif_check);
    """,
}

_HINT_COLUMNS = tuple(dxcc.StoredHint.__dataclass_fields__)


# Fields the operator confirmed; changing them invalidates the confirmation.
CORE_FIELDS = {"call_raw", "own_call", "start_utc", "end_utc", "rx_mhz", "tx_mhz", "mode",
               "path", "repeater_id", "rst_sent", "rst_rcvd"}


def _core_part(extra) -> dict:
    """Core ADIF fields inside `extra`, keys upper-cased (ADIF names are case-insensitive)."""
    if not isinstance(extra, dict):
        return {"<invalid>": repr(extra)}
    return {str(k).upper(): v for k, v in extra.items() if str(k).upper() in ADIF_CORE_FIELDS}


def dedup_key(e: Entry) -> tuple:
    """Import dedup key of a validated entry: normalized call, band, mode, start minute."""
    return (e.call, e.band, (e.mode or "").upper(), e.start_utc.isoformat()[:16])


class LogbookError(Exception):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _dump(e: Entry) -> str:
    d = asdict(e)
    for k, v in d.items():
        if isinstance(v, datetime):
            d[k] = v.isoformat()
        elif isinstance(v, (Kind, Path)):
            d[k] = v.value
    return json.dumps(d, sort_keys=True)


def _load(s: str) -> Entry:
    d = json.loads(s)
    for k in ("start_utc", "end_utc", "operator_confirmed_at", "call_checked_at"):
        if d.get(k):
            d[k] = parse_utc(d[k])
    d["kind"], d["path"] = Kind(d["kind"]), Path(d["path"])
    return Entry(**d)


def verify(path: str) -> int:
    """Check a logbook file without changing it: SQLite integrity, a schema
    version from MIN_VERIFY_VERSION to the current one (an older file, e.g. a
    schema-1 backup, is checked as that schema: no DXCC hint table before schema
    2), every entry loads and validates under its own id, and
    every revision holds readable JSON, and `before` is empty exactly on the first
    revision of each entry; every revision belongs to an entry and every entry has
    a history. Returns the entry count; raises
    `LogbookError` with the first problem, also for a missing table or column."""
    if not os.path.isfile(path):
        raise LogbookError(f"{path} is not a file")
    try:
        con = sqlite3.connect(f"file:{urllib.parse.quote(os.path.abspath(path))}?mode=ro",
                              uri=True)
    except sqlite3.Error as exc:
        raise LogbookError(f"{path} cannot be opened: {exc}") from None
    try:
        try:
            (check,) = con.execute("PRAGMA integrity_check").fetchone()
            (version,) = con.execute("PRAGMA user_version").fetchone()
        except sqlite3.Error as exc:
            raise LogbookError(f"{path} is not a readable SQLite logbook: {exc}") from None
        if check != "ok":
            raise LogbookError(f"{path} failed the integrity check: {check}")
        if not MIN_VERIFY_VERSION <= version <= SCHEMA_VERSION:
            raise LogbookError(f"{path} has schema {version}, expected "
                               f"{MIN_VERIFY_VERSION} to {SCHEMA_VERSION}")
        try:
            return _verify_rows(con, path, version)
        except sqlite3.Error as exc:     # e.g. a missing table or column, a locked file
            raise LogbookError(f"{path}: cannot read the logbook tables: {exc}") from None
    finally:
        con.close()


def _verify_rows(con, path: str, version: int = SCHEMA_VERSION) -> int:
    n, ids = 0, set()
    for eid, data in con.execute("SELECT id, data FROM entries"):
        try:
            e = _load(data).validated()
        except Exception as exc:     # JSON, field or rule error in a stored entry
            raise LogbookError(f"{path}: entry {eid} is invalid: {exc}") from None
        if e.id != eid:
            raise LogbookError(f"{path}: entry {eid} stores id {e.id}")
        ids.add(eid)
        n += 1
    seen = set()
    for rid, entry_id, before, after in con.execute(
            "SELECT rev, entry_id, before, after FROM revisions ORDER BY rev"):
        first = entry_id not in seen
        seen.add(entry_id)
        if (before is None) != first:
            raise LogbookError(f"{path}: revision {rid} of entry {entry_id} "
                               + ("has no previous state" if before is None
                                  else "is the first one but has a previous state"))
        for name, text in (("before", before), ("after", after)):
            if name == "before" and text is None:
                continue                 # the first revision of an entry, checked above
            try:
                json.loads(text)
            except (TypeError, ValueError):
                raise LogbookError(f"{path}: revision {rid} has no readable '{name}'") from None
        if entry_id not in ids:
            raise LogbookError(f"{path}: revision {rid} belongs to no entry ({entry_id})")
    missing = ids - seen
    if missing:
        raise LogbookError(f"{path}: entry {min(missing)} has no revision history")
    if version < 2:                      # schema 1 has no dxcc_hints table yet
        return n
    calls = {eid: _load(data).call for eid, data in con.execute("SELECT id, data FROM entries")}
    for eid, call in con.execute("SELECT entry_id, call FROM dxcc_hints"):
        if eid not in calls:
            raise LogbookError(f"{path}: DXCC hint belongs to no entry ({eid})")
        if calls[eid] != call:
            raise LogbookError(f"{path}: DXCC hint of entry {eid} is for {call}, "
                               f"not {calls[eid]}")
    return n


def _hint_from_row(row) -> dxcc.StoredHint:
    d = dict(zip(_HINT_COLUMNS, row))
    for k in ("is_dxcc", "exact"):
        if d[k] is not None:
            d[k] = bool(d[k])
    return dxcc.StoredHint(**d)


class Logbook:
    """`cty`: an optional borg.logbook.cty.CtyTable. When set, every entry with a
    callsign that is added or imported gets a stored DXCC hint (#31)."""

    def __init__(self, path: str = ":memory:", cty=None):
        self.cty = cty
        self.db = sqlite3.connect(path)
        try:
            self.db.execute("PRAGMA foreign_keys = ON")
            self._migrate()
        except BaseException:
            self.db.close()
            raise

    @classmethod
    def snapshot(cls, path: str) -> "Logbook":
        """In-memory copy of the logbook at `path`, read through a read-only
        connection; the file is never created, migrated or changed. A missing file
        gives an empty logbook if its directory exists, as `Logbook(path)` would."""
        p = os.path.abspath(path)
        mem = sqlite3.connect(":memory:")
        try:
            if os.path.exists(p):
                src = sqlite3.connect(f"file:{urllib.parse.quote(p)}?mode=ro", uri=True)
                try:
                    src.backup(mem)
                finally:
                    src.close()
            elif not os.path.isdir(os.path.dirname(p)):
                raise LogbookError(f"directory of {path} does not exist")
            lb = cls.__new__(cls)
            lb.cty = None
            lb.db = mem
            lb.db.execute("PRAGMA foreign_keys = ON")
            lb._migrate()
            return lb
        except BaseException:
            mem.close()
            raise

    def close(self) -> None:
        self.db.close()

    def _migrate(self) -> None:
        (version,) = self.db.execute("PRAGMA user_version").fetchone()
        if version > SCHEMA_VERSION:
            raise LogbookError(f"database schema {version} is newer than supported {SCHEMA_VERSION}")
        for v in range(version + 1, SCHEMA_VERSION + 1):
            # One transaction per step (no executescript: it commits implicitly).
            self.db.execute("BEGIN")
            try:
                for stmt in filter(str.strip, _MIGRATIONS[v].split(";")):
                    self.db.execute(stmt)
                self.db.execute(f"PRAGMA user_version = {v}")
                self.db.commit()
            except BaseException:
                self.db.rollback()
                raise

    # -- write ----------------------------------------------------------------
    def _write(self, e: Entry, by: str, reason: str, before: str | None) -> None:
        now, data = _now(), _dump(e)
        self.db.execute(
            "INSERT INTO entries (id, kind, call, start_utc, band, mode, data, created_utc, updated_utc)"
            " VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET kind=excluded.kind,"
            " call=excluded.call, start_utc=excluded.start_utc, band=excluded.band,"
            " mode=excluded.mode, data=excluded.data, updated_utc=excluded.updated_utc",
            (e.id, e.kind.value, e.call, e.start_utc.isoformat(), e.band, e.mode, data, now, now))
        self.db.execute("INSERT INTO revisions (entry_id, at_utc, by, reason, before, after)"
                        " VALUES (?,?,?,?,?,?)", (e.id, now, by, reason, before, data))

    def _store_hint(self, e: Entry, table) -> bool:
        """Write the DXCC hint row of `e` (replacing an older one); inside the
        caller's transaction. False if the entry has no callsign."""
        h = dxcc.build(e, table, _now())
        if h is None:
            return False
        vals = [int(v) if isinstance(v, bool) else v
                for v in (getattr(h, c) for c in _HINT_COLUMNS)]
        self.db.execute(f"INSERT OR REPLACE INTO dxcc_hints ({', '.join(_HINT_COLUMNS)})"
                        f" VALUES ({', '.join('?' * len(_HINT_COLUMNS))})", vals)
        return True

    @staticmethod
    def _no_direct_qso(e: Entry) -> None:
        if e.kind is Kind.QSO or e.operator_confirmed_by or e.operator_confirmed_at:
            raise LogbookError("a QSO can only be created with confirm_qso()")
        if e.call_checked_by or e.call_checked_at:
            raise LogbookError("a callsign is checked only with confirm_swl()")

    def _prepare_new(self, entry: Entry) -> Entry:
        e = entry.validated()
        self._no_direct_qso(e)
        e = replace(e, id=e.id or str(uuid.uuid4()))
        if self.db.execute("SELECT 1 FROM entries WHERE id=?", (e.id,)).fetchone():
            raise LogbookError(f"entry {e.id} exists")
        return e

    def add(self, entry: Entry, by: str = "operator", reason: str = "created") -> str:
        e = self._prepare_new(entry)
        with self.db:
            self._write(e, by, reason, None)
            if self.cty is not None:
                self._store_hint(e, self.cty)
        return e.id

    def add_many(self, entries, by: str, reason: str) -> list[str]:
        """All or nothing: validate every entry first, then write in one transaction."""
        prepared = [self._prepare_new(e) for e in entries]
        if len({e.id for e in prepared}) != len(prepared):
            raise LogbookError("duplicate ids in batch")
        with self.db:
            for e in prepared:
                self._write(e, by, reason, None)
                if self.cty is not None:
                    self._store_hint(e, self.cty)
        return [e.id for e in prepared]

    def correct(self, entry_id: str, by: str, reason: str, **changes) -> Entry:
        """Manual correction; the previous state is kept in the revision history."""
        if not by or not reason:
            raise LogbookError("a correction needs 'by' and 'reason'")
        old_row = self.db.execute("SELECT data FROM entries WHERE id=?", (entry_id,)).fetchone()
        if not old_row:
            raise LogbookError(f"no entry {entry_id}")
        unknown = set(changes) - set(Entry.__dataclass_fields__)
        if unknown:
            raise LogbookError(f"unknown field(s): {', '.join(sorted(unknown))}")
        for k in ("id", "kind", "operator_confirmed_by", "operator_confirmed_at"):
            if k in changes:
                raise LogbookError(f"{k} cannot be changed by a correction; use confirm_qso()")
        for k in ("call_checked_by", "call_checked_at"):
            if k in changes:
                raise LogbookError(f"{k} cannot be changed by a correction; use confirm_swl()")
        if "owner_id" in changes:
            raise LogbookError("owner_id cannot be changed by a correction")
        if "field_sources" in changes:
            raise LogbookError("field_sources is derived: a corrected field becomes 'manual'")
        old = _load(old_row[0])
        if "source" in changes and changes["source"] != old.source:
            # The origin of an entry is a fact, not a correction; it also decides the
            # export rule for machine-derived entries (review of #113).
            raise LogbookError("source cannot be changed by a correction")
        if old.kind is Kind.QSO:
            core_extra_changed = ("extra" in changes
                                  and _core_part(old.extra) != _core_part(changes["extra"]))
            if CORE_FIELDS & set(changes) or core_extra_changed:
                raise LogbookError("core fields of a confirmed QSO cannot be corrected; "
                                   "retract_qso(), correct, then confirm_qso() again")
        if old.call_checked_by and "call_raw" in changes and changes["call_raw"] != old.call_raw:
            # A changed callsign is no longer the one the operator checked.
            changes = dict(changes, call_checked_by=None, call_checked_at=None)
        # A field the operator corrected is no longer what a machine or a file said (#31).
        changed = {k for k in changes if k in SOURCED_FIELDS and getattr(old, k) != changes[k]}
        if changed:
            fs = dict(old.field_sources or {})
            fs.update({k: {"source": "manual", "confidence": None} for k in changed})
            changes = dict(changes, field_sources=fs)
        return self._apply(entry_id, old_row[0], by, reason, changes)

    def retract_qso(self, entry_id: str, operator: str, reason: str) -> Entry:
        """Operator withdraws a confirmation: the QSO goes back to qso_candidate."""
        if not operator or not reason:
            raise LogbookError("retract_qso needs operator and reason")
        row = self.db.execute("SELECT data FROM entries WHERE id=?", (entry_id,)).fetchone()
        if not row or _load(row[0]).kind is not Kind.QSO:
            raise LogbookError("only a confirmed qso can be retracted")
        return self._apply(entry_id, row[0], operator, f"retracted: {reason}",
                           dict(kind=Kind.QSO_CANDIDATE, operator_confirmed_by=None,
                                operator_confirmed_at=None, qsl_rcvd=False))

    def _apply(self, entry_id, before: str, by: str, reason: str, changes: dict) -> Entry:
        old = _load(before)
        new = replace(old, **changes).validated()
        with self.db:
            self._write(new, by, reason, before)
            if (new.call != old.call
                    or dxcc.adif_values(new.extra) != dxcc.adif_values(old.extra)):
                # The stored hint no longer describes this entry: drop it, and
                # recompute it if a CTY table is set (else backfill does it).
                self.db.execute("DELETE FROM dxcc_hints WHERE entry_id=?", (entry_id,))
                if self.cty is not None:
                    self._store_hint(new, self.cty)
        return new

    def confirm_qso(self, entry_id: str, operator: str, own_call: str, at=None) -> Entry:
        """The only way a candidate becomes a QSO: explicit operator confirmation."""
        if not isinstance(operator, str) or not operator.strip():
            raise LogbookError("confirm_qso needs the confirming operator")
        row = self.db.execute("SELECT data FROM entries WHERE id=?", (entry_id,)).fetchone()
        if not row:
            raise LogbookError(f"no entry {entry_id}")
        if _load(row[0]).kind is not Kind.QSO_CANDIDATE:
            raise LogbookError(f"only a qso_candidate can be confirmed, not {_load(row[0]).kind.value}")
        return self._apply(entry_id, row[0], operator, "operator confirmed QSO",
                           dict(kind=Kind.QSO, own_call=own_call, operator_confirmed_by=operator,
                                operator_confirmed_at=at or datetime.now(timezone.utc)))

    def confirm_swl(self, entry_id: str, operator: str, at=None) -> Entry:
        """The operator confirms having heard the callsign of an SWL entry, e.g. one
        from a transcript (`source: asr`). It stays an SWL entry, never a QSO."""
        if not isinstance(operator, str) or not operator.strip():
            raise LogbookError("confirm_swl needs the confirming operator")
        row = self.db.execute("SELECT data FROM entries WHERE id=?", (entry_id,)).fetchone()
        if not row:
            raise LogbookError(f"no entry {entry_id}")
        old = _load(row[0])
        if old.kind is not Kind.SWL:
            raise LogbookError(f"only an swl entry can be confirmed here, not {old.kind.value}")
        if old.call_checked_by:
            raise LogbookError(f"entry {entry_id} is already confirmed by {old.call_checked_by}")
        return self._apply(entry_id, row[0], operator, "operator confirmed heard callsign",
                           dict(call_checked_by=operator,
                                call_checked_at=at or datetime.now(timezone.utc)))

    def backfill_dxcc_hints(self, table, refresh: bool = False) -> dict:
        """Store a DXCC hint for every entry with a callsign that has none yet.
        With `refresh`, also recompute the rows whose `cty_sha256` differs from
        the table's (another CTY file or version). Idempotent: a second run with
        the same table changes nothing. Only `dxcc_hints` rows are written, never
        an entry or its history. One transaction."""
        added = refreshed = no_match = 0
        cond = "h.entry_id IS NULL"
        if refresh:
            cond = "(h.entry_id IS NULL OR h.cty_sha256 IS NOT ?)"
        with self.db:
            rows = self.db.execute(
                "SELECT e.data, h.entry_id IS NOT NULL FROM entries e"
                " LEFT JOIN dxcc_hints h ON h.entry_id = e.id"
                f" WHERE {cond} AND e.call IS NOT NULL ORDER BY e.start_utc, e.id",
                (table.sha256,) if refresh else ()).fetchall()
            for data, had_row in rows:
                e = _load(data)
                if self._store_hint(e, table):
                    if had_row:
                        refreshed += 1
                    else:
                        added += 1
                    no_match += self.dxcc_hint(e.id).entity is None
        return {"added": added, "refreshed": refreshed, "no_match": no_match}

    def dxcc_hint(self, entry_id: str) -> dxcc.StoredHint | None:
        """Stored hint of an entry; None if none was stored (no lookup made yet,
        or no callsign). A row with `entity` None: looked up, nothing matched."""
        row = self.db.execute(f"SELECT {', '.join(_HINT_COLUMNS)} FROM dxcc_hints"
                              " WHERE entry_id=?", (entry_id,)).fetchone()
        return _hint_from_row(row) if row else None

    def dxcc_hints(self, check: str | None = None) -> dict:
        """All stored hints by entry id; `check` filters by ADIF comparison result."""
        q, args = f"SELECT {', '.join(_HINT_COLUMNS)} FROM dxcc_hints", ()
        if check is not None:
            if check not in dxcc.CHECKS:
                raise LogbookError(f"unknown check {check!r}")
            q, args = q + " WHERE adif_check=?", (check,)
        return {h.entry_id: h for h in map(_hint_from_row, self.db.execute(q, args))}

    # -- read -----------------------------------------------------------------
    def get(self, entry_id: str) -> Entry:
        row = self.db.execute("SELECT data FROM entries WHERE id=?", (entry_id,)).fetchone()
        if not row:
            raise LogbookError(f"no entry {entry_id}")
        return _load(row[0])

    def entries(self, kind: Kind | None = None) -> list[Entry]:
        q, args = "SELECT data FROM entries", ()
        if kind is not None:
            q, args = q + " WHERE kind=?", (Kind(kind).value,)
        return [_load(r[0]) for r in self.db.execute(q + " ORDER BY start_utc, id", args)]

    def history(self, entry_id: str) -> list[dict]:
        rows = self.db.execute("SELECT rev, at_utc, by, reason, before, after FROM revisions"
                               " WHERE entry_id=? ORDER BY rev", (entry_id,))
        return [dict(zip(("rev", "at_utc", "by", "reason", "before", "after"), r)) for r in rows]

    def find_duplicate(self, e: Entry) -> str | None:
        """Same normalized call, band, mode and start minute (`dedup_key`), of any kind."""
        e = e.validated()
        key = dedup_key(e)
        for (eid, data) in self.db.execute(
                "SELECT id, data FROM entries WHERE call IS ? AND substr(start_utc,1,16)=?",
                (e.call, key[3])):
            if dedup_key(_load(data)) == key:
                return eid
        return None

    # -- backup ---------------------------------------------------------------
    def backup(self, path: str) -> int:
        """Copy the logbook to a new file at `path` and verify the copy (`verify`);
        returns its entry count. An existing file is never overwritten."""
        if os.path.lexists(path):
            raise LogbookError(f"{path} exists; a backup never overwrites a file")
        # Mode x: fails if the file appeared in the meantime, and makes it ours.
        with open(path, "xb"):
            pass
        try:
            dst = sqlite3.connect(path)
            try:
                self.db.backup(dst)
            finally:
                dst.close()
            return verify(path)
        except BaseException:
            try:
                os.unlink(path)
            except OSError:
                pass                     # keep the original error
            raise

    @classmethod
    def restore(cls, source: str, path: str) -> int:
        """Restore the backup `source` into a new logbook file at `path`; `source`
        is verified first and only read. A backup with an older schema (from
        MIN_VERIFY_VERSION on) is migrated in memory, so the restored file has the
        current schema right after restore; `source` keeps its schema. Returns the entry count. An existing
        logbook is never overwritten."""
        if os.path.lexists(path):
            raise LogbookError(f"{path} exists; restore only into a new file")
        verify(source)
        lb = cls.snapshot(source)
        try:
            return lb.backup(path)
        finally:
            lb.close()
