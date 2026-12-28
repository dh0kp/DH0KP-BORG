# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""CW to and from WAV files (#20): roundtrip through a real file, files only."""
import ast
import contextlib
import importlib.util
import io
import os
import pathlib
import tempfile
import unittest
import wave

ROOT = pathlib.Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("cw_wav", ROOT / "tools" / "cw_wav.py")
W = importlib.util.module_from_spec(spec)
spec.loader.exec_module(W)


class CwWavTests(unittest.TestCase):
    def setUp(self):
        self._d = tempfile.TemporaryDirectory()
        self.d = pathlib.Path(self._d.name)

    def tearDown(self):
        self._d.cleanup()

    def test_roundtrip_through_a_file(self):
        cases = ((12, None, 550, 16000), (20, None, 700, 16000), (25, None, 600, 8000),
                 (30, None, 800, 16000), (18, 10, 700, 16000), (20, 12, 650, 8000))
        for wpm, eff, pitch, rate in cases:
            with self.subTest(wpm=wpm, eff=eff, pitch=pitch, rate=rate):
                f = self.d / f"t{wpm}_{eff}_{rate}.wav"
                info = W.encode("CQ DE DB0XX 5NN", f, wpm=wpm, effective_wpm=eff, pitch=pitch, rate=rate)
                with wave.open(str(f), "rb") as w:
                    self.assertEqual((w.getnchannels(), w.getsampwidth(), w.getframerate()), (1, 2, rate))
                    self.assertAlmostEqual(w.getnframes() / rate, info["seconds"], delta=0.001)
                r = W.decode(f)
                self.assertEqual(r["text"], "CQ DE DB0XX 5NN")
                self.assertEqual((r["unknown"], r["status"]), (0, "candidate"))
                self.assertAlmostEqual(r["pitch_hz"], pitch, delta=25)
                self.assertAlmostEqual(r["wpm"], wpm, delta=wpm * 0.1)

    def test_level_and_ramp(self):
        f = self.d / "q.wav"
        W.encode("E", f, level=0.25, ramp_ms=5)
        with wave.open(str(f), "rb") as w:
            import array
            a = array.array("h")
            a.frombytes(w.readframes(w.getnframes()))
        self.assertLessEqual(max(abs(v) for v in a), round(0.25 * 32767))
        first = next(i for i, v in enumerate(a) if v)            # soft start: no click
        self.assertLess(abs(a[first]), 0.25 * 32767 * 0.05)

    def test_refuses_devices_and_system_paths(self):
        for p in ("/dev/null", "/dev/snd/pcmC1D0p", "/dev/x.wav", "/proc/self/x.wav", "/sys/x.wav"):
            with self.subTest(p=p), self.assertRaises(W.PathRefused):
                W.encode("E", p)
        link = self.d / "link.wav"
        os.symlink("/dev/null", link)
        with self.assertRaises(W.PathRefused):
            W.encode("E", link)                              # a link into /dev is still /dev
        (self.d / "dir.wav").mkdir()
        with self.assertRaises(W.PathRefused):
            W.encode("E", self.d / "dir.wav")
        with self.assertRaises(W.PathRefused):
            W.encode("E", self.d / "out.raw")
        with self.assertRaises(W.PathRefused):
            W.decode(self.d / "missing.wav")

    def test_decode_needs_mono_pcm16_at_a_known_rate(self):
        f = self.d / "s.wav"
        with wave.open(str(f), "wb") as w:
            w.setnchannels(2)
            w.setsampwidth(2)
            w.setframerate(16000)
            w.writeframes(b"\0\0\0\0" * 100)
        with self.assertRaises(ValueError):
            W.decode(f)
        with wave.open(str(f), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(44100)
            w.writeframes(b"\0\0" * 100)
        with self.assertRaises(ValueError):
            W.decode(f)

    def test_existing_file_needs_force(self):
        f = self.d / "x.wav"
        W.encode("E", f)
        with self.assertRaises(W.PathRefused):
            W.encode("T", f)
        self.assertEqual(W.decode(f)["text"], "E")             # untouched
        W.encode("T", f, force=True)
        self.assertEqual(W.decode(f)["text"], "T")

    def test_force_is_atomic(self):
        f = self.d / "a.wav"
        W.encode("E", f)
        before = f.read_bytes()
        with self.assertRaises(W.morse.MorseError):
            W.encode("E", f, force=True, wpm=0)                 # fails before anything is written
        self.assertEqual(f.read_bytes(), before)
        orig = W.wave.open

        def broken(fh, mode):
            if mode == "wb":
                raise OSError("disk full")
            return orig(fh, mode)
        W.wave.open = broken
        try:
            with self.assertRaises(OSError):
                W.encode("T", f, force=True)
        finally:
            W.wave.open = orig
        self.assertEqual(f.read_bytes(), before)                  # old file kept whole
        self.assertEqual(sorted(x.name for x in self.d.iterdir()), ["a.wav"])   # no temp file left

    def test_no_force_never_overwrites_a_file_that_appears(self):
        f = self.d / "race.wav"
        orig = W.wave.open

        def sneaky(fh, mode):                 # another writer creates f while we write
            if mode == "wb" and not f.exists():
                f.write_bytes(b"theirs")
            return orig(fh, mode)
        W.wave.open = sneaky
        try:
            with self.assertRaises(W.PathRefused):
                W.encode("E", f)
        finally:
            W.wave.open = orig
        self.assertEqual(f.read_bytes(), b"theirs")
        self.assertEqual(sorted(x.name for x in self.d.iterdir()), ["race.wav"])

    def test_a_foreign_temp_file_is_left_alone(self):
        f = self.d / "b.wav"
        foreign = self.d / f".b.wav.{os.getpid()}.tmp"           # the old fixed name
        foreign.write_bytes(b"not mine")
        W.encode("E", f)
        self.assertEqual(foreign.read_bytes(), b"not mine")
        self.assertEqual(W.decode(f)["text"], "E")

    def test_never_writes_through_a_symlink(self):
        target = self.d / "target.wav"
        target.write_bytes(b"keep")
        link = self.d / "l.wav"
        os.symlink(target, link)
        for force in (False, True):
            with self.assertRaises(W.PathRefused):
                W.encode("E", link, force=force)
        self.assertEqual(target.read_bytes(), b"keep")
        with self.assertRaises(W.PathRefused):
            W.decode(link)                                     # O_NOFOLLOW on read too

    def test_fifo_is_refused_without_blocking(self):
        fifo = self.d / "f.wav"
        os.mkfifo(fifo)
        with self.assertRaises(W.PathRefused):
            W.decode(fifo)
        with self.assertRaises(W.PathRefused):
            W.encode("E", fifo, force=True)

    def test_broken_or_huge_files(self):
        for name, data in (("empty.wav", b""), ("cut.wav", b"RIFF\x10\0\0\0WAVE"), ("junk.wav", b"x" * 100)):
            f = self.d / name
            f.write_bytes(data)
            with self.subTest(name=name), self.assertRaises(ValueError):
                W.decode(f)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(W.main(["decode", str(self.d / "empty.wav")]), 2)
        self.assertIn("not a valid WAV", err.getvalue())
        big = self.d / "big.wav"
        with open(big, "wb") as fh:
            fh.truncate(W.MAX_BYTES + 1)
        with self.assertRaises(W.PathRefused):
            W.decode(big)

    def test_cli(self):
        f = self.d / "c.wav"
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(W.main(["encode", "TEST", str(f), "--wpm", "22"]), 0)
            self.assertEqual(W.main(["decode", str(f)]), 0)
        self.assertIn("TEST  (candidate", out.getvalue())
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(W.main(["encode", "TEST", "/dev/null"]), 2)
            self.assertEqual(W.main(["encode", "TEST", str(f), "--wpm", "0", "--force"]), 2)
            self.assertEqual(W.main(["encode", "TEST", str(f)]), 2)          # exists, no --force
        self.assertIn("refused", err.getvalue())

    def test_no_audio_device_or_tx_path(self):
        src = (ROOT / "tools/cw_wav.py").read_text()
        tree = ast.parse(src)
        mods = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
        mods |= {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        self.assertEqual(mods, {"__future__", "argparse", "json", "os", "pathlib", "stat", "struct", "sys", "wave",
                                "borg.academy", "borg.ear.cw"})
        for word in ("radio_tx", "alsa", "serial", "ptt", "Playback"):
            self.assertNotIn(word, src.replace("no PTT", ""), word)


if __name__ == "__main__":
    unittest.main()
