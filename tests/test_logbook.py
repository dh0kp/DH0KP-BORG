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
        with self.assertRaises(LogbookError):
            self.lb.correct(a, by="op", reason="try", kind=Kind.QSO)
        q = self.lb.confirm_qso(a, operator="op", own_call=OWN, at=T0 + timedelta(minutes=5))
        self.assertIs(q.kind, Kind.QSO)
        self.assertEqual(len(self.lb.entries(Kind.QSO)), 1)
        with self.assertRaises(LogbookError):
            self.lb.confirm_qso(a, operator="op", own_call=OWN)  # already a QSO
        s = self.lb.add(Entry(kind=Kind.SWL, call_raw="Q1TEST", start_utc=T0))
        with self.assertRaises(LogbookError):
            self.lb.confirm_qso(s, operator="op", own_call=OWN)  # SWL cannot become a QSO

    def test_no_qso_without_confirm_qso(self):
        """Review #34: add() and correct() must not create a QSO by other means."""
        full = dict(kind=Kind.QSO, own_call=OWN, operator_confirmed_by="op", operator_confirmed_at=T0)
        with self.assertRaises(LogbookError):
            self.lb.add(candidate(**full))
        with self.assertRaises(LogbookError):
            self.lb.add_many([candidate(**full)], by="x", reason="x")
        swl = self.lb.add(Entry(kind=Kind.SWL, call_raw="Q1TEST", start_utc=T0))
        rx = self.lb.add(Entry(kind=Kind.RX_EVENT, start_utc=T0))
        for eid in (swl, rx):
            with self.subTest(eid=eid), self.assertRaises(LogbookError):
                self.lb.correct(eid, by="op", reason="x", **full)
        a = self.lb.add(candidate())
        for k, v in (("operator_confirmed_by", "op"), ("operator_confirmed_at", T0), ("kind", Kind.SWL)):
            with self.subTest(field=k), self.assertRaises(LogbookError):
                self.lb.correct(a, by="op", reason="x", **{k: v})
        with self.assertRaises(LogbookError):
            self.lb.confirm_qso(a, operator=" ", own_call=OWN)
        self.assertEqual(self.lb.entries(Kind.QSO), [])

    def test_add_many_is_atomic(self):
        good, bad = candidate(), candidate(call_raw="Q5TEST", kind=Kind.QSO, own_call=OWN,
                                           operator_confirmed_by="op", operator_confirmed_at=T0)
        with self.assertRaises(LogbookError):
            self.lb.add_many([good, bad], by="x", reason="x")
        self.assertEqual(self.lb.entries(), [])

    def test_own_call_normalized(self):
        a = self.lb.add(candidate())
        self.assertEqual(self.lb.confirm_qso(a, operator="op", own_call=" n0call ", at=T0).own_call, OWN)

    def test_failed_migration_rolls_back(self):
        from borg.logbook import store
        with tempfile.TemporaryDirectory() as d:
            db = os.path.join(d, "log.sqlite")
            orig = store._MIGRATIONS[1]
            store._MIGRATIONS[1] = orig + "; CREATE TABLE broken (;"
            try:
                with self.assertRaises(Exception):
                    Logbook(db)
            finally:
                store._MIGRATIONS[1] = orig
            lb = Logbook(db)  # retry must work: nothing half-applied
            self.assertEqual(lb.entries(), [])
            lb.close()

    def test_confirmed_core_fields_need_retract(self):
        a = self.lb.add(candidate())
        self.lb.confirm_qso(a, operator="op", own_call=OWN, at=T0)
        with self.assertRaises(LogbookError):
            self.lb.correct(a, by="op", reason="x", call_raw="Q0TEXT")
        self.lb.correct(a, by="op", reason="typo in note", notes="ok")  # non-core field
        e = self.lb.retract_qso(a, operator="op", reason="misheard")
        self.assertIs(e.kind, Kind.QSO_CANDIDATE)
        self.assertIsNone(e.operator_confirmed_by)
        self.lb.correct(a, by="op", reason="misheard", call_raw="Q0TEXT")
        self.assertIs(self.lb.confirm_qso(a, operator="op", own_call=OWN, at=T0).kind, Kind.QSO)
        with self.assertRaises(LogbookError):
            self.lb.retract_qso(self.lb.add(candidate(call_raw="Q8TEST")), operator="op", reason="x")

    def test_invalid_values(self):
        for v in (float("nan"), float("inf"), -1.0, 0.0, True):
            with self.subTest(v=v), self.assertRaises(ValueError):
                candidate(rx_mhz=v).validated()
        with self.assertRaises(ValueError):
            Entry(kind=Kind.SWL, call_raw="Q1TEST", start_utc=T0, tx_mhz=145.5).validated()
        a = self.lb.add(candidate())
        with self.assertRaises(ValueError):
            self.lb.confirm_qso(a, operator="op", own_call=OWN, at=T0 - timedelta(minutes=1))

    def test_correct_unknown_field_and_bad_confidence(self):
        a = self.lb.add(candidate())
        with self.assertRaises(LogbookError):
            self.lb.correct(a, by="op", reason="x", colour="red")
        for bad in ("high", True, [0.5]):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                candidate(confidence=bad).validated()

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
                "<BAND:4>70cm <MODE:2>FM <MY_RIG:4>TEST <MY_GRIDSQUARE:4>AA00 <QSL_RCVD:1>Y <EOR>\n")
        lb = Logbook()
        adif.import_into(lb, text)
        e = lb.entries()[0]
        self.assertIs(e.kind, Kind.QSO_CANDIDATE)
        self.assertEqual(e.extra, {"BAND": "70cm", "QSL_RCVD": "Y"})
        self.assertEqual(e.own_locator, "AA00")  # MY_GRIDSQUARE is mapped (#31)
        self.assertEqual(e.my_rig, "TEST")       # MY_RIG is mapped (#31)
        self.assertFalse(e.qsl_rcvd)  # a foreign QSL flag does not confirm anything here
        lb.close()

    def test_path_exported_and_reimported(self):
        text = adif.export(self.lb.entries())
        q = next(r for r in adif.parse(text) if r["CALL"] == "Q0TEST")
        self.assertEqual((q["PROP_MODE"], q["APP_BORG_PATH"], q["APP_BORG_REPEATER_ID"]),
                         ("RPT", "repeater", "REPEATER-TEST"))
        lb = Logbook()
        a = lb.add(candidate(call_raw="Q6TEST", path=Path.NETWORK_LINKED, repeater_id=None))
        lb.confirm_qso(a, operator="op", own_call=OWN, at=T0)
        r = adif.parse(adif.export(lb.entries()))[0]
        self.assertEqual((r["PROP_MODE"], r["APP_BORG_PATH"]), ("INTERNET", "network-linked"))
        other = Logbook()
        adif.import_into(other, adif.export(lb.entries()))
        self.assertIs(other.entries()[0].path, Path.NETWORK_LINKED)
        foreign = "<CALL:6>Q7TEST <QSO_DATE:8>20261227 <TIME_ON:4>1900 <PROP_MODE:8>INTERNET <EOR>"
        adif.import_into(other, foreign)
        self.assertIs(next(e for e in other.entries() if e.call == "Q7TEST").path, Path.NETWORK_LINKED)
        for x in (lb, other):
            x.close()

    def test_band_only_records_not_deduplicated_across_bands(self):
        text = ("<CALL:6>Q3TEST <QSO_DATE:8>20261227 <TIME_ON:4>1900 <BAND:2>2m <MODE:2>FM <EOR>"
                "<CALL:6>Q3TEST <QSO_DATE:8>20261227 <TIME_ON:4>1900 <BAND:4>70cm <MODE:2>FM <EOR>"
                "<CALL:6>Q3TEST <QSO_DATE:8>20261227 <TIME_ON:4>1900 <BAND:4>70CM <MODE:2>FM <EOR>")
        lb = Logbook()
        self.assertEqual(adif.import_into(lb, text), {"added": 2, "duplicates": 1})
        lb.close()

    def test_band_is_tx_band(self):
        e = candidate(rx_mhz=438.95, tx_mhz=145.5)  # crossband
        self.assertEqual(e.band, "2m")

    def test_swl_freq_rx_kept(self):
        lb = Logbook()
        adif.import_into(lb, "<CALL:6>Q4TEST <QSO_DATE:8>20261227 <TIME_ON:4>1900 <SWL:1>Y "
                             "<FREQ_RX:7>438.950 <EOR>")
        e = lb.entries()[0]
        self.assertEqual((e.kind, e.rx_mhz, e.band), (Kind.SWL, 438.95, "70cm"))
        lb.close()

    def test_foreign_qsl_claims_not_reexported(self):
        text = ("<CALL:6>Q3TEST <QSO_DATE:8>20261227 <TIME_ON:4>1900 <FREQ:7>431.350 <MODE:2>FM "
                "<QSL_RCVD:1>Y <LOTW_QSL_RCVD:1>Y <EQSL_QSL_RCVD:1>Y <EOR>")
        lb = Logbook()
        adif.import_into(lb, text)
        e = lb.entries()[0]
        self.assertIn("LOTW_QSL_RCVD", e.extra)  # kept in the database
        lb.confirm_qso(e.id, operator="op", own_call=OWN, at=T0 + timedelta(hours=1))
        r = adif.parse(adif.export(lb.entries()))[0]
        self.assertEqual(r["QSL_RCVD"], "N")
        self.assertNotIn("LOTW_QSL_RCVD", r)
        self.assertNotIn("EQSL_QSL_RCVD", r)
        lb.close()

    def test_import_is_atomic(self):
        text = ("<CALL:6>Q3TEST <QSO_DATE:8>20261227 <TIME_ON:4>1900 <MODE:2>FM <EOR>"
                "<CALL:6>Q4TEST <QSO_DATE:8>20261299 <TIME_ON:4>1900 <MODE:2>FM <EOR>")
        lb = Logbook()
        with self.assertRaises(ValueError):
            adif.import_into(lb, text)
        self.assertEqual(lb.entries(), [])
        with self.assertRaises(ValueError):
            adif.import_into(lb, "<CALL:6>Q3TEST <QSO_DATE:8>20261227 <FREQ:3>abc <EOR>")
        self.assertEqual(lb.entries(), [])
        lb.close()

    def test_non_ascii_import_and_bad_field_names_rejected(self):
        with self.assertRaises(ValueError):
            adif.parse("<CALL:6>Q3TEST <COMMENT:5>Grüße <EOR>")
        lb = Logbook()
        a = lb.add(candidate(extra={"bad name": "x"}))
        lb.confirm_qso(a, operator="op", own_call=OWN, at=T0)
        with self.assertRaises(ValueError):
            adif.export(lb.entries())
        lb.close()

    def test_conflicting_path_signals_most_conservative_wins(self):
        base = "<CALL:6>Q3TEST <QSO_DATE:8>20261227 <TIME_ON:4>1900 <MODE:2>FM "
        cases = (("<APP_BORG_PATH:6>direct <PROP_MODE:8>INTERNET", Path.NETWORK_LINKED, "INTERNET"),
                 ("<APP_BORG_PATH:6>bogus! <PROP_MODE:8>INTERNET", Path.NETWORK_LINKED, "INTERNET"),
                 ("<APP_BORG_PATH:8>repeater <PROP_MODE:3>ECH", Path.NETWORK_LINKED, "ECH"),
                 ("<PROP_MODE:3>IRL", Path.NETWORK_LINKED, "IRL"),
                 ("<PROP_MODE:3>RPT", Path.REPEATER, "RPT"),
                 ("<PROP_MODE:3>SAT", Path.UNKNOWN, "SAT"),
                 ("<APP_BORG_PATH:6>direct", Path.DIRECT, None))
        for extra, path, pm in cases:
            with self.subTest(extra=extra):
                lb = Logbook()
                adif.import_into(lb, base + extra + " <EOR>")
                e = lb.entries()[0]
                self.assertIs(e.path, path)
                lb.confirm_qso(e.id, operator="op", own_call=OWN, at=T0 + timedelta(hours=1))
                r = adif.parse(adif.export(lb.entries()))[0]
                self.assertEqual(r.get("PROP_MODE"), pm)  # original value kept (ECH, IRL, SAT)
                self.assertEqual(r["APP_BORG_PATH"], path.value)
                lb.close()

    def test_qsl_routing_fields_kept_award_credit_dropped(self):
        text = ("<CALL:6>Q3TEST <QSO_DATE:8>20261227 <TIME_ON:4>1900 <MODE:2>FM <QSL_VIA:6>Q9TEST "
                "<QSLMSG:2>hi <CREDIT_GRANTED:4>DXCC <EOR>")
        lb = Logbook()
        adif.import_into(lb, text)
        e = lb.entries()[0]
        lb.confirm_qso(e.id, operator="op", own_call=OWN, at=T0 + timedelta(hours=1))
        r = adif.parse(adif.export(lb.entries()))[0]
        self.assertEqual((r.get("QSL_VIA"), r.get("QSLMSG")), ("Q9TEST", "hi"))
        self.assertNotIn("CREDIT_GRANTED", r)
        lb.close()

    def test_reserved_field_names_rejected(self):
        for name in ("EOR", "EOH"):
            lb = Logbook()
            a = lb.add(candidate(extra={name: "x"}))
            lb.confirm_qso(a, operator="op", own_call=OWN, at=T0)
            with self.subTest(name=name), self.assertRaises(ValueError):
                adif.export(lb.entries())
            lb.close()

    def test_hf_bands_not_deduplicated_across_bands(self):
        self.assertEqual((band_for_mhz(14.2), band_for_mhz(7.1), band_for_mhz(1296.0)),
                         ("20m", "40m", "23cm"))
        text = ("<CALL:6>Q3TEST <QSO_DATE:8>20261227 <TIME_ON:4>1900 <FREQ:4>14.2 <MODE:3>SSB <EOR>"
                "<CALL:6>Q3TEST <QSO_DATE:8>20261227 <TIME_ON:4>1900 <FREQ:3>7.1 <MODE:3>SSB <EOR>")
        lb = Logbook()
        self.assertEqual(adif.import_into(lb, text), {"added": 2, "duplicates": 0})
        lb.close()

    def test_extra_cannot_override_core_fields_on_export(self):
        """Review #34: `extra` must not bypass the core-field lock of a confirmed QSO."""
        lb = Logbook()
        a = lb.add(candidate(tx_mhz=None, rx_mhz=None, extra={"BAND": "70cm"}))
        lb.confirm_qso(a, operator="op", own_call=OWN, at=T0)
        for bad in ({"BAND": "20m"}, {"BAND": "70cm", "FREQ": "14.2"}, {"BAND": "70cm", "SWL": "Y"},
                    {"BAND": "70cm", "band_rx": "2m"}, {}):
            with self.subTest(extra=bad), self.assertRaises(LogbookError):
                lb.correct(a, by="op", reason="x", extra=bad)
        lb.correct(a, by="op", reason="x", extra={"BAND": "70cm", "COMMENT": "ok"})  # non-core ok
        r = adif.parse(adif.export(lb.entries()))[0]
        self.assertEqual((r["BAND"], r["COMMENT"]), ("70cm", "ok"))
        # export side: even if core fields sit in extra (e.g. legacy data), they are not written
        b = lb.add(candidate(call_raw="Q4TEST", extra={"FREQ": "14.2", "SWL": "Y", "CALL": "Q9TEST"}))
        lb.confirm_qso(b, operator="op", own_call=OWN, at=T0)
        r = next(x for x in adif.parse(adif.export(lb.entries())) if x["CALL"] == "Q4TEST")
        self.assertEqual(r["FREQ"], "431.350000")
        self.assertNotIn("SWL", r)
        lb.close()

    def test_submode_operator_band_rx_roundtrip_and_locked(self):
        """Review #36: fields without an attribute are exported from extra, and locked on a QSO."""
        text = ("<CALL:6>Q3TEST <QSO_DATE:8>20261227 <TIME_ON:4>1900 <FREQ:5>14.08 <FREQ_RX:5>14.08 "
                "<BAND_RX:3>20m <MODE:4>MFSK <SUBMODE:3>FT4 <OPERATOR:6>Q1TEST <EOR>")
        lb = Logbook()
        adif.import_into(lb, text)
        e = lb.entries()[0]
        lb.confirm_qso(e.id, operator="op", own_call=OWN, at=T0 + timedelta(hours=1))
        r = adif.parse(adif.export(lb.entries()))[0]
        self.assertEqual((r["SUBMODE"], r["OPERATOR"], r["BAND_RX"], r["MODE"]),
                         ("FT4", "Q1TEST", "20m", "MFSK"))
        for change in ({"SUBMODE": "FT8"}, {"OPERATOR": "Q2TEST"}, {"BAND_RX": "40m"}):
            with self.subTest(change=change), self.assertRaises(LogbookError):
                lb.correct(e.id, by="op", reason="x", extra=dict(e.extra, **change))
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
