# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""AX.25 UI -> AFSK1200 WAV (#46 PoC 3). Files only, no audio output, no PTT.

Two independent checks: a small demodulator in this test (self-consistency), and
Dire Wolf's `atest` from the distribution package on the hosted CI runner
(ADR-0005), skipped where it is not installed.
"""
import math
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest
import wave

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg.packet import ax25  # noqa: E402

FRAME = ax25.Frame(src="Q0TEST", dest="APZBRG", src_ssid=7,
                   info=b">BORG synthetic test frame, no transmission")


def demodulate(samples, rate=48000):
    """Bit decisions by correlation at mark/space over each (aligned) bit period."""
    spb = rate // ax25.BAUD
    bits, last_mark = [], True
    for k in range(0, len(samples) - spb + 1, spb):
        chunk = samples[k:k + spb]

        def energy(f):
            c = sum(x * math.cos(2 * math.pi * f * i / rate) for i, x in enumerate(chunk))
            s = sum(x * math.sin(2 * math.pi * f * i / rate) for i, x in enumerate(chunk))
            return c * c + s * s
        mark = energy(ax25.MARK_HZ) > energy(ax25.SPACE_HZ)
        bits.append(1 if mark == last_mark else 0)   # NRZI decode
        last_mark = mark
    return bits


def deframe(bits):
    """Find frames between flags, remove stuffed zeros, return byte strings."""
    flag = [(ax25.FLAG >> i) & 1 for i in range(8)]
    frames, i, n = [], 0, len(bits)
    while i <= n - 8:
        if bits[i:i + 8] != flag:
            i += 1
            continue
        j = i + 8
        while bits[j:j + 8] == flag:
            j += 8
        start, ones, out = j, 0, []
        while j < n and bits[j:j + 8] != flag:
            b = bits[j]
            if ones == 5:
                if b != 0:
                    break
                ones = 0
                j += 1
                continue
            out.append(b)
            ones = ones + 1 if b else 0
            j += 1
        if j > start and len(out) % 8 == 0 and out:
            frames.append(bytes(sum(out[k + i2] << i2 for i2 in range(8))
                                for k in range(0, len(out), 8)))
        i = j
    return frames


class Ax25Tests(unittest.TestCase):
    def test_crc_reference_value(self):
        # CRC-16/X.25 check value for "123456789" is 0x906E.
        self.assertEqual(ax25.crc16_x25(b"123456789"), 0x906E)

    def test_address_encoding(self):
        a = ax25.encode_address("Q0TEST", 7, last=True)
        self.assertEqual(len(a), 7)
        self.assertEqual(ax25.decode_address(a), ("Q0TEST", 7, True))
        self.assertEqual(ax25.decode_address(ax25.encode_address("AB"))[0], "AB")
        for bad in ("q0test", "TOOLONG", "", "Q0-TS", 7):
            with self.subTest(call=bad), self.assertRaises(ax25.Ax25Error):
                ax25.encode_address(bad)
        with self.assertRaises(ax25.Ax25Error):
            ax25.encode_address("Q0TEST", 16)

    def test_bit_stuffing(self):
        bits = ax25.hdlc_bits(b"\xff", preamble_flags=1, tail_flags=1)
        body = bits[8:-8]
        self.assertEqual(body, [1, 1, 1, 1, 1, 0, 1, 1, 1])
        # no six ones anywhere outside flags
        payload_bits = ax25.hdlc_bits(ax25.frame_bytes(FRAME), 1, 1)[8:-8]
        self.assertNotIn("111111", "".join(map(str, payload_bits)))

    def test_frame_layout_and_fcs(self):
        b = ax25.frame_bytes(FRAME)
        self.assertEqual(b[14:16], bytes([0x03, 0xF0]))
        self.assertEqual(int.from_bytes(b[-2:], "little"), ax25.crc16_x25(b[:-2]))

    def test_self_demodulation_round_trip(self):
        samples = ax25.afsk1200(ax25.hdlc_bits(ax25.frame_bytes(FRAME), 8, 2))
        frames = deframe(demodulate(samples))
        self.assertIn(ax25.frame_bytes(FRAME), frames)
        f = frames[frames.index(ax25.frame_bytes(FRAME))]
        self.assertEqual(ax25.crc16_x25(f[:-2]), int.from_bytes(f[-2:], "little"))
        self.assertEqual(ax25.decode_address(f[7:14])[:2], ("Q0TEST", 7))

    def test_phase_continuity(self):
        samples = ax25.afsk1200([0, 1, 0, 0, 1, 1, 0], amplitude=10000)
        jumps = max(abs(a - b) for a, b in zip(samples, samples[1:]))
        # max step of a 2200 Hz sine at 48 kHz with amplitude 10000 is about 2880
        self.assertLess(jumps, 3000)

    def test_input_checks(self):
        with self.assertRaises(ax25.Ax25Error):
            ax25.Frame("Q0TEST", "APZBRG", b"x" * 257)
        with self.assertRaises(ax25.Ax25Error):
            ax25.afsk1200([1], sample_rate=44101)
        with self.assertRaises(ax25.Ax25Error):
            ax25.hdlc_bits(b"x", preamble_flags=0)

    def test_wav_file(self):
        with tempfile.TemporaryDirectory() as d:
            p = str(pathlib.Path(d) / "f.wav")
            samples = ax25.afsk1200(ax25.hdlc_bits(ax25.frame_bytes(FRAME)))
            ax25.write_wav(p, samples)
            with wave.open(p) as w:
                self.assertEqual((w.getnchannels(), w.getsampwidth(), w.getframerate()),
                                 (1, 2, 48000))
                self.assertEqual(w.getnframes(), len(samples))


class DireWolfAtestTests(unittest.TestCase):
    """Independent decode by Dire Wolf's `atest` (distribution package, CI only)."""

    def setUp(self):
        self.exe = shutil.which("atest")
        if not self.exe:
            self.skipTest("atest (direwolf) not installed; runs on the hosted CI runner")

    def decode(self, samples):
        with tempfile.TemporaryDirectory() as d:
            p = str(pathlib.Path(d) / "frame.wav")
            ax25.write_wav(p, samples)
            r = subprocess.run([self.exe, p], capture_output=True, text=True, timeout=60)
        return r

    def test_atest_decodes_our_frame(self):
        r = self.decode(ax25.afsk1200(ax25.hdlc_bits(ax25.frame_bytes(FRAME))))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(FRAME.tnc2(), r.stdout, r.stdout)

    def test_atest_rejects_corrupted_fcs(self):
        b = bytearray(ax25.frame_bytes(FRAME))
        b[-1] ^= 0xFF
        r = self.decode(ax25.afsk1200(ax25.hdlc_bits(bytes(b))))
        self.assertNotIn(FRAME.tnc2(), r.stdout, r.stdout)


if __name__ == "__main__":
    unittest.main()
