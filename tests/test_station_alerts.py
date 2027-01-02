# SPDX-FileCopyrightText: 2027 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Local alerts with duplicate filter (#252). Synthetic data only."""
import pathlib
import sys
import unittest
from datetime import datetime, timedelta, timezone

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from borg.station.alerts import Sighting, alerts  # noqa: E402
from borg.station.watch import Activity, Span, ledger  # noqa: E402

T0 = datetime(2027, 1, 2, tzinfo=timezone.utc)
CH = "438.9500"


def t(minutes):
    return T0 + timedelta(minutes=minutes)


class RareCall(unittest.TestCase):
    def test_new_call_alerts_once_then_dedups(self):
        r = alerts([Sighting(t(0), "q3test", 0.9), Sighting(t(5), "Q3TEST", 0.95)], rare_below=5)
        (a,) = r["alerts"]
        self.assertEqual((a["kind"], a["call"], a["seen_before"], a["suppressed"]),
                         ("rare_call", "Q3TEST", 0, 1))

    def test_after_dedup_window_alerts_again_while_still_rare(self):
        r = alerts([Sighting(t(0), "Q3TEST", 0.9), Sighting(t(90), "Q3TEST", 0.9)], rare_below=5)
        self.assertEqual([a["seen_before"] for a in r["alerts"]], [0, 1])

    def test_known_call_is_not_rare(self):
        r = alerts([Sighting(t(0), "Q3TEST", 0.9)], history={"q3test": 3}, rare_below=3)
        self.assertEqual(r["alerts"], [])

    def test_second_sighting_not_rare_with_default(self):
        r = alerts([Sighting(t(0), "Q3TEST", 0.9), Sighting(t(120), "Q3TEST", 0.9)])
        self.assertEqual(len(r["alerts"]), 1)

    def test_low_confidence_counted_not_alerted(self):
        r = alerts([Sighting(t(0), "Q3TEST", 0.5)])
        self.assertEqual((r["alerts"], r["low_confidence"]), ([], 1))

    def test_time_order_not_input_order(self):
        r = alerts([Sighting(t(30), "Q3TEST", 0.9), Sighting(t(0), "Q3TEST", 0.9)])
        self.assertEqual(r["alerts"][0]["at"], t(0).isoformat())

    def test_bad_input_refused(self):
        bad = [
            dict(sightings=[Sighting(datetime(2027, 1, 2), "Q3TEST", 0.9)]),
            dict(sightings=[Sighting(t(0), "no call!", 0.9)]),
            dict(sightings=[Sighting(t(0), "Q3TEST", 1.5)]),
            dict(sightings=[("Q3TEST",)]),
            dict(history={"Q3TEST": -1}),
            dict(baseline={CH: 2}),
            dict(rare_below=0),
            dict(dedup_s=-1),
            dict(unknown=1),
            dict(ledger={"format": "other"}),
        ]
        for kw in bad:
            with self.subTest(kw=kw), self.assertRaises(ValueError):
                alerts(**kw)


class Activity_(unittest.TestCase):
    def report(self, acts, spans=None):
        spans = spans or [Span(438.95, t(0), t(180), "fixed")]
        return ledger(t(0), t(180), spans, acts)

    def test_busy_hour_against_baseline(self):
        r = alerts(ledger=self.report([Activity(t(60), t(90))]), baseline={CH: 0.05})
        (a,) = r["alerts"]
        self.assertEqual((a["kind"], a["channel"], a["ratio"]), ("activity", CH, 0.5))
        self.assertEqual(a["hour"], t(60).isoformat())

    def test_no_baseline_no_alert(self):
        self.assertEqual(alerts(ledger=self.report([Activity(t(60), t(90))]))["alerts"], [])

    def test_hardly_observed_hour_says_nothing(self):
        rep = self.report([Activity(t(0), t(10))], spans=[Span(438.95, t(0), t(15), "fixed")])
        self.assertEqual(alerts(ledger=rep, baseline={CH: 0.01})["alerts"], [])

    def test_ratio_floor_and_factor(self):
        rep = self.report([Activity(t(0), t(6))])                       # 0.1
        self.assertEqual(alerts(ledger=rep, baseline={CH: 0.01})["alerts"], [])   # < min_ratio
        rep = self.report([Activity(t(0), t(30))])                      # 0.5
        self.assertEqual(alerts(ledger=rep, baseline={CH: 0.2})["alerts"], [])    # < 3x

    def test_consecutive_busy_hours_dedup(self):
        r = alerts(ledger=self.report([Activity(t(0), t(120))]), baseline={CH: 0.05},
                   dedup_s=7200)
        (a,) = r["alerts"]
        self.assertEqual(a["suppressed"], 1)

    def test_no_side_effects_and_local_note(self):
        r = alerts()
        self.assertEqual((r["format"], r["alerts"]), ("borg.station.alerts", []))
        self.assertIn("nothing is sent", r["note"])


if __name__ == "__main__":
    unittest.main()
