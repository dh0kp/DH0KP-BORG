# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""ADIF round trip against foreign-style exports (#46 PoC 2, #31).

The fixtures in tests/fixtures/adif/ are synthetic, written for these tests from
the ADIF specification; they were not exported by any program and contain only
Q test callsigns.
"""
import pathlib
import sys
import unittest
from datetime import datetime, timezone

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg.logbook import Kind, Logbook, adif  # noqa: E402

FIX = ROOT / "tests" / "fixtures" / "adif"
AT = datetime(2027, 4, 1, tzinfo=timezone.utc)
QSL_FIELDS = {"QSL_RCVD", "LOTW_QSL_RCVD", "EQSL_QSL_RCVD"}


def load(name):
    lb = Logbook()
    stats = adif.import_into(lb, (FIX / name).read_text())
    return lb, stats


def confirm_all(lb):
    for e in lb.entries(Kind.QSO_CANDIDATE):
        lb.confirm_qso(e.id, operator="u-station-op", own_call=e.own_call or "Q0TEST", at=AT)


def core(e):
    return (e.kind.value, e.call, e.start_utc, e.end_utc, e.band, (e.mode or "").upper(),
            e.rx_mhz, e.tx_mhz, e.rst_sent, e.rst_rcvd, e.path.value, e.own_call,
            {k: v for k, v in e.extra.items() if k not in QSL_FIELDS})


class InteropTests(unittest.TestCase):
    def tearDown(self):
        for lb in getattr(self, "_lbs", []):
            lb.close()

    def lb(self, name):
        lb, stats = load(name)
        self._lbs = getattr(self, "_lbs", []) + [lb]
        return lb, stats

    def test_fixtures_are_ascii_and_synthetic(self):
        files = sorted(FIX.glob("*.adi"))
        self.assertEqual(len(files), 3)
        for p in files:
            raw = p.read_bytes()
            self.assertTrue(raw.isascii())
            calls = [r["CALL"] for r in adif.parse(raw.decode())]
            self.assertTrue(all(c.upper().startswith("Q") for c in calls), calls)

    def test_variant_a_typed_lowercase_crlf(self):
        lb, stats = self.lb("variant-a-typed-crlf.adi")
        self.assertEqual(stats, {"added": 2, "duplicates": 0})
        e1, e2 = lb.entries()
        self.assertEqual((e1.call, e1.band, e1.mode, e1.tx_mhz), ("Q1TEST", "2m", "FM", 145.5))
        self.assertEqual(e1.start_utc, datetime(2027, 3, 1, 12, 1, tzinfo=timezone.utc))
        self.assertEqual(e2.start_utc.second, 30)
        self.assertEqual(e2.extra["SUBMODE"], "LSB")
        self.assertEqual(e2.extra["APP_OTHERLOG_QSOID"], "1234")
        self.assertNotIn("BAND", e1.extra)   # consistent BAND is consumed, not duplicated

    def test_variant_b_band_only_and_portable_call(self):
        lb, _ = self.lb("variant-b-multiline-band-only.adi")
        e1, e2 = lb.entries()
        self.assertEqual(e1.call, "Q3TEST/P")
        self.assertIsNone(e1.tx_mhz)
        self.assertEqual(e1.band, "70cm")         # from BAND, the only band information
        self.assertEqual(e1.extra["BAND"], "70cm")
        self.assertEqual(e1.end_utc, datetime(2027, 3, 2, 9, 5, tzinfo=timezone.utc))
        self.assertEqual(e1.own_call, "Q0TEST")
        self.assertEqual(e2.extra["PROP_MODE"], "ES")

    def test_variant_c_swl_repeater(self):
        lb, _ = self.lb("variant-c-swl-repeater.adi")
        (e,) = lb.entries()
        self.assertIs(e.kind, Kind.SWL)
        self.assertEqual((e.rx_mhz, e.tx_mhz, e.band), (438.95, None, "70cm"))
        self.assertEqual(e.path.value, "repeater")

    def test_import_never_confirms(self):
        for name in ("variant-a-typed-crlf.adi", "variant-b-multiline-band-only.adi"):
            lb, _ = self.lb(name)
            self.assertTrue(all(e.kind is Kind.QSO_CANDIDATE for e in lb.entries()))
            self.assertFalse(any(e.qsl_rcvd for e in lb.entries()))  # foreign QSL_RCVD=Y

    def test_round_trip_is_stable(self):
        for p in sorted(FIX.glob("*.adi")):
            with self.subTest(fixture=p.name):
                lb, _ = self.lb(p.name)
                confirm_all(lb)
                text = adif.export(lb.entries())
                lb2 = Logbook()
                self._lbs.append(lb2)
                adif.import_into(lb2, text)
                confirm_all(lb2)
                self.assertEqual([core(e) for e in lb.entries()],
                                 [core(e) for e in lb2.entries()])
                # a second export of the re-import is byte-identical to the first
                self.assertEqual(adif.export(lb2.entries()), text)

    def test_foreign_qsl_claims_not_reexported(self):
        lb, _ = self.lb("variant-a-typed-crlf.adi")
        confirm_all(lb)
        text = adif.export(lb.entries())
        self.assertNotIn("LOTW_QSL_RCVD", text)
        self.assertNotIn("<QSL_RCVD:1>Y", text)

    def test_band_contradicting_frequency_rejects_whole_import(self):
        good = (FIX / "variant-a-typed-crlf.adi").read_text()
        bad = good.replace("<band:3>40m", "<band:3>20m")
        lb = Logbook()
        self._lbs = getattr(self, "_lbs", []) + [lb]
        with self.assertRaises(ValueError) as cm:
            adif.import_into(lb, bad)
        self.assertIn("does not match", str(cm.exception))
        self.assertEqual(lb.entries(), [])     # atomic: nothing written

    def test_band_case_insensitive(self):
        text = (FIX / "variant-a-typed-crlf.adi").read_text().replace("<band:3>2m", "<band:3>2M")
        lb = Logbook()
        self._lbs = getattr(self, "_lbs", []) + [lb]
        self.assertEqual(adif.import_into(lb, text)["added"], 2)

    def test_wrong_length_is_not_silently_accepted(self):
        text = (FIX / "variant-b-multiline-band-only.adi").read_text().replace(
            "<CALL:8>Q3TEST/P", "<CALL:7>Q3TEST/P")
        with self.assertRaises(ValueError):
            adif.import_into(Logbook(), text)


if __name__ == "__main__":
    unittest.main()
