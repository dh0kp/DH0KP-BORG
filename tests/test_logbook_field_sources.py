# SPDX-FileCopyrightText: 2027 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Source and confidence per field (#31, Entry.field_sources). Synthetic data only."""
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from borg.logbook import Entry, Kind, Logbook, heard  # noqa: E402
from borg.logbook.model import SOURCED_FIELDS, field_source  # noqa: E402
from borg.logbook.store import LogbookError, verify  # noqa: E402

AT = "2027-01-02T10:00:00Z"


def swl(**kw):
    return Entry(kind=Kind.SWL, start_utc=AT, call_raw="Q3TEST", rx_mhz=438.95, mode="FM",
                 source="asr", confidence=0.6, **kw)


class Model(unittest.TestCase):
    def test_inherits_entry_source(self):
        e = swl().validated()
        self.assertEqual(field_source(e, "rx_mhz"),
                         {"source": "asr", "confidence": 0.6, "per_field": False})

    def test_own_entry_wins(self):
        e = swl(field_sources={"rx_mhz": {"source": "manual", "confidence": None}}).validated()
        self.assertEqual(field_source(e, "rx_mhz"),
                         {"source": "manual", "confidence": None, "per_field": True})
        self.assertEqual(field_source(e, "call_raw")["source"], "asr")

    def test_bad_sources_refused(self):
        bad = [
            {"notes": {"source": "manual"}},              # not a sourced field
            {"rx_mhz": "manual"},
            {"rx_mhz": {"source": ""}},
            {"rx_mhz": {"source": "x" * 33}},
            {"rx_mhz": {"source": "man\tual"}},
            {"rx_mhz": {"source": "hand", "confidence": 1.5}},
            {"rx_mhz": {"source": "hand", "confidence": True}},
            {"rx_mhz": {"source": "hand", "extra": 1}},
            ["rx_mhz"],
        ]
        for fs in bad:
            with self.subTest(fs=fs), self.assertRaises(ValueError):
                swl(field_sources=fs).validated()
        with self.assertRaises(ValueError):
            field_source(swl().validated(), "notes")

    def test_sourced_fields_are_entry_fields(self):
        self.assertTrue(SOURCED_FIELDS <= set(Entry.__dataclass_fields__))


class Store(unittest.TestCase):
    def setUp(self):
        self.lb = Logbook()
        self.addCleanup(self.lb.close)

    def test_correction_marks_changed_fields_manual(self):
        eid = self.lb.add(swl())
        e = self.lb.correct(eid, by="op", reason="typo", rx_mhz=438.9, mode="FM")
        self.assertEqual(field_source(e, "rx_mhz")["source"], "manual")
        self.assertFalse(field_source(e, "mode")["per_field"])      # unchanged value
        self.assertEqual(field_source(e, "call_raw")["source"], "asr")
        self.assertEqual(e.source, "asr")                            # origin stays a fact

    def test_field_sources_not_set_by_hand(self):
        eid = self.lb.add(swl())
        with self.assertRaises(LogbookError):
            self.lb.correct(eid, by="op", reason="x",
                            field_sources={"call_raw": {"source": "manual", "confidence": None}})

    def test_persisted_and_verified(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(pathlib.Path(tmp) / "log.sqlite")
            lb = Logbook(path)
            eid = lb.add(swl(field_sources={"mode": {"source": "manual", "confidence": None}}))
            lb.close()
            self.assertEqual(verify(path), 1)
            lb = Logbook(path)
            try:
                e = next(x for x in lb.entries() if x.id == eid)
            finally:
                lb.close()
            self.assertEqual(e.field_sources, {"mode": {"source": "manual", "confidence": None}})


class Heard(unittest.TestCase):
    def test_call_from_asr_frequency_and_mode_from_caller(self):
        [e] = heard.entries_from_transcript("CQ de delta lima one alpha bravo charlie", AT,
                                            rx_mhz=145.5, mode="FM")
        self.assertEqual(field_source(e, "call_raw"),
                         {"source": "asr", "confidence": 1.0, "per_field": False})
        self.assertEqual(field_source(e, "rx_mhz")["source"], "manual")
        self.assertEqual(field_source(e, "mode")["source"], "manual")

    def test_nothing_given_nothing_marked(self):
        [e] = heard.entries_from_transcript("CQ de delta lima one alpha bravo charlie", AT)
        self.assertEqual(e.field_sources, {})


if __name__ == "__main__":
    unittest.main()
