# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Persistent entry owner in the logbook (#31, #51, #56). Synthetic data only."""
import json
import pathlib
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timezone

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg.identity import (STATION, IdentityStore, Role, User, entry_owner,  # noqa: E402
                           export_log, readable_entries)
from borg.logbook import Entry, Kind, Logbook  # noqa: E402
from borg.logbook.store import LogbookError  # noqa: E402

T0 = datetime(2027, 3, 1, 12, 0, tzinfo=timezone.utc)
OP, T1, T2 = "u-station-op", "u-trainee-1", "u-trainee-2"


def users():
    return {OP: User(OP, {Role.LICENSED_OPERATOR}), T1: User(T1, {Role.TRAINEE}),
            T2: User(T2, {Role.TRAINEE}), "u-adm": User("u-adm", {Role.ADMIN})}


class OwnerTests(unittest.TestCase):
    def setUp(self):
        self.lb = Logbook()
        self.addCleanup(self.lb.close)
        self.u = users()
        self.e_t1 = self.lb.add(Entry(kind=Kind.SWL, call_raw="Q1TEST", start_utc=T0,
                                      rx_mhz=145.5, owner_id=T1))
        self.e_t2 = self.lb.add(Entry(kind=Kind.SWL, call_raw="Q2TEST", start_utc=T0,
                                      rx_mhz=145.5, owner_id=T2))
        self.e_st = self.lb.add(Entry(kind=Kind.SWL, call_raw="Q3TEST", start_utc=T0,
                                      rx_mhz=438.95))

    def test_owner_validated(self):
        for bad in ("alice", "u-", "U-X", "station\n", "u-x\n", 7, ""):
            with self.subTest(owner=bad):
                with self.assertRaises(ValueError):
                    self.lb.add(Entry(kind=Kind.RX_EVENT, start_utc=T0, owner_id=bad))
        self.lb.add(Entry(kind=Kind.RX_EVENT, start_utc=T0, owner_id="station"))

    def test_owner_persisted_and_default_station(self):
        self.assertEqual(self.lb.get(self.e_t1).owner_id, T1)
        self.assertIsNone(self.lb.get(self.e_st).owner_id)
        self.assertEqual(entry_owner(self.lb.get(self.e_st)), STATION)

    def test_owner_survives_reopen_and_old_rows_load(self):
        with tempfile.TemporaryDirectory() as d:
            p = str(pathlib.Path(d) / "log.db")
            lb = Logbook(p)
            eid = lb.add(Entry(kind=Kind.SWL, call_raw="Q1TEST", start_utc=T0, owner_id=T1))
            # simulate a row written before owner_id existed
            data = json.loads(lb.db.execute("SELECT data FROM entries WHERE id=?",
                                            (eid,)).fetchone()[0])
            lb.close()
            lb = Logbook(p)
            self.assertEqual(lb.get(eid).owner_id, T1)
            data.pop("owner_id")
            lb.db.execute("UPDATE entries SET data=? WHERE id=?", (json.dumps(data), eid))
            lb.db.commit()
            self.assertIsNone(lb.get(eid).owner_id)
            lb.close()

    def test_correct_cannot_change_owner(self):
        with self.assertRaises(LogbookError):
            self.lb.correct(self.e_t1, by=OP, reason="steal", owner_id=T2)
        self.assertEqual(self.lb.get(self.e_t1).owner_id, T1)

    def test_readable_entries_per_user(self):
        ids = lambda u: {e.id for e in readable_entries(self.u[u], self.lb)}  # noqa: E731
        self.assertEqual(ids(T1), {self.e_t1, self.e_st})
        self.assertEqual(ids(T2), {self.e_t2, self.e_st})
        self.assertEqual(ids(OP), {self.e_st})
        self.assertEqual(ids("u-adm"), {self.e_st})  # admin gets no private logs
        self.assertEqual(readable_entries(None, self.lb), [])

    def test_export_uses_stored_owner(self):
        out = export_log(self.u[T1], self.lb, [self.e_t1])
        self.assertIn("Q1TEST", out)
        for ids in ([self.e_t2], [self.e_t1, self.e_t2], ["no-such-id"]):
            with self.subTest(ids=ids):
                with self.assertRaises(PermissionError):
                    export_log(self.u[T1], self.lb, ids)
        # a caller-supplied owner map cannot override the stored owner
        with self.assertRaises(PermissionError):
            export_log(self.u[T1], self.lb, [self.e_t2], {self.e_t2: T1}.get)

    def test_station_export_only_by_operator(self):
        self.assertIn("Q3TEST", export_log(self.u[OP], self.lb, [self.e_st]))
        with self.assertRaises(PermissionError):
            export_log(self.u[T1], self.lb, [self.e_st])

    def test_owner_never_in_adif(self):
        out = export_log(self.u[T1], self.lb, [self.e_t1])
        self.assertNotIn(T1, out)
        self.assertNotIn("owner", out.lower())


if __name__ == "__main__":
    unittest.main()
