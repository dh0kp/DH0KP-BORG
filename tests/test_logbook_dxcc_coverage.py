# SPDX-FileCopyrightText: 2027 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""DXCC entity coverage by callsign-prefix hint (#31): synthetic tables and invented calls,
plus the bundled AD1C CTY.CSV for the denominator. A hint, never proof of location."""
import contextlib
import io
import os
import pathlib
import sys
import tempfile
import unittest
from datetime import datetime, timezone

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
from borg.logbook import Entry, Kind, Path, stats  # noqa: E402
from borg.logbook.__main__ import main  # noqa: E402
from borg.logbook.cty import BUNDLED, CtyTable, dxcc_key  # noqa: E402

T0 = datetime(2026, 12, 27, 18, 30, 0, tzinfo=timezone.utc)
CSV = """\
QA,Testland,901,EU,14,28,50.00,-8.00,-1.0,QA QB;
QC,Otherland,902,EU,14,28,51.00,-9.00,-1.0,QC;
QD,Thirdland,903,AS,24,44,30.00,-100.00,-8.0,QD;
*QX,Not An Entity,901,EU,15,28,45.00,-7.00,-1.0,QX;
"""
DAT = """\
Testland:                 14:  28:  EU:   50.00:    -8.00:    -1.0:  QA:
    QA,QB;
Not An Entity:            15:  28:  EU:   45.00:    -7.00:    -1.0:  *QX:
    QX;
"""


def entry(kind, call, **kw):
    base = dict(kind=kind, call_raw=call, start_utc=T0, rx_mhz=145.5, mode="FM", path=Path.DIRECT)
    if kind in (Kind.QSO, Kind.QSO_CANDIDATE):
        base.update(own_call="N0CALL", tx_mhz=145.5, rst_sent="59", rst_rcvd="59")
    if kind is Kind.QSO:
        base.update(operator_confirmed_by="operator", operator_confirmed_at=T0)
    base.update(kw)
    return Entry(**base)


class Coverage(unittest.TestCase):
    def setUp(self):
        self.t = CtyTable.parse_csv(CSV)

    def test_groups_stay_apart(self):
        es = [entry(Kind.QSO, "QA1AB", qsl_rcvd=True), entry(Kind.QSO, "QB2CD"),   # both Testland
              entry(Kind.QSO, "QC1AB"),
              entry(Kind.QSO_CANDIDATE, "QD1AB"),        # a candidate counts for nothing
              entry(Kind.SWL, "QD2AB"), entry(Kind.SWL, "QX1AB"), entry(Kind.SWL, "ZZ1ZZ"),
              Entry(kind=Kind.RX_EVENT, start_utc=T0, rx_mhz=145.5, mode="FM")]
        c = stats.dxcc_coverage(es, self.t)
        self.assertEqual({k: (v["counted"], v["denominator"]) for k, v in c.items()},
                         {"qso_operator_confirmed": (2, 3), "qsl_received": (1, 3), "received": (1, 3)})
        self.assertEqual(c["qso_operator_confirmed"]["entities"], [901, 902])
        self.assertEqual(c["received"]["entities"], [903])     # '*' and no match are not entities
        self.assertEqual(c["received"]["basis"], "number")

    def test_star_record_is_no_entity(self):
        self.assertEqual(self.t.dxcc_keys(), {901, 902, 903})  # *QX shares 901 but is not counted
        self.assertIsNone(dxcc_key(self.t.lookup("QX1AB").entity))
        self.assertEqual(len(self.t.entities()), 4)

    def test_cty_dat_counts_by_name(self):
        c = stats.dxcc_coverage([entry(Kind.SWL, "QA1AB")], CtyTable.parse(DAT))
        self.assertEqual((c["received"]["counted"], c["received"]["denominator"],
                          c["received"]["basis"], c["received"]["entities"]), (1, 1, "name", ["Testland"]))

    def test_bundled_denominator(self):
        t = CtyTable.load(BUNDLED)
        self.assertEqual(len(t.dxcc_keys()), 340)
        c = stats.dxcc_coverage([entry(Kind.SWL, "F1AAA"), entry(Kind.SWL, "F2AAA"),
                                 entry(Kind.SWL, "JA1AAA")], t)
        self.assertEqual((c["received"]["counted"], c["received"]["denominator"]), (2, 340))
        self.assertEqual(c["received"]["entities"], [227, 339])


class Cli(unittest.TestCase):
    def test_stats_prints_coverage_line(self):
        with tempfile.TemporaryDirectory() as d:
            db, cty = os.path.join(d, "log.sqlite"), os.path.join(d, "cty.csv")
            pathlib.Path(cty).write_text(CSV)
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                self.assertEqual(main(["--db", db, "add-swl", "--utc", "2026-12-27T18:30:00Z",
                                       "--freq-mhz", "145.5", "--mode", "FM", "--call", "QC1AB"]), 0)
                self.assertEqual(main(["--db", db, "stats", "--cty", cty]), 0)
            self.assertIn("# DXCC entities (hint) qso_operator_confirmed: 0 of 3, qsl_received: 0 of 3, "
                          "received: 1 of 3; counted by DXCC number", out.getvalue())


if __name__ == "__main__":
    unittest.main()
