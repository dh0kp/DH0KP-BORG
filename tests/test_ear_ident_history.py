# SPDX-FileCopyrightText: 2027 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Repeater identification over time (#20). Synthetic decoder events only."""
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from borg.ear import ident  # noqa: E402
from borg.ear.events import cw_event  # noqa: E402
from borg.ear.ident_history import summarize  # noqa: E402

SRC = "contracts/station/repeaters.v1.json"
IDS = ["DB0SE"]


def event(words, at, uncertain_first=False):
    ev, t = [], 0.0
    for w in words.split():
        for ch in w:
            ev.append({"kind": "char", "t": round(t, 3), "text": ch,
                       "code": "." if ch != "*" else "........", "known": ch != "*",
                       "wpm": 20.0, "snr_db": 30.0,
                       **({"uncertain_start": True} if uncertain_first and not ev else {})})
            t += 0.5
        ev.append({"kind": "word_gap", "t": round(t, 3)})
        t += 0.5
    ev.append({"kind": "pause", "t": round(t, 3), "forced": False, "word_gap": True})
    return cw_event(ev, utc_start=at, source="test", segment_id=1)


def m(words, at, **kw):
    return ident.match(event(words, at, **kw), IDS, SRC)


class History(unittest.TestCase):
    def test_live_pattern_is_only_partial(self):
        # what came live on 30.12.: IB0SE and B0SE after a squelch crash
        r = summarize([m("IB0SE", 100.0, uncertain_first=True), m("B0SE", 200.0, uncertain_first=True)])
        rec = r["ids"]["DB0SE"]
        self.assertEqual((rec["observed"], rec["candidate"], rec["support"]), (0, 2, "partial"))
        self.assertEqual(rec["candidate_basis"], {"element_lost_after_uncertain_start": 1,
                                                  "suffix_after_uncertain_start": 1})
        self.assertEqual((rec["first_utc"], rec["last_utc"]),
                         ("1970-01-01T00:01:40.000Z", "1970-01-01T00:03:20.000Z"))

    def test_support_ranks(self):
        cases = [([], "none"), ([m("D*0SE", 1.0)], "weak"), ([m("DB0SE", 1.0)], "single"),
                 ([m("DB0SE", 1.0), m("DB0SE", 2.0)], "repeated")]
        for ms, want in cases:
            with self.subTest(want=want):
                r = summarize(ms) if ms else summarize([m("hello", 1.0)])
                self.assertEqual(r["ids"]["DB0SE"]["support"], want)

    def test_same_event_counted_once(self):
        x = m("DB0SE", 1.0)
        r = summarize([x, dict(x)])
        self.assertEqual((r["events"], r["ids"]["DB0SE"]["observed"]), (1, 1))

    def test_same_event_two_results_refused(self):
        x = m("DB0SE", 1.0)
        y = dict(x, state="unknown", matched_id=None)
        with self.assertRaises(ValueError):
            summarize([x, y])

    def test_conflict_listed_and_does_not_cancel(self):
        other = "DL1ABC"
        r = summarize([m("DB0SE", 1.0), m(other, 2.0), m(other, 3.0), m("noise", 4.0)])
        self.assertEqual(r["ids"]["DB0SE"]["support"], "single")
        self.assertEqual(r["conflicts"], [{"token": other, "events": 2,
                                           "first_utc": "1970-01-01T00:00:02.000Z",
                                           "last_utc": "1970-01-01T00:00:03.000Z"}])
        self.assertEqual(r["unknown"], 1)

    def test_never_confirmed_and_no_number(self):
        r = summarize([m("DB0SE", 1.0), m("DB0SE", 2.0)])
        self.assertNotIn("confirmed", str(r["ids"]))
        self.assertIsInstance(r["ids"]["DB0SE"]["support"], str)
        self.assertEqual(r["expected_sources"], [SRC])

    def test_time_order_across_offsets(self):
        a, b = m("DB0SE", 10.0), m("DB0SE", 20.0)
        b = dict(b, utc_start="1970-01-01T01:00:20+01:00")       # same instant as 20 s
        r = summarize([b, a])
        self.assertEqual(r["ids"]["DB0SE"]["first_utc"], a["utc_start"])

    def test_order_does_not_matter(self):
        a = [m("B0SE", 5.0, uncertain_first=True), m("DB0SE", 1.0)]
        self.assertEqual(summarize(a), summarize(list(reversed(a))))

    def test_bad_input_refused(self):
        good = m("DB0SE", 1.0)
        bad = [{"format": "other"}, dict(good, version="2"), dict(good, state="confirmed"),
               dict(good, event_id=""), dict(good, utc_start="now"),
               dict(good, utc_start=1.0), dict(good, utc_start="1970-01-01T00:00:01"), dict(good, matched_id="DB0XX"), "x",
               dict(good, expected=None), dict(good, expected=[["DB0SE"]]),
               dict(m("noise DL1ABC", 1.0), observed_token=None)]
        for b in bad:
            with self.subTest(b=str(b)[:40]), self.assertRaises(ValueError):
                summarize([b])


if __name__ == "__main__":
    unittest.main()
