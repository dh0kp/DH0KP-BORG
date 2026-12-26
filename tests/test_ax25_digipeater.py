# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""AX.25 digipeater paths (#46): encode, parse, demodulate. Files only, no TX,
no digipeating. Cross-checked with Dire Wolf gen_packets/atest on the hosted CI
runner (ADR-0005), skipped elsewhere."""
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg.packet import ax25, demod  # noqa: E402
from borg.packet.ax25 import Digi  # noqa: E402

WIDE = (Digi("WIDE1", 1), Digi("WIDE2", 1))
F_PATH = ax25.Frame(src="Q0TEST", dest="APZBRG", src_ssid=9, path=WIDE,
                    info=b"!5000.00N/00800.00E-BORG synthetic")
F_REP = ax25.Frame(src="Q0TEST", dest="APZBRG",
                   path=(Digi("Q1DIGI", 0, True), Digi("WIDE2", 1)), info=b">via digi")


def audio(*frames):
    bits = []
    for f in frames:
        bits += ax25.hdlc_bits(ax25.frame_bytes(f), 30, 3) + [1] * 60
    return ax25.afsk1200(bits)


class PathTests(unittest.TestCase):
    def test_tnc2(self):
        self.assertEqual(F_PATH.tnc2(),
                         "Q0TEST-9>APZBRG,WIDE1-1,WIDE2-1:!5000.00N/00800.00E-BORG synthetic")
        self.assertEqual(F_REP.tnc2(), "Q0TEST>APZBRG,Q1DIGI*,WIDE2-1:>via digi")
        both = ax25.Frame("Q0TEST", "APZBRG", b"x",
                          path=(Digi("Q1DIGI", 0, True), Digi("Q2DIGI", 0, True)))
        self.assertEqual(both.tnc2(), "Q0TEST>APZBRG,Q1DIGI,Q2DIGI*:x")

    def test_address_bits(self):
        b = ax25.frame_bytes(F_REP)
        self.assertFalse(b[13] & 1)                 # source is not last
        self.assertTrue(b[20] & 0x80)               # H bit of first digi
        self.assertFalse(b[20] & 1)
        self.assertTrue(b[27] & 1)                  # last address bit on final digi
        self.assertFalse(b[27] & 0x80)
        self.assertEqual(b[28:30], bytes([0x03, 0xF0]))
        no_path = ax25.frame_bytes(ax25.Frame("Q0TEST", "APZBRG", b"x"))
        self.assertTrue(no_path[13] & 1)

    def test_parse_round_trip(self):
        for f in (F_PATH, F_REP, ax25.Frame("Q0TEST", "APZBRG", b"x",
                                            path=tuple(Digi(f"Q{i}DIGI", i) for i in range(8)))):
            with self.subTest(f=f.tnc2()):
                self.assertEqual(demod.parse_ui(ax25.frame_bytes(f)), f)

    def test_demodulated(self):
        self.assertEqual(demod.decode_samples(audio(F_PATH, F_REP), 48000), [F_PATH, F_REP])

    def test_invalid_paths(self):
        with self.assertRaises(ax25.Ax25Error):
            ax25.Frame("Q0TEST", "APZBRG", b"x", path=tuple(Digi("WIDE2", 1) for _ in range(9)))
        with self.assertRaises(ax25.Ax25Error):     # repeated after an unrepeated hop
            ax25.Frame("Q0TEST", "APZBRG", b"x", path=(Digi("WIDE1", 1), Digi("Q1DIGI", 0, True)))
        with self.assertRaises(ax25.Ax25Error):
            ax25.Frame("Q0TEST", "APZBRG", b"x", path=["WIDE1-1"])
        with self.assertRaises(ax25.Ax25Error):
            Digi("wide1", 1)

    def _with_fcs(self, body):
        return bytes(body) + ax25.crc16_x25(bytes(body)).to_bytes(2, "little")

    def test_parser_rejects_malformed_address_fields(self):
        # nine digipeaters, built by hand (the encoder refuses them)
        addr = ax25.encode_address("APZBRG") + ax25.encode_address("Q0TEST")
        for i in range(9):
            addr += ax25.encode_address("WIDE2", 1, last=i == 8)
        with self.assertRaises(ax25.Ax25Error):
            demod.parse_ui(self._with_fcs(addr + b"\x03\xf0x"))
        # last-address bit never set: field runs off the end
        addr = ax25.encode_address("APZBRG") + ax25.encode_address("Q0TEST") \
            + ax25.encode_address("WIDE1", 1)
        with self.assertRaises(ax25.Ax25Error):
            demod.parse_ui(self._with_fcs(addr + b"\x03\xf0"))
        # destination marked as last
        with self.assertRaises(ax25.Ax25Error):
            demod.parse_ui(self._with_fcs(ax25.encode_address("APZBRG", last=True)
                                          + ax25.encode_address("Q0TEST", last=True) + b"\x03\xf0"))


class DireWolfPathTests(unittest.TestCase):
    """gen_packets writes, we decode; we write, atest decodes (CI only)."""

    def setUp(self):
        self.gen, self.atest = shutil.which("gen_packets"), shutil.which("atest")
        if not (self.gen and self.atest):
            self.skipTest("direwolf not installed; runs on the hosted CI runner")
        self.d = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.d)

    def test_we_decode_gen_packets_paths(self):
        src, wav = self.d / "in.txt", self.d / "out.wav"
        src.write_text(F_PATH.tnc2() + "\n" + F_REP.tnc2() + "\n")
        r = subprocess.run([self.gen, "-r", "48000", "-o", str(wav), str(src)],
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        got = demod.decode_wav(str(wav))
        # gen_packets keeps the input line end in the info field (see test_afsk_demod)
        self.assertEqual([(f.tnc2(), f.path) for f in got],
                         [(F_PATH.tnc2() + "\n", F_PATH.path), (F_REP.tnc2() + "\n", F_REP.path)])

    def test_atest_decodes_our_paths(self):
        wav = self.d / "ours.wav"
        ax25.write_wav(str(wav), audio(F_PATH, F_REP))
        r = subprocess.run([self.atest, str(wav)], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(F_PATH.tnc2(), r.stdout, r.stdout)
        self.assertIn(F_REP.tnc2(), r.stdout, r.stdout)


if __name__ == "__main__":
    unittest.main()
