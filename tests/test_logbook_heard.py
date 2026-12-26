# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Callsign candidates (#20) into the logbook (#31): SWL or RX event, never a QSO."""
import ast
import pathlib
import sys
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from borg.ear import Candidate  # noqa: E402
from borg.logbook import Kind, Logbook, Path  # noqa: E402
from borg.logbook import heard  # noqa: E402

AT = "2026-12-26T14:00:00Z"
CLEAR = "CQ CQ de delta lima one alpha bravo charlie"
AMBIGUOUS = "dl one abc and I golf four xray"


class HeardTests(unittest.TestCase):
    def test_unambiguous_call_becomes_swl(self):
        [e] = heard.entries_from_transcript(CLEAR, AT, rx_mhz=145.5, mode="FM")
        self.assertIs(e.kind, Kind.SWL)
        self.assertEqual((e.call, e.source, e.confidence), ("DL1ABC", "asr", 1.0))
        self.assertEqual((e.rx_mhz, e.tx_mhz, e.band, e.mode), (145.5, None, "2m", "FM"))
        self.assertIsNone(e.operator_confirmed_by)
        self.assertIn("transcript words", e.notes)

    def test_ambiguous_call_stays_unknown(self):
        [e] = heard.entries_from_transcript(AMBIGUOUS, AT)
        self.assertIs(e.kind, Kind.RX_EVENT)
        self.assertIsNone(e.call_raw)
        self.assertEqual(e.confidence, 0.35)
        self.assertIn("readings for the operator: G4X, IG4X", e.notes)

    def test_no_candidate_no_entry(self):
        self.assertEqual(heard.entries_from_transcript("nothing to hear here", AT), [])

    def test_never_a_qso(self):
        texts = [CLEAR, AMBIGUOUS, "this is november nine alfa portable", "kilo one alpha bravo"]
        for t in texts:
            for e in heard.entries_from_transcript(t, AT, rx_mhz=438.0):
                with self.subTest(text=t):
                    self.assertIn(e.kind, (Kind.SWL, Kind.RX_EVENT))
                    self.assertIsNone(e.tx_mhz)
                    self.assertIsNone(e.operator_confirmed_by)
        src = (ROOT / "src" / "borg" / "logbook" / "heard.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        names = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
        self.assertNotIn("QSO", names)
        self.assertNotIn("QSO_CANDIDATE", names)
        self.assertNotIn("confirm_qso", names)

    def test_call_without_ambiguity_flag_but_none(self):
        c = Candidate(call=None, first_word=0, last_word=1, confidence=0.2, ambiguous=False,
                      alternatives=())
        with mock.patch.object(heard, "candidates", return_value=[c]):
            [e] = heard.entries_from_transcript("x", AT)
        self.assertIs(e.kind, Kind.RX_EVENT)
        self.assertIn("readings for the operator: none", e.notes)

    def test_ambiguous_flag_wins_over_a_call(self):
        c = Candidate(call="G4X", first_word=0, last_word=3, confidence=0.35, ambiguous=True,
                      alternatives=("G4X", "IG4X"))
        with mock.patch.object(heard, "candidates", return_value=[c]):
            [e] = heard.entries_from_transcript("x", AT)
        self.assertIs(e.kind, Kind.RX_EVENT)
        self.assertIsNone(e.call_raw)

    def test_entries_are_validated(self):
        import datetime
        [e] = heard.entries_from_transcript(CLEAR, AT)
        self.assertIsInstance(e.start_utc, datetime.datetime)
        with self.assertRaises(ValueError):
            heard.entries_from_transcript(CLEAR, "not a time")
        with self.assertRaises(ValueError):
            heard.entries_from_transcript(CLEAR, AT, rx_mhz=-1)

    def test_shape_the_logbook_refuses_stays_unknown(self):
        c = Candidate(call="ABCDEFGHIJK", first_word=0, last_word=3, confidence=0.9,
                      ambiguous=False, alternatives=())
        with mock.patch.object(heard, "candidates", return_value=[c]):
            [e] = heard.entries_from_transcript("x", AT)
        self.assertIs(e.kind, Kind.RX_EVENT)
        self.assertIsNone(e.call_raw)

    def test_long_note_is_cut(self):
        c = Candidate(call=None, first_word=0, last_word=9, confidence=0.1, ambiguous=True,
                      alternatives=tuple(f"X{i}AAA" for i in range(60)))
        with mock.patch.object(heard, "candidates", return_value=[c]):
            [e] = heard.entries_from_transcript("x", AT)
        self.assertLessEqual(len(e.notes), heard.MAX_NOTE)
        self.assertTrue(e.notes.endswith("…"))

    def test_record_into_logbook(self):
        lb = Logbook(":memory:")
        ids = heard.record(lb, CLEAR + " and " + AMBIGUOUS, AT, rx_mhz=145.5, path=Path.DIRECT)
        self.assertEqual(len(ids), 2)
        kinds = sorted(e.kind.value for e in lb.entries())
        self.assertEqual(kinds, ["rx_event", "swl"])
        self.assertEqual(lb.history(ids[0])[0]["by"], "asr")
        self.assertEqual(lb.entries(Kind.QSO), [])
        self.assertEqual(heard.record(lb, "silence", AT), [])
        with self.assertRaises(ValueError):
            heard.record(lb, CLEAR, "not a time")
        self.assertEqual(len(lb.entries()), 2)
        with self.assertRaises(TypeError):
            heard.record(lb, CLEAR, AT, by="operator")      # the author is always asr

    def test_duplicates_are_skipped(self):
        lb = Logbook(":memory:")
        twice = CLEAR + " " + CLEAR
        self.assertEqual(len(heard.record(lb, twice, AT, rx_mhz=145.5)), 1)
        self.assertEqual(heard.record(lb, CLEAR, "2026-12-26T14:00:40Z", rx_mhz=145.5), [])
        self.assertEqual(len(heard.record(lb, CLEAR, "2026-12-26T14:01:00Z", rx_mhz=145.5)), 1)
        self.assertEqual(len(heard.record(lb, CLEAR, AT, rx_mhz=433.5)), 1)        # other band
        self.assertEqual(len(heard.record(lb, CLEAR, AT, rx_mhz=145.5, mode="FM")), 1)  # other mode
        self.assertEqual(len(heard.record(lb, CLEAR, AT, rx_mhz=145.5, skip_duplicates=False)), 1)
        self.assertEqual(heard.record(lb, CLEAR, AT, rx_mhz=145.5, mode="fm"), [])   # mode case
        self.assertEqual(len(lb.entries(Kind.SWL)), 5)

    def test_existing_qso_counts_as_duplicate(self):
        from borg.logbook import Entry
        lb = Logbook(":memory:")
        qid = lb.add(Entry(kind=Kind.QSO_CANDIDATE, start_utc=AT, call_raw="DL1ABC", rx_mhz=145.5,
                           tx_mhz=145.5))
        lb.confirm_qso(qid, "op", "DL0XX", at="2026-12-26T14:05:00Z")
        self.assertEqual(heard.record(lb, CLEAR, AT, rx_mhz=145.5), [])
        self.assertEqual([e.kind for e in lb.entries()], [Kind.QSO])

    def test_rx_events_without_call_are_never_merged(self):
        lb = Logbook(":memory:")
        self.assertEqual(len(heard.record(lb, AMBIGUOUS + " and " + AMBIGUOUS, AT)), 2)
        self.assertEqual(len(heard.record(lb, AMBIGUOUS, AT)), 1)
        self.assertEqual(len(lb.entries(Kind.RX_EVENT)), 3)

    def test_record_refuses_anything_but_swl_or_rx_event(self):
        from borg.logbook import Entry
        lb = Logbook(":memory:")
        for kind in (Kind.QSO_CANDIDATE, Kind.QSO):
            bad = Entry(kind=kind, start_utc=AT, call_raw="DL1ABC", own_call="DL0XX",
                        operator_confirmed_by="op", operator_confirmed_at=AT)
            with mock.patch.object(heard, "entries_from_transcript", return_value=[bad]):
                with self.subTest(kind=kind.value):
                    with self.assertRaises(ValueError):
                        heard.record(lb, "x", AT)
        self.assertEqual(lb.entries(), [])


if __name__ == "__main__":
    unittest.main()
