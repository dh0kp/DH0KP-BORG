# SPDX-FileCopyrightText: 2027 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""RSSI slope demodulation (#358), stage A: simulated captures only. The simulator's model
(Butterworth filter, Gaussian noise and jitter) says nothing about a real SX1262."""
import ast
import contextlib
import functools
import io
import json
import pathlib
import sys
import tempfile
import unittest
import wave

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tools"))
from borg.ear import rssi_slope as rs  # noqa: E402

BW = 11_700.0


@functools.lru_cache(maxsize=None)
def _snr(offset, tone, seconds=0.5, **kw):
    cap = rs.simulate(seconds=seconds, carrier_offset_hz=offset, tone_hz=tone, bw_hz=BW, **dict(kw))
    x, rep = rs.demodulate(cap)
    return rs.tone_snr_db(x, 8000, 1000.0), rep


class Demod(unittest.TestCase):
    def test_tone_on_both_flanks_not_in_the_middle_nor_without_modulation(self):
        low, _ = _snr(-5000.0, 1000.0)
        high, _ = _snr(5000.0, 1000.0)
        mid, _ = _snr(0.0, 1000.0)
        carrier, _ = _snr(-5000.0, None)
        self.assertGreater(low, 30)
        self.assertGreater(high, 30)
        self.assertLess(mid, low - 20)          # flat filter top: no slope, no tone
        self.assertLess(carrier, 12)            # the 1 kHz peak goes away without modulation

    def test_flanks_have_opposite_polarity(self):
        a = rs.demodulate(rs.simulate(seconds=0.2, carrier_offset_hz=-5000, bw_hz=BW, noise_db=0))[0]
        b = rs.demodulate(rs.simulate(seconds=0.2, carrier_offset_hz=5000, bw_hz=BW, noise_db=0))[0]
        c = rs.demodulate(rs.simulate(seconds=0.2, carrier_offset_hz=5000, bw_hz=BW, noise_db=0),
                          invert=True)[0]
        dot = lambda u, v: sum(p * q for p, q in zip(u[400:], v[400:]))  # noqa: E731
        self.assertLess(dot(a, b), 0)
        self.assertGreater(dot(a, c), 0)

    def test_drops_and_jitter_are_reported_and_survived(self):
        snr, rep = _snr(-5000.0, 1000.0, drop_rate=0.05, jitter_us=10.0)
        self.assertGreater(snr, 25)
        self.assertGreater(rep["gaps"], 0)
        self.assertAlmostEqual(rep["rate_hz"], 12000 * 0.95, delta=150)
        self.assertGreater(rep["jitter_us"], 5)

    def test_long_gap_is_filled_and_counted(self):
        cap = rs.simulate(seconds=0.3, carrier_offset_hz=-5000, bw_hz=BW)
        keep = [i for i, t in enumerate(cap.t_us) if not 100_000 <= t < 120_000]   # 20 ms lost
        cap = rs.Capture([cap.t_us[i] for i in keep], [cap.raw[i] for i in keep], cap.meta)
        _, rep = rs.demodulate(cap)
        self.assertAlmostEqual(rep["filled_samples"], 160, delta=2)              # 20 ms at 8 kHz
        self.assertGreaterEqual(rep["longest_gap_us"], 20_000)

    def test_quantisation_is_half_db(self):
        cap = rs.simulate(seconds=0.05, carrier_offset_hz=-5000, bw_hz=BW)
        self.assertTrue(all(isinstance(r, int) for r in cap.raw))
        self.assertTrue(all((v * 2).is_integer() for v in cap.dbm()))
        self.assertEqual(cap.meta["source"], "simulation")

    def test_deterministic_for_a_seed(self):
        a = rs.simulate(seconds=0.05, carrier_offset_hz=-5000, seed=7)
        b = rs.simulate(seconds=0.05, carrier_offset_hz=-5000, seed=7)
        c = rs.simulate(seconds=0.05, carrier_offset_hz=-5000, seed=8)
        self.assertEqual((a.t_us, a.raw), (b.t_us, b.raw))
        self.assertNotEqual(a.raw, c.raw)


class Sweep(unittest.TestCase):
    def test_flank_and_width_from_a_carrier_sweep(self):
        pts = []
        for f in range(-15000, 15001, 500):
            cap = rs.simulate(seconds=0.02, carrier_offset_hz=f, tone_hz=None, bw_hz=BW, seed=f + 20000)
            pts.append((f, sum(cap.dbm()) / len(cap.raw)))
        r = rs.sweep_flank(pts)
        self.assertAlmostEqual(r["width_3db_hz"], BW, delta=1000)
        self.assertLess(r["lower_flank"][0], -BW / 2 + 3000)
        self.assertGreater(r["lower_flank"][1], 1)       # dB/kHz, rising below the peak
        self.assertLess(r["upper_flank"][1], -1)

    def test_refuses_too_few_points(self):
        with self.assertRaises(ValueError):
            rs.sweep_flank([(0, -60), (500, -61), (1000, -62), (1000, -63), (1500, -64)])


class Format(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir = pathlib.Path(d.name)

    def test_roundtrip(self):
        cap = rs.simulate(seconds=0.01, carrier_offset_hz=-5000)
        p = self.dir / "c.txt"
        rs.write_capture(cap, p)
        back = rs.read_capture(p)
        self.assertEqual((back.t_us, back.raw, back.meta["offset_hz"]), (cap.t_us, cap.raw, "-5000"))
        self.assertTrue(p.read_text().startswith("# borg.rssi-capture 1\n"))

    def test_strict_reader(self):
        good = "# borg.rssi-capture 1\n# offset_hz=-5000\n10 120\n93 121\n"
        bad = {"header": good.replace("capture 1", "capture 2"),
               "order": good.replace("93 121", "5 121"),
               "raw range": good.replace("93 121", "93 256"),
               "negative": good.replace("93 121", "-93 121"),
               "fields": good.replace("93 121", "93 121 7"),
               "meta": good.replace("# offset_hz=-5000", "# offset hz"),
               "one sample": "# borg.rssi-capture 1\n10 120\n"}
        for why, text in bad.items():
            with self.subTest(why):
                p = self.dir / "bad.txt"
                p.write_text(text)
                with self.assertRaises(rs.CaptureError):
                    rs.read_capture(p)

    def test_wav8(self):
        x, _ = rs.demodulate(rs.simulate(seconds=0.1, carrier_offset_hz=-5000, bw_hz=BW))
        info = rs.to_wav8(x, 8000, self.dir / "o.wav")
        with wave.open(str(self.dir / "o.wav")) as w:
            self.assertEqual((w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()),
                             (1, 1, 8000, info["frames"]))


class Cli(unittest.TestCase):
    def run_cli(self, *argv):
        import rssi_slope as tool
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = tool.main(list(argv))
            except SystemExit as e:
                code = e.code
        return code, out.getvalue(), err.getvalue()

    def test_simulate_demod_sweep(self):
        with tempfile.TemporaryDirectory() as d:
            cap, wav = pathlib.Path(d) / "c.txt", pathlib.Path(d) / "o.wav"
            code, out, err = self.run_cli("simulate", str(cap), "--offset-hz", "-5000", "--seconds", "0.3")
            self.assertEqual(code, 0, err)
            self.assertIn("no bench evidence", out)
            code, out, err = self.run_cli("demod", str(cap), "--wav", str(wav), "--tone-hz", "1000")
            self.assertEqual(code, 0, err)
            rep = json.loads(out)
            self.assertGreater(rep["tone_snr_db"], 30)
            self.assertEqual(rep["source"], "simulation")
            self.assertTrue(wav.is_file())
            code, _, err = self.run_cli("simulate", str(cap), "--offset-hz", "0")
            self.assertNotEqual(code, 0)                      # exists, no --force
            planted = pathlib.Path(d) / "c.txt.part"          # a fixed temp name is never used
            planted.symlink_to(pathlib.Path(d) / "victim")
            self.assertEqual(self.run_cli("simulate", str(cap), "--offset-hz", "0", "--seconds", "0.05",
                                          "--force")[0], 0)
            self.assertFalse((pathlib.Path(d) / "victim").exists())
            self.assertEqual([p.name for p in pathlib.Path(d).glob(".c.txt.*.part")], [])
            files = []
            for f in range(-9000, 9001, 1500):
                p = pathlib.Path(d) / f"s{f}.txt"
                self.assertEqual(self.run_cli("simulate", str(p), "--offset-hz", str(f), "--carrier",
                                              "--seconds", "0.02")[0], 0)
                files.append(str(p))
            code, out, err = self.run_cli("sweep", *files)
            self.assertEqual(code, 0, err)
            self.assertEqual(len(json.loads(out)["points"]), 13)

    def test_refuses_device_paths(self):
        code, _, err = self.run_cli("demod", "/dev/ttyUSB0")
        self.assertNotEqual(code, 0)
        code, _, _ = self.run_cli("simulate", "/dev/null", "--offset-hz", "0", "--force")
        self.assertNotEqual(code, 0)

    def test_no_serial_or_radio_imports(self):
        for path in (ROOT / "tools" / "rssi_slope.py", ROOT / "src" / "borg" / "ear" / "rssi_slope.py"):
            names = set()
            for node in ast.walk(ast.parse(path.read_text())):
                if isinstance(node, ast.Import):
                    names |= {a.name.split(".")[0] for a in node.names}
                elif isinstance(node, ast.ImportFrom) and node.module:
                    names.add(node.module.split(".")[0])
            self.assertFalse(names & {"serial", "usb", "socket", "subprocess", "hid"}, path)


if __name__ == "__main__":
    unittest.main()
