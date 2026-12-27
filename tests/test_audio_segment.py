# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Energy squelch and segmentation (#9). Synthetic frames only."""
import math
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
from borg.audio.segment import FLOOR_DBFS, Segmenter, SquelchConfig, rms_dbfs  # noqa: E402

RATE, FRAME = 8000, 160          # 20 ms frames
DT = FRAME / RATE


def tone(dbfs):
    a = 32768 * 10 ** (dbfs / 20) * math.sqrt(2)
    return [int(a * math.sin(2 * math.pi * 1000 * i / RATE)) for i in range(FRAME)]


SILENCE = [0] * FRAME
LOUD = tone(-20)
QUIET = tone(-43)                # between close (-46) and open (-40)


def run(seg, levels):
    """levels: list of (frame, count). Returns all segments incl. flush."""
    out, t = [], 0.0
    for frame, n in levels:
        for _ in range(n):
            out += seg.feed(t, frame, DT)
            t = round(t + DT, 6)
    return out + seg.flush()


class SegmentTests(unittest.TestCase):
    def test_rms(self):
        self.assertEqual(rms_dbfs(SILENCE), FLOOR_DBFS)
        self.assertAlmostEqual(rms_dbfs(LOUD), -20, delta=0.3)

    def test_one_transmission_with_hang_time(self):
        segs = run(Segmenter(), [(SILENCE, 10), (LOUD, 50), (SILENCE, 40)])
        self.assertEqual(len(segs), 1)
        s = segs[0]
        self.assertAlmostEqual(s.start, 0.2, places=6)
        self.assertAlmostEqual(s.end, 1.2, places=6)        # hang time not included
        self.assertEqual(s.reason, "squelch")
        self.assertEqual(s.frames, 50 + 25)                  # 0.5 s hang = 25 frames passed on

    def test_hysteresis_keeps_open_but_does_not_open(self):
        self.assertEqual(run(Segmenter(), [(QUIET, 100)]), [])          # never opens
        segs = run(Segmenter(), [(LOUD, 20), (QUIET, 30), (SILENCE, 30)])
        self.assertEqual(len(segs), 1)
        self.assertAlmostEqual(segs[0].duration, 1.0, places=6)          # stays open over QUIET

    def test_short_burst_dropped_and_sink_told(self):
        seen, dropped = [], []
        seg = Segmenter(sink=lambda i, t, f: seen.append(i), on_drop=dropped.append)
        segs = run(seg, [(LOUD, 5), (SILENCE, 40)])                       # 0.1 s < min 0.2 s
        self.assertEqual(segs, [])
        self.assertEqual(dropped, [1])
        self.assertEqual(seg.dropped, 1)
        self.assertTrue(seen)                                            # sink saw it, then on_drop

    def test_gap_shorter_than_hang_is_one_segment(self):
        segs = run(Segmenter(), [(LOUD, 20), (SILENCE, 10), (LOUD, 20), (SILENCE, 30)])
        self.assertEqual(len(segs), 1)

    def test_max_length_cuts_and_continues(self):
        cfg = SquelchConfig(max_s=1.0)
        segs = run(Segmenter(cfg), [(LOUD, 120), (SILENCE, 30)])
        self.assertEqual([s.reason for s in segs], ["max", "max", "squelch"])
        self.assertTrue(segs[0].cut)
        self.assertAlmostEqual(segs[1].start, segs[0].end, places=6)   # no gap at the cut

    def test_clock_backwards_closes(self):
        seg = Segmenter()
        for i in range(20):
            seg.feed(i * DT, LOUD, DT)
        out = seg.feed(0.0, LOUD, DT)
        self.assertEqual([s.reason for s in out], ["clock"])
        self.assertFalse(seg.is_open)

    def test_flush_and_config_checks(self):
        segs = run(Segmenter(), [(LOUD, 20)])
        self.assertEqual([s.reason for s in segs], ["flush"])
        for bad in (dict(open_dbfs=-50), dict(close_dbfs=float("nan")), dict(max_s=0.1),
                    dict(hang_s=-1), dict(open_dbfs=True)):
            with self.subTest(bad), self.assertRaises(ValueError):
                SquelchConfig(**bad)
        with self.assertRaises(ValueError):
            Segmenter().feed(float("inf"), LOUD, DT)

    def test_no_tx_path(self):
        import ast
        src = (pathlib.Path(__file__).resolve().parents[1] / "src/borg/audio/segment.py").read_text()
        mods = {n.module or "" for n in ast.walk(ast.parse(src)) if isinstance(n, ast.ImportFrom)}
        mods |= {a.name for n in ast.walk(ast.parse(src)) if isinstance(n, ast.Import) for a in n.names}
        self.assertEqual(mods, {"__future__", "math", "dataclasses", "typing"})   # no guard, control, playback

if __name__ == "__main__":
    unittest.main()
