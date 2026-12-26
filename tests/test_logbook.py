# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Logbook tests (#31). All callsigns are synthetic placeholders (N0CALL, Q0TEST, ...)."""
import os
import pathlib
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
from borg.logbook import Entry, Kind, Logbook, LogbookError, Path, band_for_mhz, normalize_call  # noqa: E402
from borg.logbook import adif  # noqa: E402

T0 = datetime(2026, 12, 27, 18, 30, 0, tzinfo=timezone.utc)
OWN = "N0CALL"


def candidate(**kw):
    base = dict(kind=Kind.QSO_CANDIDATE, call_raw="q0test", start_utc=T0, rx_mhz=438.95,
                tx_mhz=431.35, mode="FM", rst_sent="59", rst_rcvd="57", path=Path.REPEATER,
                repeater_id="REPEATER-TEST")
    base.update(kw)
    return Entry(**base)


class ModelTests(unittest.TestCase):
    def test_normalize_call(self):
        self.assertEqual(normalize_call(" q0 test "), "Q0TEST")
        self.assertEqual(normalize_call("pa/n0call/p"), "PA/N0CALL/P")
        for bad in ("", "ABC", "1234", "N0CALL//P", "N0-CALL", None, "A/B/C/D1"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                normalize_call(bad)

    def test_band(self):
        self.assertEqual(band_for_mhz(438.95), "70cm")
        self.assertEqual(band_for_mhz(145.5), "2m")
        self.assertEqual(band_for_mhz(28.5), "10m")
        self.assertIsNone(band_for_mhz(100.0))
        self.assertIsNone(band_for_mhz(None))

    def test_utc_required(self):
        with self.assertRaises(ValueError):
            candidate(start_utc=datetime(2026, 12, 27, 18, 30)).validated()
        e = candidate(start_utc="2026-12-27T19:30:00+01:00").validated()
        self.assertEqual(e.start_utc, T0)

    def test_heard_is_never_a_qso(self):
        with self.assertRaises(ValueError):
            candidate(kind=Kind.QSO, own_call=OWN).validated()  # no operator confirmation
        with self.assertRaises(ValueError):
            candidate(kind=Kind.QSO, operator_confirmed_by="op", operator_confirmed_at=T0).validated()
        for k in (Kind.RX_EVENT, Kind.SWL, Kind.QSO_CANDIDATE):
            with self.subTest(kind=k), self.assertRaises(ValueError):
                candidate(kind=k, operator_confirmed_by="op", operator_confirmed_at=T0).validated()

    def test_qsl_only_on_qso(self):
        with self.assertRaises(ValueError):
            candidate(qsl_rcvd=True).validated()

    def test_rx_event_may_be_anonymous(self):
        Entry(kind=Kind.RX_EVENT, start_utc=T0, rx_mhz=438.95).validated()
        with self.assertRaises(ValueError):
            Entry(kind=Kind.SWL, start_utc=T0).validated()

    def test_end_before_start_and_confidence(self):
        with self.assertRaises(ValueError):
            candidate(end_utc=T0 - timedelta(minutes=1)).validated()
        with self.assertRaises(ValueError):
            candidate(confidence=1.5).validated()


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.lb = Logbook()

    def tearDown(self):
        self.lb.close()

    def test_add_get_and_kinds_separate(self):
        a = self.lb.add(candidate())
        self.lb.add(Entry(kind=Kind.SWL, call_raw="Q1TEST", start_utc=T0, rx_mhz=438.95))
        self.lb.add(Entry(kind=Kind.RX_EVENT, start_utc=T0, rx_mhz=438.95, notes="carrier only"))
        self.assertEqual(self.lb.get(a).call, "Q0TEST")
        self.assertEqual(len(self.lb.entries(Kind.QSO)), 0)
        self.assertEqual(len(self.lb.entries(Kind.QSO_CANDIDATE)), 1)
        self.assertEqual(len(self.lb.entries()), 3)

    def test_confirm_is_the_only_promotion(self):
        a = self.lb.add(candidate())
        with self.assertRaises(ValueError):
            self.lb.correct(a, by="op", reason="try", kind=Kind.QSO)  # no confirmation fields
        q = self.lb.confirm_qso(a, operator="op", own_call=OWN, at=T0 + timedelta(minutes=5))
        self.assertIs(q.kind, Kind.QSO)
        self.assertEqual(len(self.lb.entries(Kind.QSO)), 1)
        with self.assertRaises(LogbookError):
            self.lb.confirm_qso(a, operator="op", own_call=OWN)  # already a QSO
        s = self.lb.add(Entry(kind=Kind.SWL, call_raw="Q1TEST", start_utc=T0))
        with self.assertRaises(LogbookError):
            self.lb.confirm_qso(s, operator="op", own_call=OWN)  # SWL cannot become a QSO

    def test_corrections_keep_history(self):
        a = self.lb.add(candidate())
        self.lb.correct(a, by="op", reason="misheard", call_raw="Q0TEXT")
        self.assertEqual(self.lb.get(a).call, "Q0TEXT")
        h = self.lb.history(a)
        self.assertEqual([r["reason"] for r in h], ["created", "misheard"])
        self.assertIn("q0test", h[1]["before"])
        with self.assertRaises(LogbookError):
            self.lb.correct(a, by="", reason="x", mode="AM")
        with self.assertRaises(LogbookError):
            self.lb.correct(a, by="op", reason="x", id="other")

    def test_duplicate_detection(self):
        self.lb.add(candidate())
        self.assertIsNotNone(self.lb.find_duplicate(candidate(start_utc=T0 + timedelta(seconds=40))))
        self.assertIsNone(self.lb.find_duplicate(candidate(start_utc=T0 + timedelta(minutes=2))))
        self.assertIsNone(self.lb.find_duplicate(candidate(mode="SSB")))

    def test_persistence_migration_and_backup(self):
        with tempfile.TemporaryDirectory() as d:
            db, bak = os.path.join(d, "log.sqlite"), os.path.join(d, "bak.sqlite")
            lb = Logbook(db)
            a = lb.add(candidate())
            lb.backup(bak)
            lb.close()
            for path in (db, bak):
                lb = Logbook(path)
                self.assertEqual(lb.get(a).call, "Q0TEST")
                lb.close()
            import sqlite3
            c = sqlite3.connect(db)
            c.execute("PRAGMA user_version = 99")
            c.commit()
            c.close()
            with self.assertRaises(LogbookError):
                Logbook(db)


class AdifTests(unittest.TestCase):
    def setUp(self):
        self.lb = Logbook()
        a = self.lb.add(candidate())
        self.lb.confirm_qso(a, operator="op", own_call=OWN, at=T0)
        self.lb.add(candidate(call_raw="Q2TEST", start_utc=T0 + timedelta(minutes=10)))  # unconfirmed
        self.lb.add(Entry(kind=Kind.SWL, call_raw="Q1TEST", start_utc=T0 + timedelta(minutes=20),
                          rx_mhz=438.95, mode="FM"))
        self.lb.add(Entry(kind=Kind.RX_EVENT, start_utc=T0, rx_mhz=438.95))

    def tearDown(self):
        self.lb.close()

    def test_export_only_confirmed_qsos_and_swl(self):
        text = adif.export(self.lb.entries())
        recs = adif.parse(text)
        self.assertEqual(sorted(r["CALL"] for r in recs), ["Q0TEST", "Q1TEST"])
        self.assertNotIn("Q2TEST", text)
        q = next(r for r in recs if r["CALL"] == "Q0TEST")
        self.assertEqual((q["QSO_DATE"], q["TIME_ON"], q["BAND"], q["MODE"]), ("20261227", "183000", "70cm", "FM"))
        self.assertEqual((q["FREQ"], q["FREQ_RX"]), ("431.350000", "438.950000"))
        self.assertEqual(q["STATION_CALLSIGN"], OWN)
        s = next(r for r in recs if r["CALL"] == "Q1TEST")
        self.assertEqual(s["SWL"], "Y")

    def test_roundtrip_import_makes_candidates_and_dedups(self):
        text = adif.export(self.lb.entries())
        other = Logbook()
        self.assertEqual(adif.import_into(other, text), {"added": 2, "duplicates": 0})
        self.assertEqual(len(other.entries(Kind.QSO)), 0)  # imported != confirmed here
        self.assertEqual(len(other.entries(Kind.QSO_CANDIDATE)), 1)
        self.assertEqual(len(other.entries(Kind.SWL)), 1)
        self.assertEqual(adif.import_into(other, text), {"added": 0, "duplicates": 2})
        cand = other.entries(Kind.QSO_CANDIDATE)[0]
        other.confirm_qso(cand.id, operator="op", own_call=OWN, at=T0)
        self.assertEqual(adif.parse(adif.export(other.entries())), adif.parse(text))
        other.close()

    def test_unknown_fields_preserved(self):
        text = ("hdr <ADIF_VER:5>3.1.4 <EOH>\n<CALL:6>Q3TEST <QSO_DATE:8>20261227 <TIME_ON:4>1900 "
                "<BAND:4>70cm <MODE:2>FM <MY_GRIDSQUARE:4>AA00 <QSL_RCVD:1>Y <EOR>\n")
        lb = Logbook()
        adif.import_into(lb, text)
        e = lb.entries()[0]
        self.assertIs(e.kind, Kind.QSO_CANDIDATE)
        self.assertEqual(e.extra, {"BAND": "70cm", "MY_GRIDSQUARE": "AA00", "QSL_RCVD": "Y"})
        self.assertFalse(e.qsl_rcvd)  # a foreign QSL flag does not confirm anything here
        lb.close()

    def test_parse_errors(self):
        for bad in ("<CALL:6>Q0TEST", "<CALL>Q0TEST <EOR>", "<CALL:10>Q0TEST<EOR>", "no header"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                adif.parse(bad)
        self.assertEqual(adif.parse("<call:6:s>Q0TEST <eor>"), [{"CALL": "Q0TEST"}])

    def test_non_ascii_rejected_on_export(self):
        lb = Logbook()
        a = lb.add(candidate(extra={"COMMENT": "Grüße"}))
        lb.confirm_qso(a, operator="op", own_call=OWN, at=T0)
        with self.assertRaises(ValueError):
            adif.export(lb.entries())
        lb.close()


if __name__ == "__main__":
    unittest.main()
