# SPDX-FileCopyrightText: 2027 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Country of the other station and statistics by country (#31). Synthetic data only."""
import contextlib
import io
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from borg.logbook import Entry, Kind, Logbook, adif, countries, stats  # noqa: E402
from borg.logbook.__main__ import main  # noqa: E402
from borg.logbook.model import field_source  # noqa: E402

AT = "2027-01-02T10:00:00Z"


def entry(kind=Kind.SWL, call="Q3TEST", **kw):
    return Entry(kind=kind, start_utc=AT, call_raw=call, rx_mhz=438.95, mode="FM", **kw)


class Field(unittest.TestCase):
    def test_catalog_code_normalised(self):
        self.assertEqual(entry(country=" de ").validated().country, "DE")

    def test_edge_case_code_allowed(self):
        self.assertEqual(entry(country="XK").validated().country, "XK")

    def test_unknown_code_refused(self):
        for bad in ("ZZ", "DEU", "", 5):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                entry(country=bad).validated()

    def test_rx_event_has_no_country(self):
        with self.assertRaises(ValueError):
            Entry(kind=Kind.RX_EVENT, start_utc=AT, rx_mhz=438.95, mode="FM",
                  country="DE").validated()

    def test_correction_sets_manual(self):
        lb = Logbook()
        self.addCleanup(lb.close)
        eid = lb.add(entry(source="asr", confidence=0.9))
        e = lb.correct(eid, by="op", reason="country known", country="FR")
        self.assertEqual((e.country, field_source(e, "country")["source"]), ("FR", "manual"))

    def test_not_exported_to_adif(self):
        text = adif.export([entry(country="DE").validated()]).upper()
        self.assertNotIn("COUNTRY", text)
        self.assertNotIn("<DXCC", text)


class Stats(unittest.TestCase):
    def setUp(self):
        self.cat = countries.load()

    def es(self):
        return [entry(country="DE"), entry(call="Q3TEST/P", country="DE"),
                entry(call="Q4TEST", country="FR"), entry(call="Q5TEST", country="XK"),
                entry(call="Q6TEST"),
                entry(kind=Kind.QSO_CANDIDATE, call="Q7TEST", country="IT")]

    def test_rows(self):
        rows = stats.country_rows(self.es())
        self.assertIn(("swl", "DE", 2, 0), rows)
        self.assertIn(("swl", "none", 1, 0), rows)
        self.assertIn(("qso_candidate", "IT", 1, 0), rows)

    def test_coverage_keeps_kinds_apart(self):
        c = stats.country_coverage(self.es(), self.cat)
        self.assertEqual((c["swl"]["counted"], c["swl"]["not_counted_seen"]), (2, ["XK"]))
        self.assertEqual(c["qso_operator_confirmed"]["counted"], 0)   # a candidate is no QSO
        self.assertEqual(c["swl"]["denominator"], 195)


class Cli(unittest.TestCase):
    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_add_swl_and_stats_by_country(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = str(pathlib.Path(tmp) / "log.sqlite")
            code, _, err = self.run_cli("--db", db, "add-swl", "--utc", AT, "--freq-mhz", "438.95",
                                        "--mode", "FM", "--call", "Q3TEST", "--country", "at")
            self.assertEqual(code, 0, err)
            code, out, _ = self.run_cli("--db", db, "stats", "--by-country")
            self.assertEqual(code, 0)
            self.assertIn("swl\tAT\t1\t0", out)
            self.assertIn("# countries swl: 1 of 195", out)

    def test_bad_country_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = str(pathlib.Path(tmp) / "log.sqlite")
            code, _, err = self.run_cli("--db", db, "add-swl", "--utc", AT, "--freq-mhz", "438.95",
                                        "--mode", "FM", "--call", "Q3TEST", "--country", "ZZ")
            self.assertEqual(code, 1)
            self.assertIn("country catalog", err)



class Search(unittest.TestCase):
    def test_filter_by_country(self):
        from borg.logbook import search
        es = [entry(country="DE").validated(), entry(call="Q4TEST", country="FR").validated(),
              entry(call="Q5TEST").validated()]
        pick = lambda c: [e.call for e in search.select(es, search.Filter(country=c))]  # noqa: E731
        self.assertEqual(pick("de"), ["Q3TEST"])
        self.assertEqual(pick("NONE"), ["Q5TEST"])
        self.assertEqual(search.Filter(country="xk").checked().country, "XK")
        for bad in ("ZZ", "", "DEU"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                search.Filter(country=bad).checked()

    def test_cli_list_and_stats_by_country(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = str(pathlib.Path(tmp) / "log.sqlite")
            for call, c in (("Q3TEST", "DE"), ("Q4TEST", "FR")):
                code, _, err = Cli.run_cli(self, "--db", db, "add-swl", "--utc", AT, "--freq-mhz",
                                           "438.95", "--mode", "FM", "--call", call, "--country", c)
                self.assertEqual(code, 0, err)
            code, out, _ = Cli.run_cli(self, "--db", db, "stats", "--country", "FR")
            self.assertEqual(code, 0)
            self.assertIn("all\tswl\t70cm\tFM\tunknown\t1\t0", out)
            with self.assertRaises(SystemExit) as cm, \
                    contextlib.redirect_stderr(io.StringIO()):
                main(["--db", db, "stats", "--country", "ZZ"])     # usage error, as --band
            self.assertEqual(cm.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
