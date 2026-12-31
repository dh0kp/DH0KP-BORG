# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Stored DXCC hint and the ADIF DXCC/COUNTRY comparison (#31).
Synthetic CTY table and invented callsigns only, not a copy of the AD1C file."""
import contextlib
import io
import os
import pathlib
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timezone

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
from borg.logbook import Entry, Kind, Logbook, LogbookError, Path, adif, dxcc, store, verify  # noqa: E402
from borg.logbook.__main__ import main  # noqa: E402
from borg.logbook.cty import CtyTable  # noqa: E402

T0 = datetime(2026, 12, 27, 18, 30, 0, tzinfo=timezone.utc)
SAMPLE = """\
Testland:                 14:  28:  EU:   50.00:    -8.00:    -1.0:  QA:
    QA,QB,=VER20261224;
Not An Entity:            15:  28:  EU:   45.00:    -7.00:    -1.0:  *QX:
    QX;
"""
TABLE = CtyTable.parse(SAMPLE, sha256="ab" * 32)


def swl(call, **kw):
    base = dict(kind=Kind.SWL, call_raw=call, start_utc=T0, rx_mhz=145.5, mode="FM",
                path=Path.DIRECT)
    base.update(kw)
    return Entry(**base)


def adi(*records):
    out = ["synthetic\n<ADIF_VER:5>3.1.4 <EOH>\n"]
    for i, (call, extra) in enumerate(records):
        f = {"CALL": call, "QSO_DATE": "20261227", "TIME_ON": f"18{i:02d}00",
             "FREQ": "14.074", "MODE": "FT8", **extra}
        out.append(" ".join(f"<{k}:{len(v)}>{v}" for k, v in f.items()) + " <EOR>\n")
    return "".join(out)


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.lb = Logbook(cty=TABLE)
        self.addCleanup(self.lb.close)

    def test_hint_stored_on_add(self):
        a = self.lb.add(swl("qa1ab"))
        h = self.lb.dxcc_hint(a)
        self.assertEqual((h.call, h.entity, h.prefix, h.exact, h.is_dxcc, h.continent),
                         ("QA1AB", "Testland", "QA", False, True, "EU"))
        self.assertEqual((h.cty_version, h.cty_sha256), ("20261224", "ab" * 32))
        self.assertIsNone(h.dxcc_number)          # CTY.DAT has no entity numbers
        self.assertIsNone(h.adif_check)           # no DXCC/COUNTRY to compare
        self.assertIn("not a verified country", h.basis)
        self.assertNotIn("dxcc", repr(self.lb.get(a)).lower())  # the entry itself is unchanged
        self.assertFalse(self.lb.dxcc_hint(self.lb.add(swl("QX1AB", mode="SSB"))).is_dxcc)

    def test_no_match_gives_no_hint_and_no_error(self):
        a = self.lb.add(swl("ZZ1ZZ"))
        h = self.lb.dxcc_hint(a)
        self.assertIsNone(h.entity)
        self.assertIsNone(h.prefix)
        self.assertEqual(h.cty_version, "20261224")   # the lookup was made against this file
        b = self.lb.add(swl("QA1AB/MM", mode="SSB"))
        self.assertIsNone(self.lb.dxcc_hint(b).entity)
        r = self.lb.add(Entry(kind=Kind.RX_EVENT, start_utc=T0, rx_mhz=145.5, mode="FM"))
        self.assertIsNone(self.lb.dxcc_hint(r))       # no callsign, no row

    def test_without_table_nothing_is_stored(self):
        lb = Logbook()
        self.addCleanup(lb.close)
        a = lb.add(swl("QA1AB"))
        self.assertIsNone(lb.dxcc_hint(a))
        self.assertEqual(lb.dxcc_hints(), {})

    def test_backfill_is_idempotent(self):
        lb = Logbook()
        self.addCleanup(lb.close)
        a = lb.add(swl("QA1AB"))
        b = lb.add(swl("ZZ1ZZ", mode="SSB"))
        lb.add(Entry(kind=Kind.RX_EVENT, start_utc=T0, rx_mhz=145.5, mode="FM"))
        self.assertEqual(lb.backfill_dxcc_hints(TABLE),
                         {"added": 2, "refreshed": 0, "no_match": 1})
        first = lb.dxcc_hints()
        self.assertEqual(set(first), {a, b})
        none = {"added": 0, "refreshed": 0, "no_match": 0}
        self.assertEqual(lb.backfill_dxcc_hints(TABLE), none)
        self.assertEqual(lb.backfill_dxcc_hints(TABLE, refresh=True), none)  # same sha256
        self.assertEqual(lb.dxcc_hints(), first)       # unchanged, also computed_utc

    def test_refresh_recomputes_other_cty_only(self):
        lb = Logbook()
        self.addCleanup(lb.close)
        a = lb.add(swl("QA1AB"))
        lb.add(swl("ZZ1ZZ", mode="SSB"))
        lb.backfill_dxcc_hints(TABLE)
        entry, history = lb.get(a), lb.history(a)
        newer = CtyTable.parse(SAMPLE.replace("=VER20261224", "=VER20270101")
                               .replace("Testland:", "Testland Renamed:"), sha256="cd" * 32)
        self.assertEqual(lb.backfill_dxcc_hints(newer),
                         {"added": 0, "refreshed": 0, "no_match": 0})   # without --refresh
        self.assertEqual(lb.dxcc_hint(a).entity, "Testland")
        self.assertEqual(lb.backfill_dxcc_hints(newer, refresh=True),
                         {"added": 0, "refreshed": 2, "no_match": 1})
        h = lb.dxcc_hint(a)
        self.assertEqual((h.entity, h.cty_version, h.cty_sha256),
                         ("Testland Renamed", "20270101", "cd" * 32))
        self.assertEqual(lb.backfill_dxcc_hints(newer, refresh=True),
                         {"added": 0, "refreshed": 0, "no_match": 0})   # idempotent
        self.assertEqual((lb.get(a), lb.history(a)), (entry, history))  # entry untouched

    def test_corrected_call_replaces_the_hint(self):
        a = self.lb.add(swl("QA1AB"))
        self.lb.correct(a, by="op", reason="misheard", call_raw="QX1AB")
        self.assertEqual(self.lb.dxcc_hint(a).entity, "Not An Entity")
        self.lb.cty = None
        self.lb.correct(a, by="op", reason="misheard", call_raw="QA2AB")
        self.assertIsNone(self.lb.dxcc_hint(a))        # stale hint dropped; backfill refills
        self.lb.correct(a, by="op", reason="note", notes="x")
        self.assertIsNone(self.lb.dxcc_hint(a))
        self.lb.backfill_dxcc_hints(TABLE)
        self.assertEqual(self.lb.dxcc_hint(a).call, "QA2AB")

    def test_unknown_check_filter(self):
        with self.assertRaises(LogbookError):
            self.lb.dxcc_hints("maybe")


class MigrationTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.db = os.path.join(d.name, "log.sqlite")

    def _v1_file(self):
        """A logbook as schema 1 wrote it: migration 1 only, one entry with history."""
        con = sqlite3.connect(self.db)
        for stmt in filter(str.strip, store._MIGRATIONS[1].split(";")):
            con.execute(stmt)
        e = swl("QA1AB", id="e1").validated()
        data = store._dump(e)
        con.execute("INSERT INTO entries VALUES (?,?,?,?,?,?,?,?,?)",
                    ("e1", "swl", "QA1AB", e.start_utc.isoformat(), e.band, e.mode, data,
                     "2026-12-27T19:00:00+00:00", "2026-12-27T19:00:00+00:00"))
        con.execute("INSERT INTO revisions (entry_id, at_utc, by, reason, before, after)"
                    " VALUES ('e1', '2026-12-27T19:00:00+00:00', 'op', 'created', NULL, ?)",
                    (data,))
        con.execute("PRAGMA user_version = 1")
        con.commit()
        con.close()

    def test_migration_from_schema_1(self):
        self._v1_file()
        lb = Logbook(self.db, cty=TABLE)
        try:
            self.assertEqual(lb.db.execute("PRAGMA user_version").fetchone()[0], 2)
            self.assertEqual(lb.get("e1").call, "QA1AB")
            self.assertIsNone(lb.dxcc_hint("e1"))       # old records: no hint until backfill
            self.assertEqual(lb.backfill_dxcc_hints(TABLE)["added"], 1)
            self.assertEqual(lb.dxcc_hint("e1").entity, "Testland")
        finally:
            lb.close()
        self.assertEqual(verify(self.db), 1)

    def test_schema_1_backup_verifies_and_restores(self):
        self._v1_file()
        bak = self.db + ".bak"          # a backup written by the schema-1 code: a plain copy
        pathlib.Path(bak).write_bytes(pathlib.Path(self.db).read_bytes())
        self.assertEqual(verify(bak), 1)
        new = self.db + ".restored"
        self.assertEqual(Logbook.restore(bak, new), 1)
        self.assertEqual(verify(new), 1)
        con = sqlite3.connect(bak)
        self.assertEqual(con.execute("PRAGMA user_version").fetchone()[0], 1)  # source kept
        con.close()
        con = sqlite3.connect(new)
        self.assertEqual(con.execute("PRAGMA user_version").fetchone()[0], 2)  # migrated
        self.assertEqual(con.execute("SELECT count(*) FROM dxcc_hints").fetchone()[0], 0)
        con.close()
        lb = Logbook(new)
        try:
            self.assertEqual(lb.get("e1").call, "QA1AB")
            self.assertEqual(lb.backfill_dxcc_hints(TABLE)["added"], 1)
        finally:
            lb.close()
        with contextlib.redirect_stdout(io.StringIO()):
            rc = main(["--db", self.db + ".cli", "restore", "--from", bak])
        self.assertEqual(rc, 0)
        self.assertEqual(verify(self.db + ".cli"), 1)

    def test_newer_schema_refused(self):
        Logbook(self.db).close()
        con = sqlite3.connect(self.db)
        con.execute(f"PRAGMA user_version = {store.SCHEMA_VERSION + 1}")
        con.commit()
        con.close()
        with self.assertRaises(LogbookError):
            Logbook(self.db)
        with self.assertRaises(LogbookError):
            verify(self.db)

    def test_verify_checks_hint_rows(self):
        lb = Logbook(self.db, cty=TABLE)
        lb.add(swl("QA1AB", id="e1"))
        lb.close()
        con = sqlite3.connect(self.db)
        con.execute("UPDATE dxcc_hints SET call='QB9ZZ'")
        con.commit()
        con.close()
        with self.assertRaisesRegex(LogbookError, "is for QB9ZZ"):
            verify(self.db)


class AdifCompareTests(unittest.TestCase):
    def setUp(self):
        self.lb = Logbook(cty=TABLE)
        self.addCleanup(self.lb.close)

    def test_compare_rules(self):
        c = dxcc.compare
        self.assertIsNone(c("Testland", None, None, None))
        self.assertEqual(c("Testland", None, None, " testLAND "), "match")
        self.assertEqual(c("Testland", None, None, "Otherland"), "mismatch")
        self.assertEqual(c("Testland", None, "230", None), "unchecked")   # no number in CTY.DAT
        self.assertEqual(c("Testland", 230, "230", None), "match")
        self.assertEqual(c("Testland", 230, "231", "Testland"), "mismatch")
        self.assertEqual(c("Testland", 230, "x", None), "unchecked")
        self.assertEqual(c(None, None, "230", "Testland"), "unchecked")    # no hint

    def test_import_matching_mismatching_missing(self):
        text = adi(("QA1AB", {"COUNTRY": "TESTLAND"}),
                   ("QA2CD", {"COUNTRY": "Otherland", "DXCC": "999"}),
                   ("QB3EF", {}),
                   ("QA4GH", {"DXCC": "230"}),
                   ("ZZ1ZZ", {"COUNTRY": "Otherland"}))
        self.assertEqual(adif.import_into(self.lb, text)["added"], 5)
        by_call = {e.call: e for e in self.lb.entries()}
        hint = lambda call: self.lb.dxcc_hint(by_call[call].id)
        self.assertEqual(hint("QA1AB").adif_check, "match")
        m = hint("QA2CD")
        self.assertEqual((m.adif_check, m.entity, m.adif_country, m.adif_dxcc),
                         ("mismatch", "Testland", "Otherland", "999"))
        self.assertTrue(m.mismatch)
        # The file's values stay as given in the entry; the hint is kept beside them.
        self.assertEqual(by_call["QA2CD"].extra["COUNTRY"], "Otherland")
        self.assertEqual(by_call["QA2CD"].extra["DXCC"], "999")
        self.assertIsNone(hint("QB3EF").adif_check)            # file has neither
        self.assertEqual(hint("QB3EF").entity, "Testland")     # hint stored on import
        self.assertEqual(hint("QA4GH").adif_check, "unchecked")
        self.assertEqual((hint("ZZ1ZZ").entity, hint("ZZ1ZZ").adif_check), (None, "unchecked"))
        self.assertEqual(set(self.lb.dxcc_hints("mismatch")), {by_call["QA2CD"].id})

    def test_export_keeps_file_values_and_adds_flag(self):
        adif.import_into(self.lb, adi(("QA2CD", {"COUNTRY": "Otherland", "DXCC": "999"})))
        cid = self.lb.entries()[0].id
        self.lb.confirm_qso(cid, operator="op", own_call="Q0TEST", at=T0.replace(hour=19))
        plain = adif.export(self.lb.entries())
        self.assertNotIn("APP_BORG_DXCC", plain)               # without hints: as before
        out = adif.export(self.lb.entries(), hints=self.lb.dxcc_hints())
        for f in ("<COUNTRY:9>Otherland", "<DXCC:3>999", "<APP_BORG_DXCC_HINT:8>Testland",
                  "<APP_BORG_DXCC_HINT_PREFIX:2>QA", "<APP_BORG_DXCC_HINT_SOURCE:16>CTY.DAT 20261224",
                  "<APP_BORG_DXCC_CHECK:8>mismatch"):
            self.assertIn(f, out)
        # Re-import: the APP_BORG_DXCC_* copies stay in extra but are never re-exported.
        lb2 = Logbook()
        self.addCleanup(lb2.close)
        adif.import_into(lb2, out)
        e2 = lb2.entries()[0]
        self.assertEqual(e2.extra["APP_BORG_DXCC_CHECK"], "mismatch")
        lb2.confirm_qso(e2.id, operator="op", own_call="Q0TEST", at=T0.replace(hour=19))
        again = adif.export(lb2.entries())
        self.assertIn("<COUNTRY:9>Otherland", again)
        self.assertNotIn("APP_BORG_DXCC", again)


class CliTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir = pathlib.Path(d.name)
        self.db = str(self.dir / "log.sqlite")
        self.cty = self.dir / "cty.dat"
        self.cty.write_text(SAMPLE)

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = main(["--db", self.db, *args])
        return rc, out.getvalue(), err.getvalue()

    def test_add_backfill_list_stats_export(self):
        swl_args = ("add-swl", "--utc", "2026-12-27T18:30:00Z", "--freq-mhz", "145.5",
                    "--mode", "FM")
        rc, out, err = self.run_cli(*swl_args, "--call", "QA1AB", "--cty", str(self.cty))
        self.assertEqual(rc, 0, err)
        a = out.strip()
        rc, _, err = self.run_cli(*swl_args[:2], "2026-12-27T18:40:00Z", *swl_args[3:],
                                  "--call", "QX1AB")
        self.assertEqual(rc, 0, err)
        lb = Logbook(self.db)
        b = [e.id for e in lb.entries() if e.call == "QX1AB"][0]
        adif.import_into(lb, adi(("QA2CD", {"COUNTRY": "Otherland"})))
        lb.close()
        rc, out, _ = self.run_cli("list-dxcc")
        rows = [x.split("\t") for x in out.splitlines()[1:-1]]
        self.assertEqual([(r[0], r[3]) for r in rows], [(a, "Testland")])  # b: not yet
        rc, out, err = self.run_cli("backfill-dxcc", "--cty", str(self.cty))
        self.assertEqual(rc, 0, err)
        self.assertIn("stored DXCC hints: 2", out)
        rc, out, _ = self.run_cli("backfill-dxcc", "--cty", str(self.cty))
        self.assertIn("stored DXCC hints: 0, refreshed: 0", out)
        rc, out, _ = self.run_cli("backfill-dxcc", "--cty", str(self.cty), "--refresh")
        self.assertIn("stored DXCC hints: 0, refreshed: 0", out)     # same file: no change
        rc, out, _ = self.run_cli("list-dxcc", "--check", "mismatch")
        lines = out.splitlines()
        self.assertEqual(lines[0].split("\t")[8], "check")
        self.assertEqual(len(lines), 3)
        self.assertEqual(lines[1].split("\t")[2:], ["QA2CD", "Testland", "QA", "", "",
                                                    "Otherland", "mismatch", "20261224"])
        self.assertIn("not a verified country", lines[-1])
        rc, out, _ = self.run_cli("list-dxcc")
        self.assertIn(b, out)
        rc, out, _ = self.run_cli("stats")
        self.assertIn("# stored DXCC hints: 3 of 3 entries with a callsign (no match: 0); "
                      "ADIF DXCC/COUNTRY vs hint: 1 mismatch, 0 match, 0 unchecked",
                      out.splitlines()[-1])
        rc, out, _ = self.run_cli("export-adif")
        self.assertIn("<APP_BORG_DXCC_HINT:8>Testland", out)

    def test_bad_cty_changes_nothing(self):
        rc, _, err = self.run_cli("add-swl", "--utc", "2026-12-27T18:30:00Z", "--freq-mhz",
                                  "145.5", "--mode", "FM", "--call", "QA1AB",
                                  "--cty", str(self.dir / "missing.dat"))
        self.assertEqual(rc, 2)
        self.assertFalse(os.path.exists(self.db))


if __name__ == "__main__":
    unittest.main()
