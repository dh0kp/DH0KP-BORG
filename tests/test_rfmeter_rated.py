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
                self.assertFalse({"rating", "rating_ok", "over_rating", "rating_margin"} & set(rated))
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
        r = mr(9.0, 1.0, env=env([10.0, 10.9, 10.8]))        # 10.9 * 1.1 <= 12
        self.assertEqual((r["rating_ok"], r["over_rating"]), (True, False))
        self.assertEqual(r["rating_margin"], "within")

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



class UncertaintyTests(unittest.TestCase):
    """The upper bound reading * (1 + u) against the limit (10 W, PEP 12 W)."""

    def test_default_is_documented_constant(self):
        self.assertEqual(Q.POWER_UNCERTAINTY, 0.10)
        self.assertNotIn("power_uncertainty", M._CAL_FIELDS)    # the record has no field
        r = mr(9.0, 1.0)
        self.assertEqual(r["rating"]["uncertainty"], 0.10)
        self.assertAlmostEqual(r["rating"]["power_upper_w"], 9.9)
        self.assertEqual((r["rating_margin"], r["rating_ok"]), ("within", True))

    def test_upper_bound_exactly_at_limit_is_within(self):
        r = mr(8.0, 1.0, power_uncertainty=0.25)                # 8 * 1.25 == 10
        self.assertEqual(r["rating"]["power_upper_w"], 10.0)
        self.assertEqual((r["rating_margin"], r["rating_ok"], r["over_rating"]),
                         ("within", True, False))

    def test_reading_exactly_at_limit_is_uncertain(self):
        r = mr(10.0, 1.0)
        self.assertEqual((r["rating_margin"], r["rating_ok"], r["over_rating"]),
                         ("uncertain", False, False))
        self.assertTrue(any("upper bound" in x for x in r["rating"]["reasons"]))
        self.assertFalse(r["rating"]["ok"])

    def test_just_below_limit_with_bound_above(self):
        r = mr(9.5, 1.0, rating=rating("measured"))             # 10.45 > 10
        self.assertEqual(r["status"], "valid")
        self.assertEqual((r["rating_margin"], r["rating_ok"], r["over_rating"]),
                         ("uncertain", False, False))
        self.assertEqual((r["rating"]["ok"], r["rating"]["measured"]), (False, False))
        self.assertTrue(any("upper bound" in x for x in r["rating"]["reasons"]))

    def test_reading_above_limit_is_over(self):
        r = mr(10.5, 1.0)
        self.assertEqual((r["rating_margin"], r["rating_ok"], r["over_rating"]),
                         ("over", False, True))

    def test_zero_uncertainty(self):
        r = mr(10.0, 1.0, power_uncertainty=0)
        self.assertEqual((r["rating_margin"], r["rating_ok"]), ("within", True))
        self.assertEqual(r["rating"]["power_upper_w"], 10.0)
        r = mr(10.5, 1.0, power_uncertainty=0.0)
        self.assertEqual((r["rating_margin"], r["over_rating"]), ("over", True))

    def test_invalid_uncertainty_fails_closed(self):
        for u in (None, -0.1, 1.5, float("nan"), float("inf"), True, "0.1"):
            with self.subTest(u=u):
                r = mr(5.0, 1.0, power_uncertainty=u)
                self.assertEqual((r["rating_margin"], r["rating_ok"], r["over_rating"]),
                                 ("uncertain", False, False))
                self.assertIsNone(r["rating"]["uncertainty"])
                self.assertIsNone(r["rating"]["power_upper_w"])
                self.assertTrue(any("power uncertainty" in x for x in r["rating"]["reasons"]))
                r = mr(11.0, 1.0, power_uncertainty=u)
                self.assertEqual((r["rating_margin"], r["over_rating"]), ("over", True))

    def test_pep_margin(self):
        cases = (([10.0, 10.9, 10.8], "within", True, False),     # 11.99 <= 12
                 ([10.0, 11.5, 11.4], "uncertain", False, False),  # 12.65 > 12
                 ([10.0, 12.0, 11.9], "uncertain", False, False),  # at the PEP limit
                 ([11.0, 12.5, 12.4], "over", False, True))
        for samples, margin, ok, over in cases:
            with self.subTest(samples=samples):
                r = mr(9.0, 1.0, env=env(samples))
                self.assertEqual((r["rating_margin"], r["rating_ok"], r["over_rating"]),
                                 (margin, ok, over))
        r = mr(9.0, 1.0, env=env([10.0, 12.0, 11.9]), power_uncertainty=0)
        self.assertEqual((r["rating_margin"], r["rating_ok"]), ("within", True))
        self.assertEqual(r["rating"]["pep_upper_w"], 12.0)

    def test_worse_of_power_and_pep_counts(self):
        r = mr(9.5, 1.0, env=env([10.0, 10.9, 10.8]))           # power uncertain, PEP within
        self.assertEqual(r["rating_margin"], "uncertain")
        r = mr(9.5, 1.0, env=env([11.0, 12.5, 12.4]))           # power uncertain, PEP over
        self.assertEqual((r["rating_margin"], r["over_rating"]), ("over", True))

    def test_no_limit_no_margin(self):
        for kw in ({"mode": "SSB"}, {"temp_c": None}, {"rating": {}}):
            with self.subTest(kw=sorted(kw)):
                r = mr(9.0, 1.0, **kw)
                self.assertIsNone(r["rating_margin"])
                self.assertFalse(r["rating_ok"])
        r = mr(20.0, 0.0)                                        # invalid measurement
        self.assertEqual((r["rating_margin"], r["rating_ok"]), (None, False))

    def test_measurement_unchanged(self):
        plain = M.measure(9.5, 1.0, **base())
        r = mr(9.5, 1.0)
        self.assertEqual({k: r[k] for k in plain}, plain)


if __name__ == "__main__":
    unittest.main()
