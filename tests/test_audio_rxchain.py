# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Receive chain (#9). Simulated capture frames only."""
import ast
import math
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg.audio import sim  # noqa: E402
from borg.audio.rxchain import RxChain  # noqa: E402
from borg.audio.segment import SquelchConfig  # noqa: E402

IN_RATE, PERIOD = 48000, 960            # 20 ms capture periods


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def stereo_frame(k, amp, freq=1000):
    out = []
    for i in range(PERIOD):
        v = round(amp * math.sin(2 * math.pi * freq * (k * PERIOD + i) / IN_RATE))
        out += [v, v]
    return sim.pcm16(out)


def run(chain, pattern):
    """pattern: list of (amp, periods). Returns all segments."""
    segs, k = [], 0
    for amp, n in pattern:
        for _ in range(n):
            segs += chain.push(k * PERIOD / IN_RATE, stereo_frame(k, amp))
            k += 1
    return segs + chain.flush()


class RxChainTests(unittest.TestCase):
    def test_transmission_is_segmented_and_published(self):
        chain = RxChain(channels=2)
        chain.fanout.add("asr", maxlen=1000)
        segs = run(chain, [(0, 10), (3000, 50), (0, 40)])        # silence, 1 s tone, silence
        self.assertEqual(len(segs), 1)
        s = segs[0]
        self.assertAlmostEqual(s.start, 0.2, delta=0.021)
        self.assertAlmostEqual(s.end, 1.2, delta=0.021)
        got = []
        while (it := chain.fanout.get("asr")) is not None:
            got.append(it)
        self.assertEqual(len(got), s.frames)                       # only frames while open
        self.assertTrue(all(len(it.frame) == 2 * PERIOD // 3 for it in got))   # 16 kHz mono
        self.assertEqual(list(chain.segments), [s])
        self.assertTrue(all(it.tag == s.id for it in got))

    def test_publish_all_and_quiet_band(self):
        chain = RxChain(channels=2, publish="all")
        chain.fanout.add("meter", maxlen=1000)
        self.assertEqual(run(chain, [(0, 30)]), [])
        n = 0
        while chain.fanout.get("meter") is not None:
            n += 1
        self.assertEqual(n, 30)
        self.assertEqual(chain.health()["segments"], 0)

    def test_health_and_silent_source(self):
        clk = Clock()
        chain = RxChain(channels=2, clock=clk, silent_s=2)
        self.assertEqual(chain.health()["state"], "no-input")
        chain.push(0.0, stereo_frame(0, 3000))
        h = chain.health()
        self.assertEqual((h["state"], h["frames_in"], h["squelch_open"]), ("ok", 1, True))
        self.assertAlmostEqual(h["level_dbfs"], 20 * math.log10(3000 / 32768 / math.sqrt(2)), delta=1.5)
        clk.t = 3
        self.assertEqual(chain.health()["state"], "silent")

    def test_short_burst_counted_and_reported(self):
        dropped = []
        chain = RxChain(channels=2, squelch=SquelchConfig(min_s=0.2), on_drop=dropped.append)
        chain.fanout.add("asr", maxlen=1000)
        self.assertEqual(run(chain, [(3000, 5), (0, 40)]), [])
        self.assertEqual(chain.health()["dropped_short"], 1)
        tags = set()
        while (it := chain.fanout.get("asr")) is not None:
            tags.add(it.tag)
        self.assertEqual(tags, {dropped[0]})                       # consumer can discard them
        self.assertEqual(list(chain.dropped_ids), dropped)

    def test_argument_checks(self):
        for kw in (dict(in_rate=44100), dict(out_rate=7000), dict(channels=0),
                   dict(in_rate=192000, out_rate=8000),
                   dict(publish="x"), dict(silent_s=0), dict(keep_segments=-1), dict(in_rate=True)):
            with self.subTest(kw), self.assertRaises(ValueError):
                RxChain(**kw)
        with self.assertRaises(ValueError):
            RxChain().push(float("nan"), sim.pcm16([0] * 10))

    def test_no_tx_path(self):
        tree = ast.parse((ROOT / "src/borg/audio/rxchain.py").read_text())
        mods = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
        mods |= {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        self.assertEqual(mods, {"__future__", "collections", "math", "time", "typing",
                                "fanout", "resample", "segment"})


if __name__ == "__main__":
    unittest.main()
