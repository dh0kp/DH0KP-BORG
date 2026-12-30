# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Squelch segment class before CW decoding (#20): synthetic signals only.

The assertions are about classes, not about exact feature values, and the
signals are seeded, so the tests do not depend on luck or on a threshold
sitting right at a measured value."""
import functools
import math
import pathlib
import random
import sys
import unittest
from array import array

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg.academy import morse  # noqa: E402
from borg.ear import segclass as S  # noqa: E402

FS = 32767


def _pcm(vals) -> bytes:
    a = array("h", [max(-32768, min(32767, int(round(v)))) for v in vals])
    if sys.byteorder != "little":
        a.byteswap()
    return a.tobytes()


def _samples(pcm: bytes) -> list:
    a = array("h")
    a.frombytes(pcm)
    if sys.byteorder != "little":
        a.byteswap()
    return list(a)


@functools.lru_cache(maxsize=None)
def morse_signal(text, wpm, rate, pitch=700, amp=0.5, noise=0.0, seed=1, lead_ms=300, tail_ms=300):
    """Morse tone from academy.morse plus white Gaussian noise of sigma `noise` (FS units)."""
    plan = [(False, lead_ms)] + morse.keying_plan(text, morse.Timing(wpm)) + [(False, tail_ms)]
    x = _samples(morse.tone_pcm16(plan, rate, pitch, amp))
    rnd = random.Random(seed)
    return _pcm(v + rnd.gauss(0, noise * FS) for v in x) if noise else _pcm(x)


def tone(rate, freq, seconds, amp=0.5, noise=0.0, seed=2):
    rnd = random.Random(seed)
    w = 2 * math.pi * freq / rate
    return [amp * FS * math.sin(w * i) + (rnd.gauss(0, noise * FS) if noise else 0.0)
            for i in range(int(rate * seconds))]


def white_noise(rate, seconds, sigma=0.2, seed=3):
    rnd = random.Random(seed)
    return _pcm(rnd.gauss(0, sigma * FS) for _ in range(int(rate * seconds)))


def _resonator(x, rate, f, bw):
    """Two-pole resonator (a formant) at f Hz with bandwidth bw Hz."""
    r = math.exp(-math.pi * bw / rate)
    a1, a2 = 2 * r * math.cos(2 * math.pi * f / rate), -r * r
    g = 1 - r
    y1 = y2 = 0.0
    out = []
    for v in x:
        y = g * v + a1 * y1 + a2 * y2
        out.append(y)
        y2, y1 = y1, y
    return out


VOWELS = ((730, 1090, 2440), (270, 2290, 3010), (300, 870, 2240), (530, 1840, 2480), (570, 840, 2410))


@functools.lru_cache(maxsize=None)
def voice_like(rate, seconds, f0=120.0, syllable_hz=4.5, seed=4, amp=0.4, intonation=0.15, jitter=0.02):
    """Speech-like: glottal pulse train with F0 jitter and intonation, through three
    formant resonators that change per syllable, under a syllable envelope with pauses."""
    rnd = random.Random(seed)
    n = int(rate * seconds)
    src, phase = [], 0.0
    for i in range(n):
        t = i / rate
        f = f0 * (1 + intonation * math.sin(2 * math.pi * 0.4 * t)) * (1 + rnd.gauss(0, jitter))
        phase += f / rate
        if phase >= 1.0:
            phase -= 1.0
            src.append(1.0)
        else:
            src.append(0.0)
    # syllables: one vowel each, random length around 1/syllable_hz, sometimes a pause
    env, form = [0.0] * n, [None] * n
    i = 0
    while i < n:
        length = int(rate / syllable_hz * rnd.uniform(0.7, 1.3))
        if rnd.random() < 0.15:
            i += length                                   # a pause between words
            continue
        v = rnd.choice(VOWELS)
        for j in range(i, min(n, i + length)):
            env[j] = math.sin(math.pi * (j - i) / length) ** 2
            form[j] = v
        i += length
    out = [0.0] * n
    # filter in pieces of one syllable formant set (states reset per piece: fine for a test)
    j = 0
    while j < n:
        k = j
        while k < n and form[k] == form[j]:
            k += 1
        piece = src[j:k]
        if form[j] is not None:
            acc = [0.0] * len(piece)
            for fi, (fq, bw) in enumerate(zip(form[j], (80, 100, 150))):
                if fq < rate / 2 - 100:
                    y = _resonator(piece, rate, fq, bw)
                    gain = (1.0, 0.5, 0.25)[fi]
                    acc = [a + gain * b for a, b in zip(acc, y)]
            out[j:k] = acc
        j = k
    out = [o * e for o, e in zip(out, env)]
    peak = max(abs(v) for v in out) or 1.0
    noise = [rnd.gauss(0, 0.003) for _ in range(n)]
    return _pcm((amp * v / peak + w) * FS for v, w in zip(out, noise))


def am_noise(rate, seconds, mod_hz=4.0, sigma=0.2, seed=5):
    """White noise, amplitude-modulated at a syllable rate (a crude speech stand-in)."""
    rnd = random.Random(seed)
    return _pcm(sigma * FS * rnd.gauss(0, 1) * (0.5 - 0.5 * math.cos(2 * math.pi * mod_hz * i / rate))
                for i in range(int(rate * seconds)))


def tone_call(rate, freq=1750.0, on_s=3.0, off_s=2.0, amp=0.5):
    x = tone(rate, freq, on_s, amp) + [0.0] * int(rate * off_s)
    return _pcm(x)


class Classes(unittest.TestCase):
    def kind(self, pcm, rate):
        r = S.classify(pcm, rate)
        self.assertIn(r.kind, S.KINDS)
        self.assertTrue(r.reason)
        return r

    def test_morse_is_tonal_keyed(self):
        for rate in (8000, 16000):
            for wpm, pitch, noise in ((12, 600, 0.0), (20, 700, 0.05), (25, 800, 0.15),
                                      (35, 550, 0.0), (18, 650, 0.25)):
                with self.subTest(rate=rate, wpm=wpm, pitch=pitch, noise=noise):
                    r = self.kind(morse_signal("DE DB0XX", wpm, rate, pitch, noise=noise), rate)
                    self.assertEqual(r.kind, "tonal_keyed", r)
                    self.assertLess(abs(r.features["tone_hz"] - pitch), 40)

    def test_short_id_is_tonal_keyed(self):
        r = self.kind(morse_signal("DB0SE", 20, 16000, 800), 16000)
        self.assertEqual(r.kind, "tonal_keyed", r)

    def test_carrier(self):
        for rate in (8000, 16000):
            with self.subTest(rate=rate):
                r = self.kind(_pcm(tone(rate, 1750, 3.0)), rate)
                self.assertEqual(r.kind, "carrier", r)
                self.assertLess(abs(r.features["tone_hz"] - 1750), 40)
                r = self.kind(_pcm(tone(rate, 1000, 2.0, noise=0.1)), rate)
                self.assertEqual(r.kind, "carrier", r)

    def test_tone_call_3s_on_2s_off(self):
        for rate in (8000, 16000):
            with self.subTest(rate=rate):
                self.assertEqual(self.kind(tone_call(rate), rate).kind, "carrier")

    def test_white_noise(self):
        for rate in (8000, 16000):
            with self.subTest(rate=rate):
                self.assertEqual(self.kind(white_noise(rate, 3.0), rate).kind, "noise")

    def test_voice_like_is_not_tonal(self):
        for rate in (8000, 16000):
            for seed, f0 in ((4, 120.0), (7, 210.0), (9, 95.0)):
                with self.subTest(rate=rate, seed=seed, f0=f0):
                    r = self.kind(voice_like(rate, 4.0, f0=f0, seed=seed), rate)
                    self.assertNotIn(r.kind, ("tonal_keyed", "carrier"), r)
                    self.assertIn(r.kind, ("voice", "unknown"), r)

    def test_monotone_voice_is_not_tonal(self):
        # a steady pitch is the hard case: one harmonic can then sit on a formant for long
        for rate, f0, seed in ((8000, 95.0, 9), (16000, 110.0, 17), (8000, 120.0, 4), (16000, 240.0, 15)):
            with self.subTest(rate=rate, f0=f0):
                r = self.kind(voice_like(rate, 4.0, f0=f0, seed=seed, intonation=0.0, jitter=0.005), rate)
                self.assertIn(r.kind, ("voice", "unknown"), r)

    def test_morse_with_squelch_tail_and_noise_lead(self):
        rate = 16000
        x = _samples(white_noise(rate, 0.5, 0.15, seed=8)) + _samples(morse_signal("DB0SE", 20, rate, 800)) \
            + _samples(white_noise(rate, 0.25, 0.3, seed=9)) + [0] * (rate // 2)
        self.assertEqual(self.kind(_pcm(x), rate).kind, "tonal_keyed")

    def test_voice_like_is_mostly_voice(self):
        got = [S.classify(voice_like(8000, 4.0, f0=f0, seed=s), 8000).kind
               for s, f0 in ((4, 120.0), (7, 210.0), (9, 95.0), (11, 150.0))]
        self.assertGreaterEqual(got.count("voice"), 3, got)

    def test_am_noise_is_not_tonal(self):
        for rate in (8000, 16000):
            with self.subTest(rate=rate):
                r = self.kind(am_noise(rate, 3.0), rate)
                self.assertIn(r.kind, ("voice", "noise", "unknown"), r)

    def test_short_segment_is_unknown(self):
        r = self.kind(_pcm(tone(16000, 700, 0.2)), 16000)
        self.assertEqual(r.kind, "unknown")
        self.assertEqual(S.classify(b"", 8000).kind, "unknown")

    def test_silence(self):
        r = self.kind(bytes(2 * 16000 * 2), 16000)
        self.assertIn(r.kind, ("noise", "unknown"))
        self.assertNotIn(r.kind, ("tonal_keyed",))

    def test_streaming_equals_whole(self):
        pcm = morse_signal("TEST DE DB0XX", 20, 16000, 700, noise=0.1)
        whole = S.classify(pcm, 16000)
        c = S.SegmentClassifier(16000)
        for i in range(0, len(pcm), 2 * 333):           # odd frame sizes
            c.feed(pcm[i:i + 2 * 333])
        part = c.result()
        self.assertEqual((part.kind, part.features), (whole.kind, whole.features))

    def test_sample_sequence_input(self):
        pcm = morse_signal("DB0XX", 20, 8000, 700)
        self.assertEqual(S.classify(_samples(pcm), 8000).kind, S.classify(pcm, 8000).kind)

    def test_bad_input(self):
        for bad in ((b"\x00", 8000), (b"", 44100), ([float("nan")] * 10, 8000), (object(), 8000)):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                S.classify(*bad)

    def test_result_dict(self):
        d = S.classify(white_noise(8000, 1.0), 8000).as_dict()
        self.assertEqual(set(d), {"kind", "reason", "features", "version"})
        self.assertNotIn("probability", d["features"])


if __name__ == "__main__":
    unittest.main()
