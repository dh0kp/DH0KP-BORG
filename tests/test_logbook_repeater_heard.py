# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Repeater id match (#20) as a logbook rx_event (#31)."""
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from borg.ear import ident as I  # noqa: E402
from borg.ear.events import cw_event  # noqa: E402
from borg.logbook import Logbook  # noqa: E402
from borg.logbook.model import Kind, Path  # noqa: E402
from borg.logbook import repeater_heard as R  # noqa: E402

SRC = "contracts/station/repeaters.v1.json"
IDS = I.expected_from_profile(ROOT / SRC)


def match(words, uncertain_first=False, seg=1):
    ev, t = [], 0.0
    for w in words.split():
        for ch in w:
            ev.append({"kind": "char", "t": round(t, 3), "text": ch, "code": ".", "known": ch != "*",
                       "wpm": 20.0, "snr_db": 30.0,
                       **({"uncertain_start": True} if uncertain_first and not ev else {})})
            t += 0.5
        ev.append({"kind": "word_gap", "t": round(t, 3)})
        t += 0.5
    ev.append({"kind": "pause", "t": round(t, 3), "forced": False, "word_gap": True})
    return I.match(cw_event(ev, utc_start=1798462800.33, source="test", segment_id=seg), IDS, SRC)


class RepeaterHeardTests(unittest.TestCase):
    def test_observed_sets_the_repeater(self):
        e = R.entry_from_match(match("DB0SE"))
        self.assertEqual((e.kind, e.repeater_id, e.path, e.source, e.call_raw),
                         (Kind.RX_EVENT, "DB0SE", Path.REPEATER, "cw", None))
        self.assertIn("not operator-confirmed", e.notes)
        self.assertEqual(e.start_utc.isoformat()[:19], "2026-12-28T13:00:00")

    def test_candidate_is_never_entered_as_observed(self):
        for words in ("B0SE", "IB0SE"):
            e = R.entry_from_match(match(words, uncertain_first=True))
            self.assertEqual((e.kind, e.repeater_id, e.path), (Kind.RX_EVENT, None, Path.UNKNOWN))
            self.assertIn(f"candidate DB0SE, not observed: read {words}", e.notes)

    def test_conflict_and_other_calls_are_notes_only(self):
        e = R.entry_from_match(match("DL1ABC/P"))
        self.assertEqual((e.kind, e.repeater_id, e.call_raw), (Kind.RX_EVENT, None, None))
        self.assertIn("DL1ABC/P fits no expected", e.notes)
        e = R.entry_from_match(match("DB0SE DE DL1ABC"))
        self.assertIn("other callsign-like words: DL1ABC", e.notes)
        self.assertIsNone(e.call_raw)                                   # no SWL of DL1ABC here

    def test_unknown_gives_no_entry(self):
        self.assertIsNone(R.entry_from_match(match("E T E")))

    def test_frequency_only_from_a_named_configuration(self):
        m = match("DB0SE")
        self.assertIsNone(R.entry_from_match(m).rx_mhz)                # not from the profile
        with self.assertRaises(ValueError):
            R.entry_from_match(m, rx_mhz=438.95)
        e = R.entry_from_match(m, rx_mhz=438.95, rx_mhz_source="station.toml")
        self.assertEqual((e.rx_mhz, e.tx_mhz), (438.95, None))
        self.assertIn("rx from station.toml", e.notes)

    def test_never_a_confidence(self):
        for words in ("DB0SE", "DL1ABC"):
            self.assertIsNone(R.entry_from_match(match(words)).confidence)

    def test_wrong_input_is_refused(self):
        for bad in ({}, {"format": "borg.repeater-id-match", "version": "1", "state": "confirmed"}):
            with self.assertRaises(ValueError):
                R.entry_from_match(bad)

    def test_same_event_is_recorded_once(self):
        lb = Logbook(":memory:")
        m = match("DB0SE")
        first = R.record(lb, m)
        self.assertEqual(R.record(lb, m), [])
        self.assertEqual(first, [R.entry_id_for(m["event_id"])])
        self.assertEqual(len(lb.entries(Kind.RX_EVENT)), 1)
        other = match("DB0SE", seg=2)                                  # another event: its own entry
        self.assertNotEqual(R.record(lb, other), [])

    def test_clean_errors(self):
        m = match("DB0SE")
        for kw in ({"rx_mhz": 438.95, "rx_mhz_source": "a\nb"}, {"rx_mhz_source": "station.toml"},
                   {"rx_mhz": 438.95, "rx_mhz_source": 5}):
            with self.subTest(kw=kw), self.assertRaises(ValueError):
                R.entry_from_match(m, **kw)
        for eid in (None, "", 5):
            bad = dict(m, event_id=eid)
            with self.subTest(event_id=eid), self.assertRaises(ValueError):
                R.entry_from_match(bad)
        for key in ("observed_token", "matched_id", "basis", "event_id", "utc_start", "state"):
            bad = dict(m)
            del bad[key]
            with self.subTest(key=key), self.assertRaises(ValueError):
                R.entry_from_match(bad)

    def test_cw_is_a_machine_source_for_adif(self):
        from borg.logbook import adif
        self.assertIn("cw", adif.MACHINE_SOURCES)

    def test_record_into_logbook(self):
        lb = Logbook(":memory:")
        ids = R.record(lb, match("DB0SE"))
        self.assertEqual(len(ids), 1)
        self.assertEqual(R.record(lb, match("TEST")), [])
        e = lb.get(ids[0])
        self.assertEqual((e.kind, e.repeater_id, e.source), (Kind.RX_EVENT, "DB0SE", "cw"))


if __name__ == "__main__":
    unittest.main()
