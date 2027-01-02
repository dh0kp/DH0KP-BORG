# SPDX-FileCopyrightText: 2027 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""LOG view 0.4 (#31, #275): DXCC coverage from the stored hints. Stage A: temporary
logbooks with invented callsigns, a synthetic CTY.CSV and the bundled AD1C table."""
import pathlib
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg.core import log_view  # noqa: E402
from borg.logbook import Entry, Kind, Logbook, Path  # noqa: E402
from borg.logbook import cty  # noqa: E402
from borg.logbook.cty import BUNDLED, CtyTable  # noqa: E402

T0 = datetime(2026, 12, 27, 18, 30, 0, tzinfo=timezone.utc)
CSV = """\
QA,Testland,901,EU,14,28,50.00,-8.00,-1.0,QA QB =VER20270102;
QC,Otherland,902,EU,14,28,51.00,-9.00,-1.0,QC;
*QX,Not An Entity,901,EU,15,28,45.00,-7.00,-1.0,QX;
"""


def _swl(call, minutes, **kw):
    base = dict(kind=Kind.SWL, call_raw=call, start_utc=T0 + timedelta(minutes=minutes),
                rx_mhz=145.5, mode="FM", path=Path.DIRECT)
    base.update(kw)
    return Entry(**base)


def _qso(lb, call, minutes, qsl=False):
    cand = lb.add(Entry(kind=Kind.QSO_CANDIDATE, call_raw=call, start_utc=T0 + timedelta(minutes=minutes),
                        tx_mhz=14.2, rx_mhz=14.2, mode="SSB", path=Path.DIRECT, rst_sent="59",
                        rst_rcvd="57"))
    lb.confirm_qso(cand, operator="Op Invented", own_call="Q0TEST", at=T0 + timedelta(minutes=minutes + 1))
    if qsl:
        lb.correct(cand, by="Op Invented", reason="QSL card received", qsl_rcvd=True)
    return cand


def _write(lb, path):
    dst = sqlite3.connect(path)
    try:
        lb.db.backup(dst)
    finally:
        dst.close()
        lb.close()


class Coverage(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.tmp = pathlib.Path(d.name)

    def test_groups_apart_and_no_total_for_a_foreign_table(self):
        lb = Logbook(":memory:", cty=CtyTable.parse_csv(CSV, sha256="cd" * 32))
        _qso(lb, "QA1AB", 0, qsl=True)
        _qso(lb, "QB2CD", 5)                              # Testland again
        _qso(lb, "QC1AB", 10)
        lb.add(Entry(kind=Kind.QSO_CANDIDATE, call_raw="QC2XY", start_utc=T0, tx_mhz=14.2, rx_mhz=14.2,
                     mode="SSB", path=Path.DIRECT, rst_sent="59", rst_rcvd="57"))   # counts for none
        lb.add(_swl("QC3AB", 20))
        lb.add(_swl("QX1AB", 21))                         # '*' record: no entity
        lb.add(_swl("ZZ9ZZ", 22))                         # no match
        _write(lb, self.tmp / "log.sqlite")
        d = log_view.view(log_view.LogReader(self.tmp / "log.sqlite"))
        c = d["dxcc_coverage"]
        self.assertEqual((c["qso_operator_confirmed"], c["qsl_received"], c["received"]), (2, 1, 1))
        self.assertIsNone(c["denominator"])               # not the bundled table
        self.assertEqual(c["sources"], [{"cty_version": "20270102", "cty_sha256": "cd" * 32}])
        self.assertIn("not proof of location", c["basis"])
        _, _, flt = log_view.parse_query({"call": "QA1AB"})
        self.assertEqual(log_view.view(log_view.LogReader(self.tmp / "log.sqlite"), flt=flt)["dxcc_coverage"], c)

    def test_bundled_table_gives_the_total(self):
        self.assertEqual(len(CtyTable.load(BUNDLED).dxcc_keys()), cty.BUNDLED_DXCC_ENTITIES)
        lb = Logbook(":memory:", cty=CtyTable.load(BUNDLED))
        lb.add(_swl("F1AAA", 0))
        lb.add(_swl("JA1AAA", 1))
        _qso(lb, "VK2AAA", 2)
        _write(lb, self.tmp / "log.sqlite")
        c = log_view.view(log_view.LogReader(self.tmp / "log.sqlite"))["dxcc_coverage"]
        self.assertEqual((c["qso_operator_confirmed"], c["qsl_received"], c["received"], c["denominator"]),
                         (1, 0, 2, 340))

    def test_unavailable_and_empty(self):
        d = log_view.view(None)
        self.assertEqual({k: d["dxcc_coverage"][k] for k in log_view.COVERAGE_GROUPS}, dict.fromkeys(log_view.COVERAGE_GROUPS, 0))
        self.assertIsNone(d["dxcc_coverage"]["denominator"])
        self.assertEqual(d["dxcc_coverage"]["sources"], [])
        d = log_view.view(log_view.LogReader(self.tmp / "missing.sqlite"))
        self.assertIs(d["available"], False)
        self.assertEqual(d["dxcc_coverage"]["received"], 0)

    def test_ui_shows_the_line(self):
        ui = ROOT / "src" / "borg" / "core" / "ui"
        html, js = (ui / "index.html").read_text(), (ui / "deck.js").read_text()
        self.assertIn('<td id="log-status-dxcc">&mdash;</td>', html)
        self.assertIn('$("log-status-dxcc").textContent = fmtCoverage(d.dxcc_coverage);', js)
        self.assertIn('"filter", "dxcc"];', js)          # reset to a dash when unavailable
        self.assertIn("not proof of location", js)


if __name__ == "__main__":
    unittest.main()
