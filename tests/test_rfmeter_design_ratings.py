# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""BORG RF METER design ratings for the HF and UHF modules (#191, stage A).

The files hold design assumptions (DA) from docs/RF_METER_DESIGN.md, never measured
values. These tests check form, band edges and arithmetic with synthetic readings only.
"""
import json
import math
import sys
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from borg.logbook.model import _BANDS  # noqa: E402
from borg.rfmeter import metrics as M  # noqa: E402
from borg.rfmeter import rated as Q  # noqa: E402
from borg.rfmeter import ratings as R  # noqa: E402

HW = ROOT / "hardware/rfmeter"
FILES = {
    "hf": (HW / "hf-module.rating.design.json",
           ["160m", "80m", "60m", "40m", "30m", "20m", "17m", "15m", "12m", "10m"]),
    "uhf": (HW / "uhf-module.rating.design.json", ["70cm"]),
}
MODULE_RANGE_MHZ = {"hf": (1.8, 30.0), "uhf": (200.0, 500.0)}
ADIF = {b: (lo, hi) for b, lo, hi in _BANDS}
# Design assumptions of docs/RF_METER_DESIGN.md (DA, not measured).
COUPLING_DB = 30.0            # HF flat; coupled line 30 dB at the reference frequency
UHF_REF_HZ = 435e6
PAD_DB = 10.0
WINDOW_DBM = (-60.0, 0.0)     # detector window
DESIGN_W = (0.1, 10.0)        # design power range
TODAY = date(2026, 12, 31)


def coupling_db(module, f_hz):
    if module == "hf":
        return COUPLING_DB
    return COUPLING_DB - 20.0 * math.log10(f_hz / UHF_REF_HZ)


def detector_dbm(module, f_hz, w):
    return 10.0 * math.log10(w * 1000.0) - coupling_db(module, f_hz) - PAD_DB


def cal(freq_hz):
    # synthetic record that covers the frequency, so the measurement itself is valid
    return {"id": "sim", "valid_until": "2027-12-31", "f_min_hz": freq_hz * 0.9,
            "f_max_hz": freq_hz * 1.1, "p_min_w": 0.1, "p_max_w": 15.0,
            "directivity_db": 30.0, "floor_w": 0.001}


def reading(module, freq_hz, fwd, rev=None, mode="CW", temp_c=20.0, duty=0.5, env=None):
    rev = fwd / 9 if rev is None else rev      # SWR 2, inside the calibrated range
    return Q.measure_rated(fwd, rev, freq_hz=freq_hz, cal=cal(freq_hz), today=TODAY,
                           saturated=False, rating=R.load(FILES[module][0]), mode=mode,
                           temp_c=temp_c, duty=duty, env=env)


class FileTests(unittest.TestCase):
    def test_files_validate_and_are_design(self):
        for name, (path, _) in FILES.items():
            with self.subTest(name):
                doc = json.loads(path.read_text())
                self.assertEqual(R.check(doc), [])
                r = R.load(path)
                self.assertTrue(r.ok, r.problems)
                self.assertEqual(r.status, "design")       # the format's "verified: false"
                self.assertIsNone(r.evidence)
                self.assertIn("not measurements", doc["note"])
                self.assertIn("verified false", doc["note"])

    def test_band_edges_match_logbook_bands(self):
        for name, (path, bands) in FILES.items():
            with self.subTest(name):
                r = R.load(path)
                ranges = sorted({(e["f_min_hz"], e["f_max_hz"]) for e in r.entries})
                want = sorted((round(ADIF[b][0] * 1e6), round(ADIF[b][1] * 1e6)) for b in bands)
                self.assertEqual(ranges, want)
                lo, hi = MODULE_RANGE_MHZ[name]
                for f_min, f_max in ranges:
                    self.assertTrue(lo * 1e6 <= f_min < f_max <= hi * 1e6)
                for f_min, f_max in ranges:            # every mode rated exactly once per band
                    modes = [m for e in r.entries if (e["f_min_hz"], e["f_max_hz"]) == (f_min, f_max)
                             for m in e["modes"]]
                    self.assertEqual(sorted(modes), sorted(R.MODES))

    def test_limits_follow_detector_window_and_design_range(self):
        for name, (path, _) in FILES.items():
            for e in R.load(path).entries:
                top = max(e["max_w"], e.get("max_pep_w", e["max_w"]))
                for f in (e["f_min_hz"], e["f_max_hz"]):
                    with self.subTest(name=name, f=f, modes=e["modes"]):
                        self.assertLessEqual(top, DESIGN_W[1])
                        self.assertLessEqual(detector_dbm(name, f, top), WINDOW_DBM[1])
                        self.assertGreaterEqual(detector_dbm(name, f, DESIGN_W[0]), WINDOW_DBM[0])

    def test_uhf_limit_is_below_10w_because_of_the_window(self):
        self.assertGreater(detector_dbm("uhf", 450e6, 10.0), WINDOW_DBM[1])
        self.assertAlmostEqual(detector_dbm("hf", 14e6, 10.0), 0.0)


class CheckRatingTests(unittest.TestCase):
    def test_in_range_design_readings_pass(self):
        cases = [("hf", 1.85e6, "CW"), ("hf", 14.2e6, "DATA"), ("hf", 29.6e6, "FM"),
                 ("hf", 5.3e6, "CW"), ("uhf", 432e6, "CW"), ("uhf", 439e6, "FM")]
        for module, f, mode in cases:
            with self.subTest(module=module, f=f):
                r = reading(module, f, 8.0, mode=mode)
                self.assertEqual(r["status"], "valid")
                self.assertEqual((r["rating_ok"], r["over_rating"], r["rating_margin"]),
                                 (True, False, "within"))
                self.assertEqual((r["rating"]["status"], r["rating"]["measured"]),
                                 ("design", False))
                self.assertTrue(any("not measured" in x for x in r["rating"]["reasons"]))

    def test_ssb_with_pep(self):
        env = M.envelope([6.0, 8.0, 7.5], qualified=True, freq_hz=14.2e6, cal=cal(14.2e6),
                         today=TODAY, saturated=False)
        r = reading("hf", 14.2e6, 3.0, mode="SSB", duty=None, env=env)
        self.assertEqual((r["rating_ok"], r["rating_margin"]), (True, "within"))
        self.assertEqual(r["rating"]["pep_limit_w"], 10.0)

    def test_out_of_band_is_refused(self):
        cases = [("hf", 1.79e6), ("hf", 15.0e6), ("hf", 29.71e6), ("hf", 145e6),
                 ("uhf", 419.9e6), ("uhf", 450.1e6), ("uhf", 223e6), ("uhf", 14.2e6)]
        for module, f in cases:
            with self.subTest(module=module, f=f):
                r = reading(module, f, 5.0)
                self.assertEqual(r["status"], "valid")
                self.assertEqual((r["rating_ok"], r["over_rating"], r["rating_margin"]),
                                 (False, False, None))
                self.assertIsNone(r["rating"]["limit_w"])
                self.assertIn("no rating entry covers this frequency", r["rating"]["reasons"])

    def test_over_rating_is_a_flag(self):
        for module, f, fwd in (("hf", 7.1e6, 11.0), ("uhf", 435e6, 9.5)):
            with self.subTest(module=module):
                r = reading(module, f, fwd)
                plain = M.measure(fwd, fwd / 9, freq_hz=f, cal=cal(f), today=TODAY,
                                  saturated=False)
                self.assertEqual({k: r[k] for k in plain}, plain)     # measurement untouched
                self.assertEqual((r["rating_ok"], r["over_rating"], r["rating_margin"]),
                                 (False, True, "over"))
                self.assertEqual(set(r) - set(plain),
                                 {"rating", "rating_ok", "over_rating", "rating_margin"})

    def test_uncertain_is_refused(self):
        for module, f, fwd in (("hf", 21.2e6, 9.5), ("uhf", 435e6, 8.5), ("hf", 3.6e6, 10.0)):
            with self.subTest(module=module, fwd=fwd):
                r = reading(module, f, fwd)
                self.assertEqual((r["rating_ok"], r["over_rating"], r["rating_margin"]),
                                 (False, False, "uncertain"))
                self.assertTrue(any("upper bound" in x for x in r["rating"]["reasons"]))
                self.assertFalse(r["rating"]["ok"])

    def test_missing_inputs_are_refused(self):
        for kw in ({"temp_c": None}, {"duty": None}, {"duty": 0.6}, {"temp_c": 51.0}):
            with self.subTest(kw=kw):
                r = reading("hf", 14.2e6, 5.0, **kw)
                self.assertFalse(r["rating_ok"])
                self.assertFalse(r["over_rating"])

    def test_derating_applies(self):
        r = reading("uhf", 435e6, 6.0, temp_c=45.0)       # 9 - 0.18 * 10 = 7.2 W
        self.assertAlmostEqual(r["rating"]["limit_w"], 7.2)
        self.assertEqual(r["rating_margin"], "within")
        r = reading("uhf", 435e6, 7.0, temp_c=45.0)       # 7.7 > 7.2
        self.assertEqual((r["rating_ok"], r["rating_margin"]), (False, "uncertain"))


if __name__ == "__main__":
    unittest.main()
