# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Search and filter for the logbook (#31), stage A: callsign (with wildcards),
band, mode, path and UTC period for list, list-dxcc, stats and export-adif.
Synthetic entries with invented callsigns only."""
import contextlib
import io
import os
import pathlib
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
from borg.logbook import Entry, Kind, Logbook, Path, adif, search  # noqa: E402
from borg.logbook import __main__ as cli  # noqa: E402

T0 = datetime(2026, 12, 27, 18, 0, tzinfo=timezone.utc)
SAMPLE_CTY = """\
Testland:                 14:  28:  EU:   50.00:    -8.00:    -1.0:  QA:
    QA,QB,=VER20261224;
"""


def fill(lb):
    lb.add(Entry(kind=Kind.SWL, start_utc=T0, call_raw="q1aaa", rx_mhz=145.6, mode="fm",
                 path=Path.REPEATER, repeater_id="Q0RPT"))
    lb.add(Entry(kind=Kind.SWL, start_utc=T0 + timedelta(days=1), call_raw="Q1AAA/P",
                 rx_mhz=7.1, mode="SSB", path=Path.DIRECT, owner_id="u-trainee-1"))
    lb.add(Entry(kind=Kind.SWL, start_utc=T0 + timedelta(days=2), call_raw="Q2BBB",
                 rx_mhz=14.074, mode="FT8", path=Path.DIRECT, source="asr", confidence=0.9))
    lb.add(Entry(kind=Kind.RX_EVENT, start_utc=T0, rx_mhz=145.6, mode="FM"))
    eid = lb.add(Entry(kind=Kind.QSO_CANDIDATE, start_utc=T0 + timedelta(days=5),
                       call_raw="QA3CCC", tx_mhz=14.074, mode="FT8", path=Path.DIRECT))
    lb.confirm_qso(eid, operator="op-1", own_call="N0CALL", at=T0 + timedelta(days=6))
    lb.add(Entry(kind=Kind.SWL, start_utc=T0 + timedelta(days=7), call_raw="Q4DDD"))
    return lb


def calls(entries):
    return [e.call for e in entries]


class FilterTests(unittest.TestCase):
    def setUp(self):
        self.lb = fill(Logbook())
        self.addCleanup(self.lb.close)
        self.es = self.lb.entries()

    def sel(self, **kw):
        return calls(search.select(self.es, search.Filter(**kw)))

    def test_no_filter_keeps_everything(self):
        self.assertEqual(search.select(self.es, None), self.es)
        self.assertEqual(search.select(self.es, search.Filter()), self.es)

    def test_call_exact_and_wildcards(self):
        self.assertEqual(self.sel(call="q1aaa"), ["Q1AAA"])        # exact, case-insensitive
        self.assertEqual(self.sel(call="Q1AAA*"), ["Q1AAA", "Q1AAA/P"])
        self.assertEqual(self.sel(call="Q?BBB"), ["Q2BBB"])
        self.assertEqual(self.sel(call="*CCC"), ["QA3CCC"])
        self.assertEqual(self.sel(call="*"), ["Q1AAA", "Q1AAA/P", "Q2BBB", "QA3CCC",
                                              "Q4DDD"])   # the rx_event has no call
        for bad in ("Q1.AAA", "Q1(A", "", "Q1AAA;", "Ä1AA"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                search.Filter(call=bad).checked()

    def test_band_mode_path(self):
        self.assertEqual(self.sel(band="20M"), ["Q2BBB", "QA3CCC"])
        self.assertEqual(self.sel(band="unknown"), ["Q4DDD"])
        self.assertCountEqual(self.sel(mode="fm"), ["Q1AAA", None])
        self.assertEqual(self.sel(mode="unknown"), ["Q4DDD"])
        self.assertEqual(self.sel(path=Path.REPEATER), ["Q1AAA"])
        self.assertEqual(self.sel(path="direct", band="40m"), ["Q1AAA/P"])
        with self.assertRaises(ValueError):
            search.Filter(band="11m").checked()
        with self.assertRaises(ValueError):
            search.Filter(mode="  ").checked()
        with self.assertRaises(ValueError):
            search.Filter(path="radio").checked()

    def test_period_since_inclusive_until_exclusive(self):
        self.assertEqual(self.sel(since="2026-12-28"), ["Q1AAA/P", "Q2BBB", "QA3CCC", "Q4DDD"])
        self.assertCountEqual(self.sel(until="2026-12-28"), ["Q1AAA", None])
        self.assertEqual(self.sel(since="2026-12-28T18:00:00Z", until="2026-12-29T18:00:00Z"),
                         ["Q1AAA/P"])
        # an offset is converted to UTC: 19:00+01:00 is 18:00Z, the start of Q1AAA/P
        self.assertEqual(self.sel(since="2026-12-28T19:00:00+01:00",
                                  until="2026-12-28T19:00:01+01:00"), ["Q1AAA/P"])
        for kw in ({"since": "2026-12-28T18:00:00"},           # no offset
                   {"since": "2026-12-29", "until": "2026-12-28"},
                   {"since": "2026-12-29", "until": "2026-12-29"},
                   {"until": "28.12.2026"}):
            with self.subTest(kw=kw), self.assertRaises(ValueError):
                search.Filter(**kw).checked()

    def test_filter_never_changes_entries(self):
        before = self.lb.entries()
        search.select(self.es, search.Filter(call="*", band="20m"))
        self.assertEqual(self.lb.entries(), before)


class CliTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir = pathlib.Path(d.name)
        self.db = str(self.dir / "log.sqlite")
        lb = fill(Logbook(self.db))
        lb.close()

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = cli.main(["--db", self.db, *argv])
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue(), err.getvalue()

    def test_list_filters(self):
        code, out, _ = self.run_cli("list", "--call", "Q1AAA*", "--path", "direct")
        self.assertEqual(code, 0)
        rows = [line.split("\t") for line in out.splitlines()]
        self.assertEqual([(r[1], r[6], r[10]) for r in rows],
                         [("swl", "Q1AAA/P", "u-trainee-1")])
        code, out, _ = self.run_cli("list", "--kind", "swl", "--band", "20m")
        self.assertEqual([line.split("\t")[6] for line in out.splitlines()], ["Q2BBB"])
        code, out, _ = self.run_cli("list", "--mode", "fm", "--until", "2026-12-28")
        self.assertEqual(len(out.splitlines()), 2)
        code, out, _ = self.run_cli("list", "--owner", "station", "--call", "Q1AAA*")
        self.assertEqual([line.split("\t")[6] for line in out.splitlines()], ["Q1AAA"])

    def test_stats_over_a_period(self):
        code, out, _ = self.run_cli("stats", "--since", "2026-12-29", "--until", "2027-01-02")
        self.assertEqual(code, 0)
        rows = [line.split("\t") for line in out.splitlines()[1:] if not line.startswith("#")]
        self.assertEqual([(r[1], r[2], r[5]) for r in rows if r[0] == "all"],
                         [("swl", "20m", "1"), ("qso", "20m", "1")])
        self.assertIn("confirmed QSOs: 1", out)
        self.assertIn("received (rx_event+swl): 1 ", out)

    def test_export_filter_keeps_export_rules(self):
        out_file = self.dir / "out.adi"
        code, _, err = self.run_cli("export-adif", "--band", "20m", "--out", str(out_file))
        self.assertEqual(code, 0)
        text = out_file.read_text(encoding="ascii")
        got = [r["CALL"] for r in adif.parse(text)]
        self.assertEqual(got, ["QA3CCC"])          # the asr swl Q2BBB stays out
        self.assertIn("1 unconfirmed asr swl entries left out", err)
        self.assertNotIn("u-trainee-1", text)
        code, out, _ = self.run_cli("export-adif", "--call", "Q1AAA*")
        self.assertEqual([r["CALL"] for r in adif.parse(out)], ["Q1AAA", "Q1AAA/P"])
        self.assertNotIn("u-trainee-1", out)
        self.assertNotIn("owner", out.lower())
        code, out, err = self.run_cli("export-adif", "--call", "Q9ZZZ")
        self.assertEqual((code, adif.parse(out), err), (0, [], ""))

    def test_list_dxcc_filter(self):
        cty = self.dir / "cty.dat"
        cty.write_text(SAMPLE_CTY, encoding="ascii")
        code, _, _ = self.run_cli("backfill-dxcc", "--cty", str(cty))
        self.assertEqual(code, 0)
        code, out, _ = self.run_cli("list-dxcc", "--since", "2027-01-01", "--until",
                                    "2027-01-03")
        rows = [line.split("\t") for line in out.splitlines()[1:] if not line.startswith("#")]
        self.assertEqual([(r[2], r[3]) for r in rows], [("QA3CCC", "Testland")])

    def test_bad_filter_is_a_usage_error_and_opens_nothing(self):
        missing = str(self.dir / "new.sqlite")
        for argv in (["list", "--band", "11m"], ["list", "--call", "Q1;AA"],
                     ["stats", "--since", "2026-12-28T18:00:00"],
                     ["export-adif", "--since", "2027-01-02", "--until", "2027-01-01"]):
            out, err = io.StringIO(), io.StringIO()
            with self.subTest(argv=argv), contextlib.redirect_stdout(out), \
                    contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as cm:
                cli.main(["--db", missing, *argv])
            self.assertEqual(cm.exception.code, 2)
            self.assertFalse(os.path.exists(missing))


if __name__ == "__main__":
    unittest.main()
