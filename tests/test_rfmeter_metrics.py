# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""BORG RF METER math (#191): synthetic values only, no hardware."""
import ast
import math
import pathlib
import sys
import unittest
from datetime import date, datetime

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from borg.rfmeter import metrics as M  # noqa: E402

TODAY = date(2026, 12, 28)
CAL = {"id": "sim-2m-1", "valid_until": "2027-01-31", "f_min_hz": 144e6, "f_max_hz": 146e6,
       "p_min_w": 0.1, "p_max_w": 15.0, "directivity_db": 30.0, "floor_w": 0.001}


def m(fwd, rev, **kw):
    args = dict(freq_hz=144.3e6, cal=dict(CAL), today=TODAY, saturated=False)
    args.update(kw)
    return M.measure(fwd, rev, **args)


class MetricsTests(unittest.TestCase):
    def test_formulas(self):
        self.assertAlmostEqual(M.vswr(1 / 3), 2.0)
        self.assertAlmostEqual(M.vswr(0.5), 3.0)
        self.assertEqual(M.vswr(1.0), M.SWR_CAP)
        self.assertAlmostEqual(M.return_loss_db(0.1), 20.0)
        self.assertIsNone(M.return_loss_db(0.0))

    def test_swr_2_is_valid_with_a_band(self):
        r = m(9.0, 1.0)                               # |Gamma| = 1/3
        self.assertEqual(r["status"], "valid")
        self.assertAlmostEqual(r["gamma"], 1 / 3, places=5)
        self.assertAlmostEqual(r["vswr"], 2.0, places=2)
        lo, hi = r["vswr_range"]
        self.assertTrue(lo < 2.0 < hi)
        self.assertLessEqual(max(r["vswr"] - lo, hi - r["vswr"]), M.SWR_TOLERANCE)
        self.assertAlmostEqual(r["return_loss_db"], 9.54, places=2)
        self.assertAlmostEqual(r["p_net_w"], 8.0)
        self.assertAlmostEqual(r["mismatch_loss_db"], -10 * math.log10(1 - 1 / 9), places=3)

    def test_tolerance_holds_on_each_side(self):
        # SWR 2 with D = 29.9 dB: total width under 0.30, but the upper side over 0.15
        cal = dict(CAL, directivity_db=29.9)
        eps = 10 ** (-29.9 / 20)
        lo, hi = M.vswr(1 / 3 - eps), M.vswr(1 / 3 + eps)
        self.assertLess(hi - lo, 2 * M.SWR_TOLERANCE)
        self.assertGreater(hi - 2.0, M.SWR_TOLERANCE)
        r = m(9.0, 1.0, cal=cal)
        self.assertEqual(r["status"], "uncertain")
        self.assertIsNone(r["vswr"])

    def test_capped_swr_is_never_valid(self):
        cal = dict(CAL, directivity_db=40.0)                 # band narrow, all three values capped
        for rev in (9.9, 10.0):                             # open or disconnected antenna port
            r = m(10.0, rev, cal=cal)
            self.assertEqual(r["status"], "uncertain", rev)
            self.assertIsNone(r["vswr"])
            self.assertEqual(r["vswr_range"][1], M.SWR_CAP)
            self.assertTrue(any("cap" in x for x in r["reasons"]))

    def test_low_directivity_makes_it_uncertain(self):
        cal = dict(CAL, directivity_db=20.0)
        r = m(9.0, 1.0, cal=cal)
        self.assertEqual(r["status"], "uncertain")
        self.assertIsNone(r["vswr"])                  # the band is the answer, not a point
        lo, hi = r["vswr_range"]
        self.assertTrue(lo < 2.0 < hi)
        self.assertTrue(any("directivity" in x for x in r["reasons"]))

    def test_never_a_false_one_to_one(self):
        r = m(10.0, 0.0)                              # nothing seen at the reverse port
        self.assertEqual(r["status"], "uncertain")
        self.assertIsNone(r["vswr"])
        self.assertEqual(r["vswr_range"][0], 1.0)     # 1.0 only as a bound
        self.assertGreater(r["vswr_range"][1], 1.0)
        self.assertTrue(any("upper bound" in x for x in r["reasons"]))

    def test_good_match_is_valid_when_the_band_is_narrow(self):
        r = m(14.0, 14.0 * 0.1 ** 2)                  # |Gamma| = 0.1, p_rev 0.14 W within calibration
        self.assertEqual(r["status"], "valid")
        self.assertAlmostEqual(r["vswr"], 1.222, places=3)

    def test_reverse_below_the_calibrated_range_is_a_band(self):
        r = m(10.0, 10.0 * 0.05 ** 2)                 # p_rev 0.025 W: above floor, below p_min_w
        self.assertEqual(r["status"], "uncertain")
        self.assertIsNone(r["vswr"])
        self.assertEqual(r["vswr_range"][0], 1.0)
        self.assertTrue(any("below the calibrated range" in x for x in r["reasons"]))
        self.assertIsNone(r["p_rev_w"])                 # outside the calibration: no number
        self.assertIsNone(r["p_net_w"])
        self.assertEqual(r["p_fwd_w"], 10.0)

    def test_invalid_states(self):
        cases = {
            "floor": m(0.0005, 0.0),
            "no forward": m(0.0, 0.0),
            "saturated": m(9.0, 1.0, saturated=True),
            "expired": m(9.0, 1.0, today=date(2027, 2, 1)),
            "frequency": m(9.0, 1.0, freq_hz=432e6),
            "power high": m(20.0, 1.0),
            "power low": m(0.05, 0.0),
            "reverse above forward": m(1.0, 2.0),
            "nan": m(float("nan"), 1.0),
            "missing": m(None, 1.0),
            "negative": m(9.0, -1.0),
            "bool": m(True, 0.0),
            "no calibration": m(9.0, 1.0, cal=None),
            "today not a date": m(9.0, 1.0, today="2026-12-28"),
            "today a datetime": m(9.0, 1.0, today=datetime(2026, 12, 28, 12, 0)),
            "forward at p_max_w": m(15.0, 1.0),
            "saturation unknown": m(9.0, 1.0, saturated=None),
            "saturation not a bool": m(9.0, 1.0, saturated=0),
        }
        for name, r in cases.items():
            with self.subTest(name):
                self.assertEqual(r["status"], "invalid")
                self.assertTrue(r["reasons"])
                self.assertIsNone(r["vswr"])
                self.assertIsNone(r["vswr_range"])

    def test_bad_calibration_records(self):
        for change in (lambda c: c.pop("directivity_db"), lambda c: c.update(extra=1),
                       lambda c: c.update(valid_until="31.01.2027"),
                       lambda c: c.update(valid_until="20270131"), lambda c: c.update(valid_until="2027-W05-1"), lambda c: c.update(floor_w=0),
                       lambda c: c.update(f_min_hz=147e6), lambda c: c.update(p_min_w=20.0),
                       lambda c: c.update(floor_w=1.0), lambda c: c.update(id=""),
                       lambda c: c.update({1: 2, "x": 3})):
            c = dict(CAL)
            change(c)
            self.assertTrue(M.check_calibration(c), c)
            self.assertEqual(m(9.0, 1.0, cal=c)["status"], "invalid")
        self.assertEqual(M.check_calibration(dict(CAL)), [])

    def test_envelope(self):
        two_tone = [0.2 + 9.8 * math.sin(math.pi * k / 50) ** 2 for k in range(100)]
        env = lambda v, **kw: M.envelope(v, **dict(dict(freq_hz=144.3e6, cal=dict(CAL), today=TODAY, saturated=False), **kw))
        r = env(two_tone)
        self.assertEqual(r["status"], "uncertain")                 # not qualified: no PEP claim
        self.assertTrue(any("not qualified" in x for x in r["reasons"]))
        self.assertAlmostEqual(r["pep_w"], 10.0, places=2)
        self.assertAlmostEqual(r["mean_w"], 5.1, places=2)
        self.assertEqual((r["below_cal"]), 0)
        self.assertEqual(env(two_tone, qualified=True)["status"], "valid")
        for loose in ("no", "False", 1, [0], "True"):                  # only exactly True qualifies
            self.assertEqual(env(two_tone, qualified=loose)["status"], "uncertain", loose)
        ssb = [0.05 + 9.95 * math.sin(math.pi * k / 50) ** 2 for k in range(100)]   # dips below p_min_w
        r = env(ssb, qualified=True)
        self.assertEqual(r["status"], "uncertain")
        self.assertGreater(r["below_cal"], 0)
        zeros = [0.0] * 10 + [5.0] * 20                                      # pauses at the floor count too
        r = env(zeros, qualified=True)
        self.assertEqual((r["status"], r["below_cal"]), ("uncertain", 10))

    def test_envelope_of_real_signals_can_be_valid(self):
        env = lambda v, **kw: M.envelope(v, **dict(dict(freq_hz=144.3e6, cal=dict(CAL), today=TODAY, saturated=False,
                                                         qualified=True), **kw))
        carrier = [10.0] * 200                                               # CW / FM: a flat top is no fault
        r = env(carrier)
        self.assertEqual(r["status"], "valid")
        self.assertEqual((r["pep_w"], r["mean_w"]), (10.0, 10.0))
        dense = [0.2 + 9.8 * math.sin(math.pi * k / 1000) ** 2 for k in range(2000)]  # 1000 samples a period
        r = env(dense)
        self.assertEqual(r["status"], "valid")
        self.assertAlmostEqual(r["pep_w"], 10.0, places=3)
        for bad in ([], [1.0, float("inf")], [0.0, 0.0005]):
            self.assertEqual(env(bad)["status"], "invalid")

    def test_envelope_refuses_clipping_saturation_and_bad_calibration(self):
        env = lambda v, **kw: M.envelope(v, **dict(dict(freq_hz=144.3e6, cal=dict(CAL), today=TODAY, saturated=False,
                                                         qualified=True), **kw))
        clipped = [min(15.0, 0.2 + 30.0 * math.sin(math.pi * k / 50) ** 2) for k in range(100)]
        self.assertEqual(env(clipped, saturated=True)["status"], "invalid")
        self.assertEqual(env(clipped)["status"], "invalid")                      # no flag: still caught
        flat = [min(12.0, 0.2 + 30.0 * math.sin(math.pi * k / 50) ** 2) for k in range(100)]
        self.assertEqual(env(flat, saturated=True)["status"], "invalid")      # below p_max_w: the flag says it
        self.assertEqual(env([1.0, 2.0], freq_hz=432e6)["status"], "invalid")    # 2 m calibration, 70 cm
        self.assertEqual(env([1.0, 2.0], today="x")["status"], "invalid")
        self.assertEqual(env(None)["status"], "invalid")                         # not a sequence
        for unknown in (None, 0, "no"):                                          # only exactly False is "not saturated"
            r = env([5.0, 6.0, 5.5], saturated=unknown)
            self.assertEqual(r["status"], "invalid", unknown)
            self.assertIsNone(r["pep_w"])

        self.assertEqual(env([1.0, 20.0, 2.0])["status"], "invalid")          # above p_max_w
        self.assertEqual(env([1.0, 2.0], today=date(2027, 2, 1))["status"], "invalid")
        self.assertEqual(env([1.0, 2.0], cal=None)["status"], "invalid")
        r = env([1.0, 12.0, 2.0])                                             # one outlier
        self.assertEqual(r["status"], "uncertain")
        self.assertTrue(any("single sample" in x for x in r["reasons"]))

    def test_saturation_is_a_required_argument(self):
        with self.assertRaises(TypeError):
            M.envelope([5.0, 6.0], freq_hz=144.3e6, cal=dict(CAL), today=TODAY, qualified=True)
        with self.assertRaises(TypeError):
            M.measure(9.0, 1.0, freq_hz=144.3e6, cal=dict(CAL), today=TODAY)

    def test_stdlib_only_no_io(self):
        src = (ROOT / "src/borg/rfmeter/metrics.py").read_text()
        tree = ast.parse(src)
        mods = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
        mods |= {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        self.assertEqual(mods, {"__future__", "math", "re", "datetime"})
        names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
        self.assertFalse(names & {"open", "print", "input", "exec", "eval", "__import__"})


if __name__ == "__main__":
    unittest.main()
