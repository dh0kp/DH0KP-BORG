# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""BORG RF METER reading against the power rating (#191): synthetic values only."""
import copy
import sys
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from borg.rfmeter import metrics as M  # noqa: E402
from borg.rfmeter import rated as Q  # noqa: E402
from borg.rfmeter import ratings as R  # noqa: E402

TODAY = date(2026, 12, 28)
F = 145.0e6
CAL = {"id": "sim-2m-1", "valid_until": "2027-01-31", "f_min_hz": 144e6, "f_max_hz": 146e6,
       "p_min_w": 0.1, "p_max_w": 15.0, "directivity_db": 30.0, "floor_w": 0.001}
DOC = {
    "format": "borg.rfmeter.rating", "version": "1", "module": "test", "status": "design",
    "entries": [{
        "f_min_hz": 144e6, "f_max_hz": 146e6, "modes": ["CW", "FM"], "max_w": 10,
        "max_pep_w": 12, "duty": {"max": 1, "period_s": 60},
        "temp_c": {"min": -10, "max": 50}}],
}


def rating(status="design"):
    d = copy.deepcopy(DOC)
    d["status"] = status
    if status == "measured":
        d["evidence"] = "#191 bench log"
    return R.parse(d)


def base():
    return dict(freq_hz=F, cal=dict(CAL), today=TODAY, saturated=False)


def mr(fwd, rev=0.04, **kw):
    args = base()
    args.update(mode="FM", temp_c=20.0, rating=rating())
    args.update(kw)
    return Q.measure_rated(fwd, rev, **args)


def env(samples, qualified=True):
    return M.envelope(samples, qualified=qualified, **base())


class RatedTests(unittest.TestCase):
    def test_no_rating_is_unchanged(self):
        for fwd, rev in ((9.0, 1.0), (5.0, 0.0005), (20.0, 1.0), (None, 0.1)):
            with self.subTest(fwd=fwd, rev=rev):
                plain = M.measure(fwd, rev, **base())
                rated = Q.measure_rated(fwd, rev, **base())
                self.assertEqual(rated, plain)
                self.assertFalse({"rating", "rating_ok", "over_rating"} & set(rated))
                self.assertEqual(Q.measure_rated(fwd, rev, mode="FM", temp_c=20, **base()),
                                 plain)

    def test_within_rating(self):
        r = mr(9.0, 1.0)
        plain = M.measure(9.0, 1.0, **base())
        self.assertEqual({k: r[k] for k in plain}, plain)       # measurement untouched
        self.assertEqual((r["rating_ok"], r["over_rating"]), (True, False))
        self.assertEqual((r["rating"]["power_w"], r["rating"]["limit_w"]), (9.0, 10.0))

    def test_design_rating_is_not_measured(self):
        b = mr(9.0, 1.0)["rating"]
        self.assertEqual((b["ok"], b["status"], b["measured"]), (True, "design", False))
        self.assertTrue(any("not measured" in x for x in b["reasons"]))
        b = mr(9.0, 1.0, rating=rating("measured"))["rating"]
        self.assertEqual((b["measured"], b["reasons"]), (True, []))

    def test_over_rating(self):
        r = mr(11.0, 1.0)
        self.assertEqual(r["status"], "valid")                   # status not changed
        self.assertEqual((r["rating_ok"], r["over_rating"]), (False, True))
        self.assertTrue(any("above the limit" in x for x in r["rating"]["reasons"]))
        self.assertFalse(r["rating"]["measured"])
        self.assertFalse(mr(11.0, 1.0, rating=rating("measured"))["rating"]["measured"])

    def test_pep_over_rating(self):
        r = mr(9.0, 1.0, env=env([11.0, 12.5, 12.4]))
        self.assertEqual((r["rating_ok"], r["over_rating"]), (False, True))
        self.assertEqual((r["rating"]["pep_w"], r["rating"]["pep_limit_w"]), (12.5, 12.0))
        self.assertTrue(any("PEP 12.5 W above" in x for x in r["rating"]["reasons"]))
        r = mr(9.0, 1.0, env=env([10.0, 11.9, 11.8]))
        self.assertEqual((r["rating_ok"], r["over_rating"]), (True, False))

    def test_unqualified_or_invalid_envelope(self):
        r = mr(9.0, 1.0, env=env([10.0, 11.9, 11.8], qualified=False))
        self.assertEqual((r["rating_ok"], r["over_rating"]), (False, False))
        self.assertTrue(any("not a qualified PEP" in x for x in r["rating"]["reasons"]))
        r = mr(9.0, 1.0, env=env([11.0, 12.5, 12.4], qualified=False))
        self.assertEqual((r["rating_ok"], r["over_rating"]), (False, True))
        for e in (env([]), env([16.0, 15.5]), "x"):
            with self.subTest(env=repr(e)[:40]):
                r = mr(9.0, 1.0, env=e)
                self.assertEqual((r["rating_ok"], r["over_rating"]), (False, False))
                self.assertIn("envelope invalid: PEP not checked", r["rating"]["reasons"])
                self.assertIsNone(r["rating"]["pep_w"])

    def test_unknown_mode_or_frequency(self):
        for kw in ({"mode": "SSB"}, {"mode": None}, {"freq_hz": 145.9e6,
                                                     "rating": R.parse(dict(
                                                         copy.deepcopy(DOC), entries=[dict(
                                                             DOC["entries"][0],
                                                             f_max_hz=145.5e6)]))}):
            with self.subTest(kw=sorted(kw)):
                r = mr(11.0, 1.0, **kw)
                self.assertEqual(r["status"], "valid")
                self.assertEqual((r["rating_ok"], r["over_rating"]), (False, False))
                self.assertIsNone(r["rating"]["limit_w"])
                self.assertTrue(r["rating"]["reasons"])

    def test_missing_temperature_is_denied(self):
        r = mr(9.0, 1.0, temp_c=None)
        self.assertEqual((r["rating_ok"], r["over_rating"]), (False, False))
        self.assertIn("temperature required", r["rating"]["reasons"][0])

    def test_invalid_measurement_is_not_checked(self):
        for fwd in (20.0, None, 0.0005):
            with self.subTest(fwd=fwd):
                r = mr(fwd, 0.0)
                self.assertEqual(r["status"], "invalid")
                self.assertEqual((r["rating_ok"], r["over_rating"]), (False, False))
                self.assertIn("measurement invalid: forward power not checked",
                              r["rating"]["reasons"])
                self.assertFalse(r["rating"]["measured"])

    def test_bad_rating_denies(self):
        for rt in ({}, "x", R.Rating(), R.load("")):
            with self.subTest(rt=repr(rt)[:40]):
                r = mr(9.0, 1.0, rating=rt)
                self.assertEqual((r["rating_ok"], r["over_rating"]), (False, False))
                self.assertIn("no valid rating", r["rating"]["reasons"])

    def test_check_rating_does_not_mutate(self):
        plain = M.measure(9.0, 1.0, **base())
        before = copy.deepcopy(plain)
        Q.check_rating(plain, rating(), freq_hz=F, mode="FM", temp_c=20)
        self.assertEqual(plain, before)


if __name__ == "__main__":
    unittest.main()
