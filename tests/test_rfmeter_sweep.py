# SPDX-License-Identifier: GPL-3.0-or-later
"""Scalar sweep analysis (#191): synthetic curves only, no acceptance value."""
import math
import pathlib
import sys
import unittest
from datetime import date

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg.rfmeter import metrics, sweep as S  # noqa: E402

F0 = 145.0e6


def valid(v):
    return {"status": "valid", "vswr": v, "vswr_range": (v, v)}


def parabola(f, f0=F0, k=1.0):
    return 1.0 + k * ((f - f0) / 1e6) ** 2


def sweep(n=17, start=144e6, step=0.25e6, fn=parabola, point=valid):
    return [(start + i * step, point(fn(start + i * step))) for i in range(n)]


class Analysis(unittest.TestCase):
    def test_resonance_and_bandwidths(self):
        r = S.analyse(sweep(n=25, start=143.5e6))
        self.assertEqual(r["minimum"]["status"], "valid")
        self.assertAlmostEqual(r["minimum"]["freq_hz"], F0, delta=1)
        b15, b20 = r["bands"][1.5], r["bands"][2.0]
        self.assertEqual((b15["status"], b20["status"]), ("valid", "valid"))
        # true crossings at +-sqrt(0.5) and +-1 MHz; linear interpolation errs by < one step
        self.assertAlmostEqual(b15["width_hz"], 2 * math.sqrt(0.5) * 1e6, delta=0.05e6)
        self.assertAlmostEqual(b20["lo_hz"], 144.0e6, delta=1)
        self.assertAlmostEqual(b20["hi_hz"], 146.0e6, delta=1)
        self.assertEqual(r["status"], "valid")

    def test_minimum_between_points_is_interpolated(self):
        r = S.analyse(sweep(n=25, start=143.5e6, fn=lambda f: parabola(f, f0=145.1e6)))
        self.assertAlmostEqual(r["minimum"]["freq_hz"], 145.1e6, delta=1e3)
        self.assertGreaterEqual(r["minimum"]["vswr"], 1.0)

    def test_minimum_at_edge_is_uncertain(self):
        r = S.analyse(sweep(n=9, start=145.5e6))
        self.assertEqual(r["minimum"]["status"], "uncertain")
        self.assertIn("edge", r["minimum"]["reasons"][0])
        self.assertEqual(r["status"], "uncertain")

    def test_band_reaching_edge_is_bound_only(self):
        r = S.analyse(sweep(n=9, start=144.5e6))     # 144.5..146.5, SWR<=2 down to 144.0
        b = r["bands"][2.0]
        self.assertEqual(b["status"], "uncertain")
        self.assertEqual(b["lo_hz"], 144.5e6)
        self.assertTrue(any("lower sweep edge" in x for x in b["reasons"]))

    def test_never_below_threshold(self):
        r = S.analyse(sweep(n=17, fn=lambda f: 1.8 + parabola(f) - 1))
        self.assertEqual(r["bands"][1.5]["width_hz"], 0.0)
        self.assertIsNone(r["bands"][1.5]["lo_hz"])

    def test_gap_next_to_minimum_and_inside_band(self):
        pts = sweep(n=25, start=143.5e6)
        pts[7] = (pts[7][0], {"status": "invalid"})           # 145.25 MHz, next to the minimum
        r = S.analyse(pts)
        self.assertEqual(r["minimum"]["status"], "uncertain")
        self.assertTrue(any("gap" in x for x in r["minimum"]["reasons"]))
        self.assertIn("1 points without a value", r["reasons"])
        pts = sweep(n=25, start=143.5e6)
        pts[2] = (pts[2][0], {"status": "invalid"})           # 144.0 MHz, at the 2.0 edge
        b = S.analyse(pts)["bands"][2.0]
        self.assertEqual(b["status"], "uncertain")

    def test_uncertain_point_uses_upper_end(self):
        pts = sweep(n=25, start=143.5e6)
        f, _ = pts[6]
        pts[6] = (f, {"status": "uncertain", "vswr": None, "vswr_range": (1.0, 1.3)})
        r = S.analyse(pts)
        self.assertEqual(r["curve"][6]["vswr"], 1.3)
        self.assertEqual(r["minimum"]["status"], "uncertain")

    def test_narrow_band_on_coarse_steps(self):
        r = S.analyse(sweep(n=9, start=144e6, step=0.25e6, fn=lambda f: parabola(f, k=40.0)))
        b = r["bands"][1.5]
        self.assertEqual(b["status"], "uncertain")
        self.assertTrue(any("three sweep steps" in x for x in b["reasons"]))

    def test_invalid_inputs(self):
        self.assertEqual(S.analyse(sweep(n=2))["status"], "invalid")
        pts = sweep(n=5)
        pts[3] = (pts[2][0], pts[3][1])
        self.assertIn("frequencies not strictly increasing", S.analyse(pts)["reasons"])
        self.assertEqual(S.analyse([(1e6, {})] * 1 + [(2e6, {}), (3e6, {})])["reasons"], ["no point with a value"])
        self.assertEqual(S.analyse([1, 2, 3])["status"], "invalid")
        self.assertEqual(S.analyse([(float("nan"), valid(1)), (2e6, valid(1)), (3e6, valid(1))])["status"],
                         "invalid")

    def test_with_metrics_results(self):
        cal = {"id": "synthetic-1", "valid_until": "2027-12-31", "f_min_hz": 100e6, "f_max_hz": 200e6,
               "p_min_w": 0.001, "p_max_w": 1.0, "directivity_db": 35.0, "floor_w": 0.0001}
        pts = []
        for i in range(25):
            f = 143.5e6 + i * 0.125e6
            s = parabola(f, k=0.5)
            g = (s - 1) / (s + 1)
            pts.append((f, metrics.measure(0.5, 0.5 * g * g, freq_hz=f, cal=cal, today=date(2026, 12, 30),
                                           saturated=False)))
        r = S.analyse(pts)
        self.assertAlmostEqual(r["minimum"]["freq_hz"], F0, delta=0.15e6)
        self.assertIsNotNone(r["bands"][2.0]["width_hz"])

    def test_csv(self):
        pts = sweep(n=5)
        pts[1] = (pts[1][0], {"status": "invalid"})
        text = S.to_csv(S.analyse(pts))
        lines = text.splitlines()
        self.assertEqual(lines[0], "freq_hz,vswr,uncertain")
        self.assertEqual(lines[2], "144250000,,1")
        self.assertEqual(len(lines), 6)


if __name__ == "__main__":
    unittest.main()
