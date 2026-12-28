# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""tools/rx_bench.py (#9): structure and arithmetic, not this host's speed."""
import contextlib
import importlib.util
import io
import json
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("rx_bench", ROOT / "tools/rx_bench.py")
B = importlib.util.module_from_spec(spec)
spec.loader.exec_module(B)


class FakeTimer:
    """Every push takes exactly 2 ms."""
    def __init__(self):
        self.t, self.n = 0.0, 0

    def __call__(self):
        self.n += 1
        if self.n % 2 == 0:
            self.t += 0.002
        return self.t


class BenchTests(unittest.TestCase):
    def test_numbers_from_a_fake_timer(self):
        r = B.bench(2.0, 48000, 16000, 1, 960, timer=FakeTimer())   # 20 ms frames
        self.assertEqual(r["frames"], 100)
        self.assertEqual(r["per_frame_ms"], {"p50": 2.0, "p99": 2.0, "max": 2.0})
        self.assertEqual(r["frame_ms"], 20.0)
        self.assertAlmostEqual(r["load_p99"], 0.1)
        self.assertAlmostEqual(r["realtime_factor"], 10.0)
        self.assertEqual(r["latency_ms"]["filter"], round(24 / 48000 * 1000, 3))   # 49 taps -> 24 samples
        self.assertAlmostEqual(r["latency_ms"]["total"], 20.5)
        self.assertEqual(r["segments"], 1)                 # 1 s tone, 1 s silence

    def test_percentile(self):
        v = list(range(1, 101))
        self.assertEqual((B.pct(v, 50), B.pct(v, 99), B.pct(v, 100)), (50, 99, 100))
        self.assertIsNone(B.pct([], 50))

    def test_cli_json_and_checks(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(B.main(["--seconds", "0.2", "--json"]), 0)
        r = json.loads(out.getvalue())
        self.assertIn("realtime_factor", r)
        self.assertIn("valid for this machine", r["note"])
        for bad in (["--seconds", "0"], ["--seconds", "nan"], ["--seconds", "121"], ["--channels", "8"], ["--out-rate", "7000"], ["--period", "8"]):
            with self.subTest(bad), self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                B.main(bad)


if __name__ == "__main__":
    unittest.main()
