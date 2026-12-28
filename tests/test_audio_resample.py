# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Downmix and decimation (#9). Synthetic tones only."""
import math
import pathlib
import sys
import unittest
from array import array

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
from borg.audio import sim  # noqa: E402
from borg.audio.resample import Decimator, downmix  # noqa: E402


def tone(freq, rate, n, amp=10000, start=0):
    return sim.pcm16(round(amp * math.sin(2 * math.pi * freq * (start + i) / rate)) for i in range(n))


def values(b):
    a = array("h")
    a.frombytes(b)
    if sys.byteorder != "little":
        a.byteswap()
    return list(a)


def rms(v):
    return math.sqrt(sum(x * x for x in v) / len(v)) if v else 0.0


class ResampleTests(unittest.TestCase):
    def test_downmix(self):
        self.assertEqual(values(downmix(sim.pcm16([100, 300, -100, -301]), 2)), [200, -200])
        self.assertEqual(downmix(sim.pcm16([1, 2, 3]), 1), sim.pcm16([1, 2, 3]))
        for bad in ((sim.pcm16([1, 2, 3]), 2), (b"\x00", 1), ([1, 2], 2), (sim.pcm16([1, 2]), 0)):
            with self.subTest(bad), self.assertRaises(ValueError):
                downmix(*bad)

    def test_passband_kept_and_alias_removed(self):
        d = Decimator(3)                                   # 48 kHz -> 16 kHz
        n = 4800
        keep = values(d.process(tone(1000, 48000, n)))[200:]
        self.assertEqual(len(keep) + 200, n // 3)
        self.assertAlmostEqual(rms(keep), 10000 / math.sqrt(2), delta=150)   # 1 kHz passes
        d = Decimator(3)
        gone = values(d.process(tone(12000, 48000, n)))[200:]            # above 8 kHz Nyquist
        self.assertLess(rms(gone), 10000 / math.sqrt(2) * 0.01)          # at least 40 dB down

    def test_factor_six_suppresses_above_new_nyquist(self):
        n = 9600
        keep = values(Decimator(6).process(tone(1000, 48000, n)))[200:]
        self.assertAlmostEqual(rms(keep), 10000 / math.sqrt(2), delta=150)
        gone = values(Decimator(6).process(tone(5000, 48000, n)))[200:]    # above 4 kHz Nyquist
        self.assertLess(rms(gone), 10000 / math.sqrt(2) * 0.01)

    def test_transition_band_is_partial(self):
        # 9 kHz after 48 -> 16 kHz lies in the transition band: suppressed, but < 40 dB (documented)
        v = values(Decimator(3).process(tone(9000, 48000, 9600)))[200:]
        ratio = rms(v) / (10000 / math.sqrt(2))
        self.assertTrue(0.01 < ratio < 0.05, ratio)

    def test_split_independent(self):
        x = tone(700, 48000, 3000)
        whole = Decimator(6).process(x)
        d = Decimator(6)
        cuts = [0, 2 * 37, 2 * 480, 2 * 481, 2 * 1999, 6000]
        parts = b"".join(d.process(x[a:b]) for a, b in zip(cuts, cuts[1:]))
        self.assertEqual(parts, whole)

    def test_clipping_and_factor_one(self):
        loud = sim.pcm16([32767, -32768] * 200)
        out = values(Decimator(2).process(loud))
        self.assertTrue(all(-32768 <= v <= 32767 for v in out))
        x = tone(500, 8000, 100)
        self.assertEqual(Decimator(1).process(x), x)

    def test_config_and_input_checks(self):
        for bad in (0, 13, True, 2.0):
            with self.subTest(bad), self.assertRaises(ValueError):
                Decimator(bad)
        for bad in (4, 1, True):
            with self.subTest(taps=bad), self.assertRaises(ValueError):
                Decimator(3, taps=bad)
        with self.assertRaises(ValueError):
            Decimator(3).process([1, 2, 3])
        self.assertEqual(Decimator(3).delay_samples, 24)
        d = Decimator(1, taps=49)
        self.assertEqual((d.taps, d.delay_samples), (1, 0))


if __name__ == "__main__":
    unittest.main()
