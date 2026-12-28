# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Energy squelch and segmentation (#9). Synthetic frames only."""
import math
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
from borg.audio import sim  # noqa: E402
from borg.audio.segment import FLOOR_DBFS, Segmenter, SquelchConfig, rms_dbfs  # noqa: E402

RATE, FRAME = 8000, 160          # 20 ms frames
DT = FRAME / RATE


def tone(dbfs):
    a = 32768 * 10 ** (dbfs / 20) * math.sqrt(2)
    return sim.pcm16(int(a * math.sin(2 * math.pi * 1000 * i / RATE)) for i in range(FRAME))


SILENCE = sim.pcm16([0] * FRAME)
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
        self.assertLess(rms_dbfs(sim.pcm16([-1] * FRAME)), -85)            # near silence stays low
        self.assertAlmostEqual(rms_dbfs(bytearray(LOUD)), rms_dbfs(memoryview(LOUD)))

    def test_frame_format_is_checked(self):
        for bad in ([0] * FRAME, "x" * 10, LOUD[:-1]):
            with self.subTest(type(bad)), self.assertRaises(ValueError):
                rms_dbfs(bad)

    def test_works_with_the_engine_tone_source(self):
        src = sim.ToneSource(sim.Codec.PCM16_8K, FRAME, amplitude=3277)   # about -23 dBFS RMS
        seg = Segmenter()
        out = []
        for i in range(50):
            out += seg.feed(i * DT, src(), DT)
        for i in range(50, 90):
            out += seg.feed(i * DT, SILENCE, DT)
        self.assertEqual([s.reason for s in out], ["squelch"])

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

    def test_forward_gap_closes_at_old_end(self):
        seg = Segmenter()
        out = []
        for i in range(20):
            out += seg.feed(i * DT, LOUD, DT)
        for i in range(20):
            out += seg.feed(300 + i * DT, LOUD, DT)
        out += seg.flush()
        self.assertEqual([s.reason for s in out], ["gap", "flush"])
        self.assertAlmostEqual(out[0].end, 0.4, places=6)
        self.assertAlmostEqual(out[1].start, 300.0, places=6)
        self.assertFalse(out[0].cut)
        # a gap within the hang time is bridged
        seg = Segmenter()
        out = [s for i in range(20) for s in seg.feed(i * DT, LOUD, DT)]
        out += [s for i in range(20) for s in seg.feed(0.7 + i * DT, LOUD, DT)] + seg.flush()
        self.assertEqual([s.reason for s in out], ["flush"])

    def test_feed_input_checks_and_duplicates(self):
        for t, d in ((True, DT), (0.0, float("inf")), (0.0, 0), (float("nan"), DT), (0.0, True)):
            with self.subTest((t, d)), self.assertRaises(ValueError):
                Segmenter().feed(t, LOUD, d)
        seg = Segmenter()
        seg.feed(0.0, LOUD, DT)
        seg.feed(0.0, LOUD, DT)                    # duplicate: ignored
        seg.feed(DT, LOUD, DT)
        for i in range(2, 15):
            seg.feed(i * DT, LOUD, DT)
        self.assertEqual(seg.flush()[0].frames, 15)

    def test_peak_after_cut_is_own(self):
        cfg = SquelchConfig(max_s=1.0)
        segs = run(Segmenter(cfg), [(LOUD, 50), (QUIET, 30), (SILENCE, 30)])
        self.assertEqual([s.reason for s in segs], ["max", "squelch"])
        self.assertAlmostEqual(segs[1].peak_dbfs, rms_dbfs(QUIET), delta=0.1)

    def test_short_continuation_after_cut_is_kept(self):
        cfg = SquelchConfig(max_s=1.0, min_s=0.2)
        dropped = []
        segs = run(Segmenter(cfg, on_drop=dropped.append), [(LOUD, 55), (SILENCE, 30)])
        self.assertEqual([s.reason for s in segs], ["max", "squelch"])
        self.assertAlmostEqual(segs[1].duration, 0.1, places=6)
        self.assertEqual(dropped, [])

    def test_empty_continuation_is_marked(self):
        segs = run(Segmenter(SquelchConfig(max_s=1.0)), [(LOUD, 50), (SILENCE, 30)])
        self.assertEqual([(s.reason, s.continued) for s in segs], [("max", False), ("squelch", True)])
        self.assertEqual(segs[1].duration, 0)
        self.assertEqual(segs[1].peak_dbfs, FLOOR_DBFS)

    def test_huge_integers_are_value_errors(self):
        with self.assertRaises(ValueError):
            SquelchConfig(max_s=10 ** 400)
        with self.assertRaises(ValueError):
            Segmenter().feed(10 ** 400, LOUD, DT)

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
        self.assertEqual(mods, {"__future__", "array", "math", "sys", "dataclasses", "typing"})   # no guard, control, playback


if __name__ == "__main__":
    unittest.main()
