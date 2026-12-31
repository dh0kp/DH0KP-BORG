# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""CW receive baseline (#20). Synthetic audio only, rendered by borg.academy.morse."""
import array
import ast
import functools
import pathlib
import random
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg.academy import morse  # noqa: E402
from borg.ear.cw import CwDecoder, goertzel_power, text_of  # noqa: E402

MSG = "CQ CQ DE DL0ABC K"


@functools.lru_cache(maxsize=None)                  # bytes: several tests decode the same audio (#302)
def audio(text, wpm, rate=16000, pitch=700, eff=None, noise=0.0, seed=1, lead_ms=300, tail_ms=600):
    plan = [(False, lead_ms)] + morse.keying_plan(text, morse.Timing(wpm, eff)) + [(False, tail_ms)]
    pcm = morse.tone_pcm16(plan, rate, pitch, 0.5)
    if noise:
        a = array.array("h")
        a.frombytes(pcm)
        r = random.Random(seed)
        pcm = array.array("h", [max(-32768, min(32767, int(v + r.gauss(0, noise * 32767)))) for v in a]).tobytes()
    return pcm


@functools.lru_cache(maxsize=None)
def long_traffic(word, n=60):
    """One decoder fed n words at 30 WPM in one frame: (events before flush, all events).
    Shared by two tests: decoding about 2 min of audio is the slow part (#302)."""
    d = CwDecoder(16000, 700)
    out = d.feed(0, audio(" ".join([word] * n), 30, 16000))
    return tuple(out), tuple(out + d.flush())


def run(pcm, rate, chunk_ms=20, **kw):
    d, ev = _run(pcm, rate, chunk_ms, tuple(sorted(kw.items())))
    return d, list(ev)


@functools.lru_cache(maxsize=None)    # the same audio is decoded by several tests (#302)
def _run(pcm, rate, chunk_ms, kw):
    d = CwDecoder(rate, **dict(kw))
    step = rate * chunk_ms // 1000 * 2
    ev = []
    for i in range(0, len(pcm), step):
        ev += d.feed(i / 2 / rate, pcm[i:i + step])
    return d, tuple(ev + d.flush())


class CwTests(unittest.TestCase):
    def test_roundtrip_speeds_pitches_rates(self):
        for wpm, pitch, rate in ((12, 550, 16000), (15, 700, 16000), (25, 600, 8000), (35, 800, 16000)):
            with self.subTest(wpm=wpm, pitch=pitch, rate=rate):
                d, ev = run(audio(MSG, wpm, rate, pitch), rate)
                self.assertEqual(text_of(ev), MSG)
                self.assertEqual(d.pitch_hz, pitch)                      # estimated
                chars = [e for e in ev if e["kind"] == "char"]
                self.assertTrue(all(e["known"] for e in chars))
                self.assertAlmostEqual(chars[0]["wpm"], wpm, delta=wpm * 0.1)
                self.assertAlmostEqual(chars[0]["t"], 0.3, delta=0.02)   # start of the first C

    def test_speed_change_between_transmissions(self):
        for a, b in ((12, 35), (35, 12)):
            with self.subTest(a=a, b=b):
                pcm = audio(MSG, a, 16000, tail_ms=2500) + audio("DB0XX", b, 16000, lead_ms=0)
                _, ev = run(pcm, 16000)
                self.assertEqual(text_of(ev), MSG + " DB0XX")
                speeds = [e["wpm"] for e in ev if e["kind"] == "char"]
                self.assertAlmostEqual(speeds[0], a, delta=a * 0.1)
                self.assertAlmostEqual(speeds[-1], b, delta=b * 0.1)

    def test_pitch_between_the_raster(self):
        d, ev = run(audio(MSG, 20, 16000, 625), 16000)
        self.assertEqual(text_of(ev), MSG)
        self.assertIn(d.pitch_hz, (600, 650))

    def test_noise_before_the_tone_does_not_fix_the_pitch(self):
        pcm = audio("", 20, 16000, noise=0.05, lead_ms=1500, tail_ms=0, seed=3) + \
            audio(MSG, 20, 16000, 750, noise=0.05, seed=4)
        d, ev = run(pcm, 16000)
        self.assertEqual(d.pitch_hz, 750)
        self.assertEqual(text_of(ev), MSG)

    def test_long_traffic_is_emitted_without_a_pause(self):
        # Without a 2 s pause the group is closed at a word gap after MAX_GROUP elements,
        # never inside a character. "TESTS" has 16 elements per word with its gap, so the
        # 600th element falls inside an S: the group must still end at a word gap.
        for word, n in (("TEST", 60), ("TESTS", 60)):
            with self.subTest(word):
                out, ev = long_traffic(word, n)
                self.assertTrue(any(e["kind"] == "char" for e in out))   # before flush()
                self.assertEqual(text_of(ev), " ".join([word] * n))

    def test_squelch_tail_after_an_id_gives_no_character(self):
        # FM: digital silence after the ID, then 250 ms of broadband noise (squelch tail),
        # within the 2 s of the same group.
        rate = 16000
        r = random.Random(5)
        tail = array.array("h", [max(-32768, min(32767, int(r.gauss(0, 0.3 * 32767))))
                                 for _ in range(rate // 4)]).tobytes()
        pcm = audio("DB0SE", 20, rate, 700, tail_ms=600) + tail + bytes(rate * 2)
        _, ev = run(pcm, rate)
        self.assertEqual(text_of(ev), "DB0SE")
        self.assertEqual([e for e in ev if e["kind"] == "carrier"], [])

    def test_pitch_between_the_raster_in_noise(self):
        d, ev = run(audio(MSG, 20, 8000, 625, noise=0.25, seed=11), 8000)
        self.assertIn(d.pitch_hz, (600, 650))
        self.assertEqual(text_of(ev), MSG)

    def test_forced_close_is_marked(self):
        _, ev = long_traffic("TESTS", 60)                 # the same decode as above
        pauses = [e for e in ev if e["kind"] == "pause"]
        self.assertTrue(pauses[0]["forced"] and pauses[0]["word_gap"])
        self.assertFalse(pauses[-1]["forced"])

    def test_squelch_crash_hides_the_start_of_the_first_dash(self):
        # Modelled on a real repeater ID (not stored): a faint 1 kHz whine of the sound card
        # in silence, then the squelch crash: a thump below the pitch range, clipped at
        # first and still a little louder than the tone after 0.3 s (as recorded). Under it the first
        # 0.08 s of the first dash of "D" are missing; 0.1 s of it is seen, as recorded.
        import math
        rate, lead = 16000, 0.46          # tone from 0.68 s, crash 0.46..0.76 s
        pcm = array.array("h")
        pcm.frombytes(audio("DB0SE", 20, rate, 800, lead_ms=680))
        x = [float(v) for v in pcm]
        for i in range(len(x)):
            x[i] += 30 * math.sin(2 * math.pi * 1000 * i / rate)          # whine, -61 dBFS
        c0 = int((lead + 0.0) * rate)
        for i in range(c0, c0 + int(0.3 * rate)):                  # tone gone under it
            k = (i - c0) / rate
            x[i] = 30 * math.sin(2 * math.pi * 1000 * i / rate) \
                + 1.5 * 32767 * math.exp(-k / 0.33) * math.sin(2 * math.pi * 120 * k)
        pcm = array.array("h", [max(-32768, min(32767, int(v))) for v in x]).tobytes()
        d, ev = run(pcm, rate)
        self.assertEqual(d.pitch_hz, 800)                      # not the 1 kHz whine
        self.assertEqual(text_of(ev), "DB0SE")
        chars = [e for e in ev if e["kind"] == "char"]
        self.assertTrue(chars[0].get("masked_start"))          # D: only its end was seen
        self.assertTrue(chars[0].get("uncertain_start"))
        self.assertFalse(any(e.get("masked_start") or e.get("uncertain_start")
                             for e in chars[1:]))

    @staticmethod
    def _crash_over(text, hidden_s):
        """text at 800 Hz from 0.68 s; a squelch crash from 0.68 + hidden_s - 0.3 s hides
        the first hidden_s of the tone (modelled on a real repeater ID)."""
        import math
        rate = 16000
        pcm = array.array("h")
        pcm.frombytes(audio(text, 20, rate, 800, lead_ms=680))
        x = [float(v) + 30 * math.sin(2 * math.pi * 1000 * i / rate) for i, v in enumerate(pcm)]
        c0 = int((0.68 + hidden_s - 0.3) * rate)
        for i in range(c0, c0 + int(0.3 * rate)):
            k = (i - c0) / rate
            x[i] = 30 * math.sin(2 * math.pi * 1000 * i / rate) \
                + 1.5 * 32767 * math.exp(-k / 0.33) * math.sin(2 * math.pi * 120 * k)
        return array.array("h", [max(-32768, min(32767, int(v))) for v in x]).tobytes()

    def test_whole_first_dash_under_the_crash_is_flagged(self):
        # As seen live at 11:20: the crash swallowed the whole dash of D, leaving "I".
        _, ev = run(self._crash_over("DB0SE", 0.26), 16000)    # dash 0.18 s + gap 0.06 s
        chars = [e for e in ev if e["kind"] == "char"]
        self.assertEqual(text_of(ev), "IB0SE")                 # cannot be brought back
        self.assertTrue(chars[0].get("uncertain_start"))
        self.assertFalse(any(e.get("uncertain_start") for e in chars[1:]))

    def test_no_masked_start_from_steady_noise_or_a_whine(self):
        import math
        rate = 16000
        whine = array.array("h")
        whine.frombytes(audio("DB0SE", 20, rate, 800, lead_ms=1000))
        whine = array.array("h", [int(v + 30 * math.sin(2 * math.pi * 1000 * i / rate))
                                  for i, v in enumerate(whine)]).tobytes()
        before = audio("", 20, rate, noise=0.05, lead_ms=1500, tail_ms=0, seed=3) + \
            audio(MSG, 20, rate, 750, noise=0.05, seed=4)
        for pcm, r in ((whine, rate), (before, rate), (audio(MSG, 20, 8000, noise=0.25), 8000),
                       (audio(MSG, 20, rate, noise=0.1, seed=7), rate),
                       (audio(MSG, 20, 8000, 625, noise=0.25, seed=11), 8000)):
            _, ev = run(pcm, r)
            self.assertEqual([e["text"] for e in ev if e.get("masked_start")], [])
            self.assertEqual([e["text"] for e in ev if e.get("uncertain_start")], [])

    def test_loud_steady_noise_keeps_adaptive_timing(self):
        # Broadband SNR about 0 and -3 dB at 8 kHz (tone 0.5 FS, mean square 0.125; noise
        # sigma 0.35 and 0.5): no masked_start, and the speed is still measured adaptively
        # at 12 and 35 WPM.
        for sigma in (0.35, 0.5):
            for wpm in (12, 35):
                _, ev = run(audio(MSG, wpm, 8000, 700, noise=sigma, seed=21), 8000)
                chars = [e for e in ev if e["kind"] == "char"]
                self.assertEqual([e for e in chars if e.get("masked_start")], [], (sigma, wpm))
                self.assertAlmostEqual(chars[-1]["wpm"], wpm, delta=wpm * 0.15)
        # One decoder fed long silence first: the silence does not set the steady level.
        d = CwDecoder(8000, 700)
        ev = d.feed(0, bytes(8000 * 2 * 25)) + d.feed(25.0, audio(MSG, 12, 8000, 700, noise=0.35, seed=21))
        ev += d.flush()
        self.assertEqual([e for e in ev if e.get("masked_start")], [])
        # Text is exact only at 0 dB and 12 WPM; lower SNR gives character errors (limit).
        _, ev = run(audio(MSG, 12, 8000, 700, noise=0.35, seed=21), 8000)
        self.assertEqual(text_of(ev), MSG)

    def test_farnsworth(self):
        _, ev = run(audio(MSG, 18, eff=10), 16000)
        self.assertEqual(text_of(ev), MSG)

    def test_white_noise(self):
        # Tone 0.5 FS (power 0.125) in white noise of sigma 0.25 FS (power 0.0625): about
        # 3 dB SNR over the whole 4 kHz band at 8 kHz sampling.
        _, ev = run(audio(MSG, 20, 8000, noise=0.25), 8000)
        self.assertEqual(text_of(ev), MSG)
        _, ev = run(audio(MSG, 20, 16000, noise=0.1, seed=7), 16000)
        self.assertEqual(text_of(ev), MSG)

    def test_independent_of_frame_size(self):
        pcm = audio(MSG, 22, 16000)
        texts = {text_of(run(pcm, 16000, chunk_ms=c)[1]) for c in (5, 13, 20, 64)}
        self.assertEqual(texts, {MSG})

    def test_long_tone_is_a_carrier_not_characters(self):
        rate = 16000
        call = morse.tone_pcm16([(False, 300), (True, 3000), (False, 500)], rate, 1750, 0.5)
        _, ev = run(call, rate, pitch_hz=1750)
        self.assertEqual([e["kind"] for e in ev], ["carrier"])
        self.assertAlmostEqual(ev[0]["duration_s"], 3.0, delta=0.03)
        self.assertEqual(text_of(ev), "")
        # a carrier after an identification ends the text before it
        pcm = audio("DB0XX", 20, rate, 800, tail_ms=300) + morse.tone_pcm16([(True, 2000), (False, 400)], rate, 800, 0.5)
        _, ev = run(pcm, rate)
        self.assertEqual(text_of(ev), "DB0XX")
        self.assertEqual(ev[-1]["kind"], "carrier")

    def test_silence_and_noise_give_nothing(self):
        for pcm in (bytes(32000), audio("", 20, 16000, noise=0.1, lead_ms=2000, tail_ms=0)):
            with self.subTest(len(pcm)):
                _, ev = run(pcm, 16000)
                self.assertEqual([e for e in ev if e["kind"] == "char"], [])

    def test_unknown_code_is_marked_not_guessed(self):
        # "........." (9 dots) is no Morse character
        t = morse.Timing(20)
        plan = [(False, 300)]
        for i in range(9):
            plan += [(True, t.dot_ms), (False, t.element_gap_ms)]
        plan += [(False, 200), (True, t.dash_ms), (False, 800)]       # dash sets the unit
        _, ev = run(morse.tone_pcm16(plan, 16000, 700, 0.5), 16000)
        chars = [e for e in ev if e["kind"] == "char"]
        self.assertEqual([(c["text"], c["known"]) for c in chars], [("*", False), ("T", True)])
        self.assertEqual(chars[0]["code"], "." * 9)

    def test_goertzel(self):
        pcm = morse.tone_pcm16([(True, 100)], 16000, 1000, 1.0, ramp_ms=0)
        a = array.array("h")
        a.frombytes(pcm)
        self.assertAlmostEqual(goertzel_power(a, 16000, 1000), 1.0, delta=0.02)
        self.assertLess(goertzel_power(a, 16000, 1500), 0.01)

    def test_argument_checks(self):
        for args, kw in (((44100,), {}), ((16000,), {"pitch_hz": 50}), ((16000,), {"pitch_hz": True}),
                         ((16000,), {"carrier_s": 0}), ((16000,), {"pause_s": float("nan")})):
            with self.subTest(kw), self.assertRaises(ValueError):
                CwDecoder(*args, **kw)
        d = CwDecoder(8000)
        for bad in ([1, 2], b"\x00"):
            with self.assertRaises(ValueError):
                d.feed(0, bad)
        with self.assertRaises(ValueError):
            d.feed(float("inf"), b"")

    def test_rx_only_imports(self):
        tree = ast.parse((ROOT / "src/borg/ear/cw.py").read_text())
        mods = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
        mods |= {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        self.assertEqual(mods, {"__future__", "math", "sys", "array", "borg.academy.morse"})


if __name__ == "__main__":
    unittest.main()
