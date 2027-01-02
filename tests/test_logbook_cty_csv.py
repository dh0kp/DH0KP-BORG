# SPDX-FileCopyrightText: 2027 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""CTY.CSV with DXCC numbers (#31). Synthetic table only: invented entities, calls and
numbers, not a copy of the AD1C file (whose format page could not be read from here)."""
import contextlib
import io
import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
from borg.logbook import Entry, Kind, Logbook  # noqa: E402
from borg.logbook.__main__ import main  # noqa: E402
from borg.logbook.cty import CtyError, CtyTable  # noqa: E402

CSV = """\
QA,Testland,901,EU,14,28,50.00,-8.00,-1.0,QA QB QC(15)[29] =QZ9SPECIAL =VER20270102;
QA0I,Testland Island,902,EU,14,27,51.00,-9.00,-1.0,QA0I =QA0XYZ;
*QX,Not An Entity,901,EU,15,28,45.00,-7.00,-1.0,QX;
"""


class ParseCsv(unittest.TestCase):
    def setUp(self):
        self.t = CtyTable.parse_csv(CSV, sha256="cd" * 32)

    def test_numbers_zones_and_exact(self):
        h = self.t.lookup("QA1ABC")
        self.assertEqual((h.entity.name, h.dxcc_number, h.cq_zone, h.itu_zone), ("Testland", 901, 14, 28))
        self.assertEqual(self.t.lookup("QA0IBC").dxcc_number, 902)               # longer prefix wins
        self.assertTrue(self.t.lookup("QA0XYZ").exact)
        self.assertEqual((self.t.lookup("QC1A").cq_zone, self.t.lookup("QC1A").itu_zone), (15, 29))
        self.assertEqual(self.t.lookup("QZ9SPECIAL").dxcc_number, 901)

    def test_star_record_has_no_number(self):
        h = self.t.lookup("QX1A")
        self.assertFalse(h.entity.dxcc)
        self.assertIsNone(h.dxcc_number)

    def test_source_names_format_and_version(self):
        self.assertEqual(self.t.format, "CTY.CSV")
        self.assertIn("CTY.CSV version 20270102", self.t.source)
        self.assertIn("cd" * 32, self.t.source)

    def test_sub_entity_primary_with_lower_case(self):     # as 3D2/c or FO/m in the AD1C file
        t = CtyTable.parse_csv(CSV + "QA/c,Testland Reef,903,OC,32,56,-22.00,-175.00,-12.0,=QA0REEF;\n")
        h = t.lookup("QA0REEF")
        self.assertEqual((h.entity.name, h.dxcc_number, h.exact), ("Testland Reef", 903, True))

    def test_strict_refusals(self):
        good = CSV.splitlines()[0]
        bad = {
            "nine fields": good.rsplit(",", 1)[0] + ";",
            "no semicolon": good[:-1],
            "number text": good.replace(",901,", ",nine,"),
            "number zero": good.replace(",901,", ",0,"),
            "number 1000": good.replace(",901,", ",1000,"),
            "number negative": good.replace(",901,", ",-5,"),
            "continent": good.replace(",EU,", ",XX,"),
            "cq zone 41": good.replace(",14,28,", ",41,28,"),
            "itu zone 0": good.replace(",14,28,", ",14,0,"),
            "latitude": good.replace("50.00", "north"),
            "empty name": good.replace("Testland", ""),
            "lower primary": good.replace("QA,Testland", "qa,Testland"),
            "lower before slash": good.replace("QA,Testland", "qA/c,Testland"),
            "long sub part": good.replace("QA,Testland", "QA/abcde,Testland"),
            "control char": good.replace("Testland", "Test\x07land"),
            "extra comma": good.replace("Testland", "Test,land"),
        }
        for why, line in bad.items():
            with self.subTest(why), self.assertRaises(CtyError):
                CtyTable.parse_csv(CSV + line + "\n")
        with self.assertRaises(CtyError):
            CtyTable.parse_csv("\n\n")


class LoadDetects(unittest.TestCase):
    def test_csv_and_dat_by_content(self):
        with tempfile.TemporaryDirectory() as d:
            c = pathlib.Path(d, "anyname.txt")
            c.write_text(CSV)
            self.assertEqual(CtyTable.load(c).format, "CTY.CSV")
            dat = pathlib.Path(d, "cty.dat")
            dat.write_text("Testland: 14: 28: EU: 50.00: -8.00: -1.0: QA:\n    QA;\n")
            t = CtyTable.load(dat)
            self.assertEqual(t.format, "CTY.DAT")
            self.assertIsNone(t.lookup("QA1A").dxcc_number)

    def test_a_broken_csv_is_refused_not_read_as_dat(self):
        with tempfile.TemporaryDirectory() as d:
            c = pathlib.Path(d, "cty.csv")
            c.write_text(CSV + "QB,Broken,77,EU,14,28,50,-8,-1.0,QB\n")        # no ';'
            with self.assertRaises(CtyError):
                CtyTable.load(c)


class LogbookUsesTheNumber(unittest.TestCase):
    def test_hint_number_stored_and_adif_dxcc_checked(self):
        lb = Logbook(":memory:", cty=CtyTable.parse_csv(CSV))
        from datetime import datetime, timezone
        t0 = datetime(2027, 1, 2, 10, 0, tzinfo=timezone.utc)
        ok = lb.add(Entry(kind=Kind.SWL, start_utc=t0, call_raw="QA1AB", rx_mhz=14.2, mode="SSB",
                          extra={"DXCC": "901"}))
        bad = lb.add(Entry(kind=Kind.SWL, start_utc=t0, call_raw="QA1CD", rx_mhz=14.2, mode="SSB",
                           extra={"DXCC": "902"}))
        h_ok, h_bad = lb.dxcc_hint(ok), lb.dxcc_hint(bad)
        self.assertEqual(h_ok.dxcc_number, 901)
        self.assertEqual(h_ok.adif_check, "match")
        self.assertEqual(h_bad.adif_check, "mismatch")


class Cli(unittest.TestCase):
    def test_add_and_list_dxcc_shows_the_number(self):
        with tempfile.TemporaryDirectory() as d:
            db, cty = str(pathlib.Path(d, "log.sqlite")), pathlib.Path(d, "cty.csv")
            cty.write_text(CSV)
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                rc = main(["--db", db, "add-swl", "--utc", "2027-01-02T10:00:00Z", "--freq-mhz", "14.2",
                           "--mode", "SSB", "--call", "QA1AB", "--cty", str(cty)])
                self.assertEqual(rc, 0, err.getvalue())
                rc = main(["--db", db, "list-dxcc"])
            self.assertEqual(rc, 0, err.getvalue())
            rows = [r.split("\t") for r in out.getvalue().splitlines() if "QA1AB" in r]
            self.assertEqual(len(rows), 1, out.getvalue())
            row = rows[0]
            self.assertIn("901", row)
            self.assertIn("Testland", row)


if __name__ == "__main__":
    unittest.main()
