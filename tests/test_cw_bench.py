# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""tools/cw_bench.py (#20): runs, structure, determinism. No performance promises."""
import contextlib
import importlib.util
import io
import json
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("cw_bench", ROOT / "tools/cw_bench.py")
B = importlib.util.module_from_spec(spec)
spec.loader.exec_module(B)


def _strip_rtf(r):
    """The result without machine-dependent values (rtf, machine)."""
    r = json.loads(json.dumps(r))
    r.pop("machine")
    for p in r["sweep"] + r["false_alarms"]:
        p.pop("rtf")
    return r


class CwBenchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            cls.rc = B.main(["--quick", "--json"])
        cls.r = json.loads(buf.getvalue())

    def test_quick_run_and_json_structure(self):
        self.assertEqual(self.rc, 0)
        r = self.r
        for k in ("bench_version", "decoder_version", "machine", "config", "expected_calls",
                  "sweep", "false_alarms", "note"):
            self.assertIn(k, r)
        self.assertIn("synthetic", r["note"])
        self.assertEqual(r["expected_calls"], ["Q1TEST"])
        c = r["config"]
        self.assertEqual(len(r["sweep"]), len(c["snr_db"]) * len(c["wpm"]))
        for p in r["sweep"]:
            for k in ("snr_db", "wpm", "cer", "call_ok", "extra_calls", "latency_s",
                      "latency_trials", "rtf", "decoded"):
                self.assertIn(k, p)
            self.assertGreaterEqual(p["cer"], 0.0)
            self.assertTrue(0.0 <= p["call_ok"] <= 1.0)
            self.assertGreater(p["rtf"], 0.0)
            self.assertEqual(len(p["decoded"]), c["trials"])
            if p["latency_s"] is None:
                self.assertEqual(p["latency_trials"], 0)

    def test_false_alarm_output(self):
        fa = self.r["false_alarms"]
        self.assertEqual({f["signal"] for f in fa}, {"white_noise", "tone_call_1750", "speech_like"})
        self.assertIn(1750.0, [f["decoder_pitch"] for f in fa if f["signal"] == "tone_call_1750"])
        self.assertIn("auto", [f["decoder_pitch"] for f in fa])
        for f in fa:
            for k in ("chars_per_min", "known_chars_per_min", "call_candidates_per_min",
                      "carriers_per_min"):
                self.assertGreaterEqual(f[k], 0.0)
            self.assertLessEqual(f["known_chars_per_min"], f["chars_per_min"])

    def test_same_seed_same_numbers(self):
        q = B.QUICK
        B._tone.cache_clear()                       # generate the audio again, not from cache
        B._unit_noise.cache_clear()
        again = B.bench(q["snr"], q["wpm"], q["text"], q["trials"], fa_seconds=q["fa_seconds"])
        self.assertEqual(_strip_rtf(again), _strip_rtf(self.r))

    def test_high_snr_not_worse_than_low_snr(self):
        sweep = self.r["sweep"]
        lo, hi = min(p["snr_db"] for p in sweep), max(p["snr_db"] for p in sweep)
        mean = lambda s: sum(p["cer"] for p in sweep if p["snr_db"] == s) / len(  # noqa: E731
            [p for p in sweep if p["snr_db"] == s])
        self.assertLessEqual(mean(hi), mean(lo) + 1e-9)

    def test_noise_scaling_and_text_report(self):
        # 10 dB less SNR is sqrt(10) times the noise amplitude
        self.assertAlmostEqual(B.noise_sigma(0, 8000) / B.noise_sigma(10, 8000), 10 ** 0.5)
        txt = B.report(self.r)
        self.assertIn("CER", txt)
        self.assertIn("False alarms", txt)
        self.assertIn("synthetic", txt)

    def test_bad_arguments_refused(self):
        for argv in (["--wpm", "0"], ["--snr", "x"], ["--text", "Q1ÄB"], ["--pitch", "1750"]):
            with self.subTest(argv=argv), contextlib.redirect_stderr(io.StringIO()), \
                    self.assertRaises(SystemExit):
                B.main(["--quick"] + argv)


if __name__ == "__main__":
    unittest.main()
