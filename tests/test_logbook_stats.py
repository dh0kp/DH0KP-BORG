# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Local logbook statistics (#31): counts by kind/band/mode/path/month for the
operator; confirmed contacts and QSL kept apart from receptions."""
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg.logbook import Entry, Kind, Logbook, Path, adif, stats  # noqa: E402

T0 = datetime(2027, 4, 30, 23, 30, tzinfo=timezone.utc)


def logbook(path=None):
    lb = Logbook(path) if path else Logbook()
    lb.add(Entry(kind=Kind.SWL, start_utc=T0, call_raw="Q0TEST", rx_mhz=145.6, mode="fm",
                 path=Path.REPEATER, repeater_id="Q0RPT"))
    lb.add(Entry(kind=Kind.SWL, start_utc=T0 + timedelta(hours=1), call_raw="Q1TEST",
                 rx_mhz=145.6, mode="FM", path=Path.REPEATER))           # 2027-05 UTC
    lb.add(Entry(kind=Kind.RX_EVENT, start_utc=T0, rx_mhz=145.6, mode="FM"))
    for i, mode in enumerate(("FT4", "FT8", "FT8")):
        eid = lb.add(Entry(kind=Kind.QSO_CANDIDATE, start_utc=T0 + timedelta(days=2, minutes=i),
                           call_raw=f"Q{i + 2}TEST", tx_mhz=14.074, mode=mode, path=Path.DIRECT))
        if mode == "FT8":
            lb.confirm_qso(eid, operator="op-1", own_call="Q9OWN", at=T0 + timedelta(days=3))
    q = lb.entries(Kind.QSO)[0]
    lb.correct(q.id, by="operator", reason="QSL card", qsl_rcvd=True)
    return lb


class StatsTests(unittest.TestCase):
    def setUp(self):
        self.lb = logbook()
        self.es = self.lb.entries()

    def test_rows(self):
        got = [(r.kind, r.band, r.mode, r.path, r.count, r.qsl) for r in stats.rows(self.es)]
        self.assertEqual(got, [
            ("rx_event", "2m", "FM", "unknown", 1, 0),
            ("swl", "2m", "FM", "repeater", 2, 0),
            ("qso_candidate", "20m", "FT4", "direct", 1, 0),   # local view keeps FT4
            ("qso", "20m", "FT8", "direct", 2, 1),
        ])

    def test_by_month_uses_utc(self):
        months = {(r.month, r.kind): r.count for r in stats.rows(self.es, by_month=True)}
        self.assertEqual(months[("2027-04", "swl")], 1)
        self.assertEqual(months[("2027-05", "swl")], 1)
        self.assertEqual(months[("2027-05", "qso")], 2)

    def test_summary_keeps_confirmed_apart(self):
        s = stats.summary(self.es)
        self.assertEqual(s["received"], 3)
        self.assertEqual(s["qso_operator_confirmed"], 2)
        self.assertEqual(s["qsl_received"], 1)
        self.assertEqual(s["totals"]["qso_candidate"], 1)

    def test_control_characters_refused_in_identifier_fields(self):
        # Review of #79: a tab or newline in a logged mode would break the TSV output.
        lb = Logbook()
        for field in ("mode", "repeater_id", "source", "rst_sent", "rst_rcvd"):
            for bad in ("F\tM", "F\nM", "F\x00M"):
                with self.subTest(field=field, value=bad), self.assertRaises(ValueError):
                    lb.add(Entry(kind=Kind.SWL, start_utc=T0, call_raw="Q0TEST",
                                 **{field: bad}))
        # a foreign ADIF record with a tab in MODE fails the whole import, nothing written
        text = ("<ADIF_VER:5>3.1.4 <EOH>\n<CALL:6>Q0TEST <QSO_DATE:8>20270101 "
                "<TIME_ON:4>1200 <MODE:4>F\tM8 <BAND:2>2m <SWL:1>Y <EOR>\n")
        lb2 = Logbook()
        with self.assertRaisesRegex(ValueError, "mode must be text without control"):
            adif.import_into(lb2, text)
        self.assertEqual(lb2.entries(), [])
        # free-text notes may still contain line breaks
        lb.add(Entry(kind=Kind.SWL, start_utc=T0, call_raw="Q0TEST", mode="FM",
                     notes="first line\nsecond line"))

    def test_empty(self):
        self.assertEqual(stats.rows([]), [])
        self.assertEqual(stats.summary([])["qso_operator_confirmed"], 0)

    def test_cli(self):
        with tempfile.TemporaryDirectory() as d:
            db = os.path.join(d, "log.sqlite")
            logbook(db).close()
            env = dict(os.environ, PYTHONPATH=str(ROOT / "src"))
            run = lambda *a: subprocess.run([sys.executable, "-m", "borg.logbook", "--db", db,
                                             "stats", *a], capture_output=True, text=True,
                                            env=env)
            r = run()
            self.assertEqual(r.returncode, 0, r.stderr)
            lines = r.stdout.splitlines()
            self.assertEqual(lines[0].split("\t"), list(stats.HEADER))
            self.assertIn("all\tqso\t20m\tFT8\tdirect\t2\t1", lines)
            self.assertIn("confirmed QSOs: 2", lines[-1])
            self.assertIn("QSL received: 1", lines[-1])
            r = run("--kind", "swl", "--by-month")
            self.assertEqual([x.split("\t")[0] for x in r.stdout.splitlines()[1:-1]],
                             ["2027-04", "2027-05"])


if __name__ == "__main__":
    unittest.main()
