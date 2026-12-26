# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""AFSK1200 receiver (#46): samples/WAV -> AX.25 UI frames. Receive only.

Checked against our own encoder (with noise, level, offset, 44.1 kHz) and, on
the hosted CI runner, against WAV files written by Dire Wolf's gen_packets
(distribution package, ADR-0005).
"""
import math
import pathlib
import random
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg.packet import ax25, demod  # noqa: E402

F1 = ax25.Frame(src="Q0TEST", dest="APZBRG", src_ssid=7, info=b">BORG synthetic frame one")
F2 = ax25.Frame(src="Q1TEST", dest="APZBRG", info=b">second synthetic frame, 0123456789")


def audio(frames, rate=48000, gap_bits=60):
    bits = []
    for f in frames:
        bits += ax25.hdlc_bits(ax25.frame_bytes(f), 30, 3) + [1] * gap_bits
    return ax25.afsk1200(bits, sample_rate=rate)


def audio_fractional(frame, rate=44100, baud=ax25.BAUD):
    """Phase-continuous AFSK with a non-integer number of samples per bit; `baud` may
    deviate from 1200 to model a sender whose clock is off."""
    bits = ax25.hdlc_bits(ax25.frame_bytes(frame), 30, 3)
    out, tone, phase, t_bit = [], True, 0.0, 0.0
    spb = rate / baud
    for b in bits:
        if b == 0:
            tone = not tone
        t_bit += spb
        while len(out) < round(t_bit):
            out.append(round(12000 * math.sin(phase)))
            phase += 2 * math.pi * (ax25.MARK_HZ if tone else ax25.SPACE_HZ) / rate
    return out


class DemodTests(unittest.TestCase):
    def test_clean_single_frame(self):
        st = demod.DecodeStats()
        self.assertEqual(demod.decode_samples(audio([F1]), 48000, st), [F1])
        self.assertEqual((st.frames, st.bad_fcs), (1, 0))

    def test_two_frames(self):
        self.assertEqual(demod.decode_samples(audio([F1, F2]), 48000), [F1, F2])

    def test_noise_level_offset_and_polarity(self):
        rng = random.Random(4)
        base = audio([F1, F2])
        for name, s in (("noise", [x + int(rng.gauss(0, 2500)) for x in base]),
                        ("quiet", [x // 40 for x in base]),
                        ("offset", [0] * 173 + base),
                        ("inverted", [-x for x in base]),
                        ("dc", [x + 3000 for x in base])):
            with self.subTest(case=name):
                self.assertEqual(demod.decode_samples(s, 48000), [F1, F2])

    def test_44k1_fractional_bit_clock(self):
        self.assertEqual(demod.decode_samples(audio_fractional(F2), 44100), [F2])

    def test_sender_clock_off_by_one_percent(self):
        long = ax25.Frame(src="Q2TEST", dest="APZBRG", info=bytes(range(32, 127)) * 2)
        for baud in (1188.0, 1212.0):
            with self.subTest(baud=baud):
                self.assertEqual(demod.decode_samples(audio_fractional(long, 48000, baud),
                                                      48000), [long])

    def test_other_rates(self):
        for rate in (9600, 22050, 24000):
            with self.subTest(rate=rate):
                s = audio_fractional(F1, rate) if rate % 1200 else audio([F1], rate)
                self.assertEqual(demod.decode_samples(s, rate), [F1])

    def test_bad_fcs_counted_never_returned(self):
        raw = bytearray(ax25.frame_bytes(F1))
        raw[20] ^= 0x01
        s = ax25.afsk1200(ax25.hdlc_bits(bytes(raw), 30, 3) + [1] * 60)
        st = demod.DecodeStats()
        self.assertEqual(demod.decode_samples(s, 48000, st), [])
        self.assertEqual(st.bad_fcs, 1)

    def test_silence_and_noise_give_nothing(self):
        rng = random.Random(9)
        for s in ([0] * 48000, [int(rng.gauss(0, 4000)) for _ in range(48000)]):
            st = demod.DecodeStats()
            self.assertEqual(demod.decode_samples(s, 48000, st), [])
            self.assertEqual(st.frames, 0)

    def test_parse_ui_checks(self):
        self.assertEqual(demod.parse_ui(ax25.frame_bytes(F1)), F1)
        with self.assertRaises(ax25.Ax25Error):
            demod.parse_ui(b"\x00" * 10)
        body = bytearray(ax25.frame_bytes(F1)[:-2])
        body[14] = 0x13                       # not UI
        bad = bytes(body) + ax25.crc16_x25(bytes(body)).to_bytes(2, "little")
        with self.assertRaises(ax25.Ax25Error):
            demod.parse_ui(bad)

    def test_wav_round_trip(self):
        with tempfile.TemporaryDirectory() as d:
            p = str(pathlib.Path(d) / "x.wav")
            ax25.write_wav(p, audio([F1, F2]))
            self.assertEqual(demod.decode_wav(p), [F1, F2])

    def test_rate_checked(self):
        with self.assertRaises(ValueError):
            demod.decode_samples([0], 8000)


class GenPacketsTests(unittest.TestCase):
    """Independent signal source: Dire Wolf gen_packets (distribution package, CI only)."""

    def setUp(self):
        self.exe = shutil.which("gen_packets")
        if not self.exe:
            self.skipTest("gen_packets (direwolf) not installed; runs on the hosted CI runner")

    def gen(self, lines, *opts):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        src, wav = pathlib.Path(d) / "in.txt", pathlib.Path(d) / "out.wav"
        src.write_text("\n".join(lines) + "\n")
        r = subprocess.run([self.exe, *opts, "-o", str(wav), str(src)], capture_output=True,
                           text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return str(wav)

    # Observed in CI with direwolf 1.8.1: gen_packets keeps the line end of its input
    # file in the info field, so each frame carries a trailing "\n". The expected
    # frames below say so explicitly instead of stripping it.
    @staticmethod
    def as_sent(f):
        return ax25.Frame(src=f.src, dest=f.dest, info=f.info + b"\n", src_ssid=f.src_ssid,
                          dest_ssid=f.dest_ssid)

    def test_decodes_gen_packets_44k1(self):
        wav = self.gen([F1.tnc2(), F2.tnc2()])
        self.assertEqual(demod.decode_wav(wav), [self.as_sent(F1), self.as_sent(F2)])

    def test_decodes_gen_packets_48k(self):
        wav = self.gen([F1.tnc2()], "-r", "48000")
        self.assertEqual(demod.decode_wav(wav), [self.as_sent(F1)])


if __name__ == "__main__":
    unittest.main()
