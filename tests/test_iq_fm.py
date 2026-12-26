# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Recorded IQ files -> NBFM -> AFSK1200 -> AX.25 (#46 PoC "recorded IQ source").
Files and synthetic signals only; no SDR, no audio device, no transmitter.
Cross-checked with Dire Wolf on the hosted CI runner (ADR-0005)."""
import math
import pathlib
import random
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg import iq  # noqa: E402
from borg.packet import ax25, decode_samples, demod  # noqa: E402

F = ax25.Frame(src="Q0TEST", dest="APZBRG", src_ssid=3, info=b">BORG IQ chain, synthetic")
IQ_RATE, AUDIO_RATE, DEV = 96000, 48000, 3000.0


def upsample2(x):
    """Linear-interpolation 2x upsampling (test helper)."""
    out = []
    for a, b in zip(x, x[1:] + x[-1:]):
        out += (a, (a + b) / 2)
    return out


def frame_iq(frame=F, offset_hz=0.0, noise=0.0, seed=1):
    audio = ax25.afsk1200(ax25.hdlc_bits(ax25.frame_bytes(frame), 30, 3) + [1] * 60, AUDIO_RATE)
    unit = [0.0] * 2400 + iq.pcm16_to_unit(audio)
    sig = iq.fm_modulate(upsample2(unit), IQ_RATE, DEV, offset_hz=offset_hz)
    rng = random.Random(seed)
    return [z + complex(rng.gauss(0, noise), rng.gauss(0, noise)) for z in sig] if noise else sig


class IqFileTests(unittest.TestCase):
    def test_round_trip_all_formats(self):
        rng = random.Random(2)
        z = [complex(rng.uniform(-1, 1), rng.uniform(-1, 1)) for _ in range(500)]
        tol = {"cu8": 1 / 127.5, "cs16": 1 / 32768, "cf32": 1e-6}
        with tempfile.TemporaryDirectory() as d:
            for fmt in iq.FORMATS:
                with self.subTest(fmt=fmt):
                    p = str(pathlib.Path(d) / f"x.{fmt}")
                    iq.write_iq(p, z, fmt)
                    back = iq.read_iq(p, fmt)
                    self.assertEqual(len(back), len(z))
                    self.assertLessEqual(max(abs(a - b) for a, b in zip(z, back)), tol[fmt] * 1.5)

    def test_cu8_byte_layout(self):
        with tempfile.TemporaryDirectory() as d:
            p = str(pathlib.Path(d) / "x.cu8")
            iq.write_iq(p, [complex(1, -1), 0j], "cu8")
            self.assertEqual(pathlib.Path(p).read_bytes(), bytes([255, 0, 128, 128]))
            pathlib.Path(p).write_bytes(bytes([255, 0, 128, 128, 7]))   # odd trailing byte
            self.assertEqual(len(iq.read_iq(p, "cu8")), 2)

    def test_checks(self):
        self.assertEqual(iq.MAX_SAMPLES, 4_000_000)    # documented limit (~40 s at 96 kHz)
        with self.assertRaises(ValueError):
            iq.read_iq("/nonexistent", "wav")
        for n, c in ((4, 0.1), (1, 0.1), (31, 0.0), (31, 0.5)):
            with self.subTest(n=n, c=c), self.assertRaises(ValueError):
                iq.lowpass_taps(n, c)
        with self.assertRaises(ValueError):
            iq.iq_to_pcm16([0j], 96000, decim=7, deviation_hz=DEV)
        with self.assertRaises(ValueError):
            iq.fm_demod([0j], 48000, 0)

    def test_size_limits_and_bad_floats(self):
        # The limit is lowered for this test (the logic is the same): building 4 M
        # Python complex values cost ~0.5 GB RAM on a shared 3.8 GB host (review of #84).
        import struct
        limit = mock.patch("borg.iq.io.MAX_SAMPLES", 1000)
        limit.start()
        self.addCleanup(limit.stop)
        self.assertEqual(iq.io.MAX_SAMPLES, 1000)
        with tempfile.TemporaryDirectory() as d:
            p = pathlib.Path(d) / "x.cf32"
            p.write_bytes(struct.pack("<4f", 0.5, 0.5, 0.25, -0.25))
            self.assertEqual(len(iq.read_iq(str(p), "cf32", max_samples=1)), 1)
            for bad in (0, -1, iq.io.MAX_SAMPLES + 1, True, 1.5):
                with self.subTest(max_samples=bad), self.assertRaises(ValueError):
                    iq.read_iq(str(p), "cf32", max_samples=bad)
            for bad in (float("nan"), float("inf"), float("-inf")):
                p.write_bytes(struct.pack("<2f", 0.1, bad))
                with self.subTest(value=bad), self.assertRaisesRegex(ValueError, "finite"):
                    iq.read_iq(str(p), "cf32")
            p.write_bytes(struct.pack("<2f", 2.5, -3.0))       # gain above full scale is fine
            self.assertEqual(iq.read_iq(str(p), "cf32"), [complex(2.5, -3.0)])
            big = pathlib.Path(d) / "big.cu8"
            with open(big, "wb") as f:                      # sparse file, no real disk use
                f.truncate((iq.io.MAX_SAMPLES + 1) * 2)
            with self.assertRaisesRegex(ValueError, "more than"):
                iq.read_iq(str(big), "cu8")
            exact = pathlib.Path(d) / "exact.cu8"                # exactly MAX_SAMPLES + 1 byte
            with open(exact, "wb") as f:
                f.truncate(iq.io.MAX_SAMPLES * 2 + 1)
            self.assertEqual(len(iq.read_iq(str(exact), "cu8")), iq.io.MAX_SAMPLES)
            self.assertEqual(len(iq.read_iq(str(big), "cu8", max_samples=10)), 10)

    def test_more_checks(self):
        for decim in (0, -2, 1.5, True):
            with self.subTest(decim=decim), self.assertRaises(ValueError):
                iq.iq_to_pcm16([0j], 96000, decim=decim, deviation_hz=DEV)
        for rate in (True, 0, 96000.0):
            with self.subTest(iq_rate=rate), self.assertRaises(ValueError):
                iq.iq_to_pcm16([0j], rate, decim=1, deviation_hz=DEV)
        with self.assertRaises(ValueError):
            iq.pcm16_to_unit([1, 2], peak=0)
        self.assertEqual(iq.pcm16_to_unit([100, -50], peak=200), [0.5, -0.25])


class DspTests(unittest.TestCase):
    def test_discriminator_against_known_phase_steps(self):
        # Independent of fm_modulate: hand-made IQ with a constant phase step of
        # 2*pi*f/rate must read as f/deviation.
        rate, f = 48000, 1500.0
        step = 2 * math.pi * f / rate
        x = [complex(math.cos(step * i), math.sin(step * i)) for i in range(200)]
        out = iq.fm_demod(x, rate, DEV)
        self.assertTrue(all(abs(v - f / DEV) < 1e-9 for v in out[1:]))

    def test_fm_tone_round_trip(self):
        rate, f = 48000, 1000.0
        audio = [0.5 * math.sin(2 * math.pi * f * i / rate) for i in range(4800)]
        back = iq.fm_demod(iq.fm_modulate(audio, rate, DEV), rate, DEV)
        err = max(abs(a - b) for a, b in zip(audio[1:], back[1:]))
        self.assertLess(err, 0.02)

    def test_demod_sign_and_scale(self):
        rate = 48000
        up = iq.fm_demod(iq.fm_modulate([1.0] * 100, rate, DEV), rate, DEV)
        self.assertAlmostEqual(sum(up[1:]) / 99, 1.0, places=3)     # +deviation -> +1
        down = iq.fm_demod(iq.fm_modulate([-1.0] * 100, rate, DEV), rate, DEV)
        self.assertAlmostEqual(sum(down[1:]) / 99, -1.0, places=3)

    def test_decimation_suppresses_aliases(self):
        # a tone at 30 kHz (96 kHz rate) would alias to 18 kHz after naive /2
        x = [complex(math.cos(2 * math.pi * 30000 * i / IQ_RATE),
                     math.sin(2 * math.pi * 30000 * i / IQ_RATE)) for i in range(2400)]
        inband = [complex(math.cos(2 * math.pi * 2000 * i / IQ_RATE),
                          math.sin(2 * math.pi * 2000 * i / IQ_RATE)) for i in range(2400)]
        alias = abs(sum(abs(v) ** 2 for v in iq.decimate(x, 2)[50:]) / 1150)
        keep = abs(sum(abs(v) ** 2 for v in iq.decimate(inband, 2)[50:]) / 1150)
        self.assertLess(alias, 0.01)          # at least 20 dB down
        self.assertGreater(keep, 0.9)

    def test_lowpass_unity_dc(self):
        self.assertAlmostEqual(sum(iq.lowpass_taps(33, 0.2)), 1.0)


class ChainTests(unittest.TestCase):
    def decode(self, sig, fmt=None):
        if fmt:
            with tempfile.TemporaryDirectory() as d:
                p = str(pathlib.Path(d) / f"rec.{fmt}")
                iq.write_iq(p, sig, fmt)
                sig = iq.read_iq(p, fmt)
        pcm, rate = iq.iq_to_pcm16(sig, IQ_RATE, decim=2, deviation_hz=DEV)
        self.assertEqual(rate, AUDIO_RATE)
        return decode_samples(pcm, rate)

    def test_clean_iq_to_frame(self):
        self.assertEqual(self.decode(frame_iq()), [F])

    def test_via_files_noise_and_mistuning(self):
        for fmt, off, noise in (("cu8", 600.0, 0.05), ("cs16", -900.0, 0.08),
                                ("cf32", 0.0, 0.1)):
            with self.subTest(fmt=fmt, offset=off, noise=noise):
                self.assertEqual(self.decode(frame_iq(offset_hz=off, noise=noise), fmt), [F])

    def test_large_mistuning_dc_is_removed(self):
        # 6 kHz off: the discriminator output carries a DC of 2x the deviation; without
        # the DC tracker the audio would clip and the frame would be lost.
        pcm, rate = iq.iq_to_pcm16(frame_iq(offset_hz=6000.0), IQ_RATE, decim=2,
                                   deviation_hz=DEV)
        self.assertEqual(decode_samples(pcm, rate), [F])
        tail = pcm[-2000:]
        self.assertLess(abs(sum(tail) / len(tail)), 2000)

    def test_noise_only_gives_nothing(self):
        rng = random.Random(5)
        sig = [complex(rng.gauss(0, 0.3), rng.gauss(0, 0.3)) for _ in range(48000)]
        self.assertEqual(self.decode(sig), [])


class DireWolfIqTests(unittest.TestCase):
    """Dire Wolf audio -> FM IQ -> BORG demod -> atest and BORG decoder (CI only)."""

    def setUp(self):
        self.gen, self.atest = shutil.which("gen_packets"), shutil.which("atest")
        if not (self.gen and self.atest):
            self.skipTest("direwolf not installed; runs on the hosted CI runner")
        self.d = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.d)

    def test_gen_packets_through_iq(self):
        src, wav = self.d / "in.txt", self.d / "dw.wav"
        src.write_text(F.tnc2() + "\n")
        r = subprocess.run([self.gen, "-r", "48000", "-o", str(wav), str(src)],
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        samples, rate = demod.read_wav(str(wav))
        self.assertEqual(rate, AUDIO_RATE)
        sig = iq.fm_modulate(upsample2([0.0] * 2400 + iq.pcm16_to_unit(samples)), IQ_RATE, DEV,
                             offset_hz=500.0)
        rec = self.d / "rec.cu8"
        iq.write_iq(str(rec), sig, "cu8")
        pcm, arate = iq.iq_to_pcm16(iq.read_iq(str(rec), "cu8"), IQ_RATE, decim=2,
                                    deviation_hz=DEV)
        out = self.d / "demod.wav"
        ax25.write_wav(str(out), pcm, arate)
        r = subprocess.run([self.atest, str(out)], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(F.tnc2(), r.stdout, r.stdout)
        # gen_packets keeps the line end in the info field (see test_afsk_demod)
        self.assertEqual([f.tnc2() for f in decode_samples(pcm, arate)], [F.tnc2() + "\n"])


if __name__ == "__main__":
    unittest.main()
