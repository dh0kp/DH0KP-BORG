# SPDX-FileCopyrightText: 2027 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Watch ledger (#252): observed, active, silent and unobserved time. Synthetic."""
import pathlib
import sys
import unittest
from datetime import datetime, timedelta, timezone

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from borg.station.watch import Activity, Gap, Span, ledger  # noqa: E402

T0 = datetime(2027, 1, 2, 10, 0, tzinfo=timezone.utc)
DB0SE = 438.95


def t(minutes):
    return T0 + timedelta(minutes=minutes)


class Ledger(unittest.TestCase):
    def test_fixed_watch_active_silent_unobserved(self):
        r = ledger(t(0), t(120), [Span(DB0SE, t(0), t(60), "fixed")],
                   [Activity(t(10), t(11), DB0SE), Activity(t(30), t(32))])
        (ch,) = r["channels"]
        self.assertEqual((ch["observed_s"], ch["active_s"], ch["silent_s"], ch["bursts"]),
                         (3600, 180, 3420, 2))
        self.assertEqual(r["unobserved_s"], 3600)
        self.assertEqual(ch["first_activity"], t(10).isoformat())
        self.assertEqual(ch["last_activity"], t(32).isoformat())

    def test_unobserved_hour_is_none_not_zero(self):
        r = ledger(t(0), t(120), [Span(DB0SE, t(0), t(60), "fixed")])
        h = r["hourly"]["438.9500"]
        self.assertEqual([x["ratio"] for x in h], [0.0, None])
        self.assertEqual(h[1]["observed_s"], 0)

    def test_gap_cuts_span_and_activity_in_gap_is_unassigned(self):
        r = ledger(t(0), t(60), [Span(DB0SE, t(0), t(60), "fixed")],
                   [Activity(t(20), t(21), DB0SE)], [Gap(t(15), t(25), "clone")])
        (ch,) = r["channels"]
        self.assertEqual(ch["observed_s"], 3000)
        self.assertEqual(ch["bursts"], 0)
        self.assertEqual(r["unassigned"], {"count": 1, "active_s": 60})
        self.assertEqual(r["gaps"], [{"start": t(15).isoformat(), "end": t(25).isoformat(),
                                      "reason": "clone"}])
        self.assertEqual(r["unobserved_s"], 600)

    def test_unverified_tuning_never_gets_activity(self):
        r = ledger(t(0), t(60), [Span(DB0SE, t(0), t(60), "unverified")],
                   [Activity(t(5), t(6), DB0SE)])
        self.assertEqual(r["channels"], [])
        self.assertEqual(r["unassigned"]["count"], 1)
        self.assertEqual(r["unverified_tuning_s"], 3600)
        self.assertEqual(r["unobserved_s"], 0)          # heard, but not on a known channel

    def test_frequency_alone_does_not_assign(self):
        r = ledger(t(0), t(60), [Span(DB0SE, t(0), t(30), "verified"),
                                 Span(439.1, t(30), t(60), "verified")],
                   [Activity(t(10), t(11), 439.1), Activity(t(40), t(41), 439.1)])
        by = {c["freq_mhz"]: c for c in r["channels"]}
        self.assertEqual((by[DB0SE]["bursts"], by[439.1]["bursts"]), (0, 1))
        self.assertEqual(r["unassigned"]["count"], 1)    # 439.1 stated while on 438.95

    def test_burst_over_a_channel_change_counts_on_both(self):
        r = ledger(t(0), t(60), [Span(DB0SE, t(0), t(30), "verified"),
                                 Span(439.1, t(30), t(60), "verified")],
                   [Activity(t(29), t(31))])
        self.assertEqual([c["active_s"] for c in r["channels"]], [60, 60])

    def test_partly_assigned_activity_books_the_rest(self):
        # finding 1 of the review of #340: 20-50 min, span only to 30 min
        r = ledger(t(0), t(60), [Span(DB0SE, t(0), t(30), "fixed")], [Activity(t(20), t(50))])
        self.assertEqual(r["channels"][0]["active_s"], 600)
        self.assertEqual(r["unassigned"], {"count": 1, "active_s": 1200})

    def test_clone_gap_in_the_middle_of_a_burst(self):
        r = ledger(t(0), t(60), [Span(DB0SE, t(0), t(60), "fixed")], [Activity(t(10), t(20))],
                   [Gap(t(14), t(16), "clone")])
        (ch,) = r["channels"]
        self.assertEqual((ch["active_s"], ch["bursts"]), (480, 1))      # one burst, not two
        self.assertEqual(r["unassigned"], {"count": 1, "active_s": 120})
        self.assertEqual(ch["active_s"] + r["unassigned"]["active_s"], 600)

    def test_overlapping_reports_counted_once(self):
        # finding 2: squelch and a decode of the same signal
        r = ledger(t(0), t(60), [Span(DB0SE, t(0), t(60), "fixed")],
                   [Activity(t(10), t(20)), Activity(t(15), t(25), DB0SE)])
        (ch,) = r["channels"]
        self.assertEqual((ch["active_s"], ch["bursts"], ch["silent_s"]), (900, 1, 2700))
        self.assertTrue(all(x["ratio"] is None or x["ratio"] <= 1 for x in r["hourly"]["438.9500"]))

    def test_active_never_exceeds_observed(self):
        acts = [Activity(t(0), t(60)) for _ in range(5)]
        r = ledger(t(0), t(60), [Span(DB0SE, t(0), t(60), "fixed")], acts)
        self.assertEqual((r["channels"][0]["active_s"], r["channels"][0]["silent_s"]), (3600, 0))
        self.assertEqual(r["hourly"]["438.9500"][0]["ratio"], 1.0)

    def test_burst_over_adjacent_spans_of_one_frequency_counts_once(self):
        # finding 3
        r = ledger(t(0), t(60), [Span(DB0SE, t(0), t(30), "fixed"),
                                 Span(DB0SE, t(30), t(60), "verified")], [Activity(t(25), t(35))])
        self.assertEqual((r["channels"][0]["bursts"], r["channels"][0]["active_s"]), (1, 600))

    def test_separate_bursts(self):
        r = ledger(t(0), t(60), [Span(DB0SE, t(0), t(60), "fixed")],
                   [Activity(t(1), t(2)), Activity(t(3), t(4)), Activity(t(4), t(5))])
        self.assertEqual(r["channels"][0]["bursts"], 2)                 # touching ones join

    def test_overlapping_spans_refused(self):
        with self.assertRaisesRegex(ValueError, "one frequency at a time"):
            ledger(t(0), t(60), [Span(DB0SE, t(0), t(30), "fixed"),
                                 Span(439.1, t(20), t(40), "fixed")])

    def test_bad_input_refused(self):
        naive = datetime(2027, 1, 2, 10, 0)
        cases = [
            lambda: ledger(naive, t(60)),
            lambda: ledger(t(60), t(0)),
            lambda: ledger(t(0), t(60), [Span(DB0SE, t(10), t(5), "fixed")]),
            lambda: ledger(t(0), t(60), [Span(DB0SE, t(0), t(5), "guessed")]),
            lambda: ledger(t(0), t(60), [Span(-1, t(0), t(5), "fixed")]),
            lambda: ledger(t(0), t(60), [Span(True, t(0), t(5), "fixed")]),
            lambda: ledger(t(0), t(60), gaps=[Gap(t(0), t(5), " ")]),
            lambda: ledger(t(0), t(60), activity=[Activity(t(0), t(1), float("nan"))]),
        ]
        for i, f in enumerate(cases):
            with self.subTest(case=i), self.assertRaises(ValueError):
                f()

    def test_window_clips_and_other_offsets(self):
        cet = timezone(timedelta(hours=1))
        r = ledger(t(0).astimezone(cet), t(30).astimezone(cet),
                   [Span(DB0SE, t(-30), t(90), "fixed")], [Activity(t(-5), t(5))])
        (ch,) = r["channels"]
        self.assertEqual((ch["observed_s"], ch["active_s"]), (1800, 300))
        self.assertEqual(r["window"]["start"], t(0).isoformat())

    def test_instant_decode_counts_as_burst(self):
        r = ledger(t(0), t(60), [Span(DB0SE, t(0), t(60), "fixed")],
                   [Activity(t(10), t(10), DB0SE)])
        self.assertEqual((r["channels"][0]["bursts"], r["channels"][0]["active_s"]), (1, 0))

    def test_pure(self):
        src = (ROOT / "src/borg/station/watch.py").read_text()
        for bad in ("import socket", "subprocess", "open(", "serial", "request_ptt"):
            self.assertNotIn(bad, src)


if __name__ == "__main__":
    unittest.main()
