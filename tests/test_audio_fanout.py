# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Fanout with backpressure (#9)."""
import pathlib
import sys
import threading
import time
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
from borg.audio.fanout import Fanout  # noqa: E402


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def frame(i):
    return bytes([i % 256, 0])


class FanoutTests(unittest.TestCase):
    def test_all_consumers_get_every_frame(self):
        f = Fanout()
        f.add("cw")
        f.add("asr")
        for i in range(5):
            f.publish(i * 0.02, frame(i))
        for name in ("cw", "asr"):
            got = [f.get(name) for _ in range(5)]
            self.assertEqual([g.seq for g in got], [1, 2, 3, 4, 5])
            self.assertTrue(all(g.gap_before == 0 for g in got))
            self.assertIsNone(f.get(name))

    def test_slow_consumer_drops_oldest_without_affecting_others(self):
        f = Fanout()
        f.add("monitor", maxlen=3)
        f.add("asr", maxlen=100)
        for i in range(10):
            f.publish(i, frame(i))
        got = [f.get("monitor") for _ in range(3)]
        self.assertEqual([g.seq for g in got], [8, 9, 10])
        self.assertEqual(got[0].gap_before, 7)                 # 1..7 lost before 8
        self.assertEqual([g.gap_before for g in got[1:]], [0, 0])
        self.assertEqual(f.health()["monitor"]["dropped"], 7)
        self.assertEqual(f.health()["asr"]["dropped"], 0)
        self.assertEqual(len([f.get("asr") for _ in range(10)]), 10)

    def test_drop_newest_keeps_contiguous_start(self):
        f = Fanout()
        f.add("cw", maxlen=3, policy="drop-newest")
        for i in range(6):
            f.publish(i, frame(i))
        got = [f.get("cw") for _ in range(3)]
        self.assertEqual([g.seq for g in got], [1, 2, 3])
        f.publish(6, frame(6))
        nxt = f.get("cw")
        self.assertEqual((nxt.seq, nxt.gap_before), (7, 3))     # 4, 5, 6 lost

    def test_total_is_conserved(self):
        f = Fanout()
        f.add("a", maxlen=4)
        n = 50
        for i in range(n):
            f.publish(i, frame(i))
            if i % 3 == 0:
                f.get("a")
        rest = []
        while (it := f.get("a")) is not None:
            rest.append(it)
        h = f.health()["a"]
        self.assertEqual(h["delivered"] + h["dropped"], n)

    def test_publish_never_blocks_on_a_hung_consumer(self):
        f = Fanout()
        f.add("hung", maxlen=2)
        t0 = time.monotonic()
        for i in range(2000):
            f.publish(i, frame(i))
        self.assertLess(time.monotonic() - t0, 1.0)
        self.assertEqual(f.health()["hung"]["queued"], 2)

    def test_blocking_get_wakes_on_publish(self):
        f = Fanout()
        f.add("asr")
        out = []
        th = threading.Thread(target=lambda: out.append(f.get("asr", timeout=2.0)))
        th.start()
        time.sleep(0.05)
        f.publish(1.0, frame(1))
        th.join(3)
        self.assertEqual(out[0].seq, 1)
        self.assertIsNone(f.get("asr", timeout=0.01))

    def test_health_stale_and_remove(self):
        clk = Clock()
        f = Fanout(clock=clk, stale_s=5)
        f.add("cw")
        clk.t = 6
        self.assertEqual(f.health()["cw"]["state"], "stale")
        f.get("cw")
        self.assertEqual(f.health()["cw"]["state"], "ok")
        f.remove("cw")
        self.assertEqual(f.health(), {})
        with self.assertRaises(KeyError):
            f.get("cw")

    def test_waiting_consumer_is_not_stale(self):
        clk = Clock()
        f = Fanout(clock=clk, stale_s=5)
        f.add("asr")
        th = threading.Thread(target=lambda: f.get("asr", timeout=1.0))
        th.start()
        for _ in range(100):
            if f.health()["asr"]["state"] == "waiting":
                break
            time.sleep(0.01)
        clk.t = 10
        self.assertEqual(f.health()["asr"]["state"], "waiting")
        th.join(3)
        self.assertEqual(f.health()["asr"]["state"], "ok")     # last_get updated after the wait

    def test_only_immutable_bytes_and_timeout_checks(self):
        f = Fanout()
        f.add("a")
        for bad in (bytearray(b"\x00\x00"), memoryview(b"\x00\x00"), [0, 0]):
            with self.subTest(type(bad)), self.assertRaises(ValueError):
                f.publish(0, bad)
        for bad in (float("nan"), -1, True, float("inf")):
            with self.subTest(timeout=bad), self.assertRaises(ValueError):
                f.get("a", timeout=bad)
        self.assertIsNone(f.get("a", timeout=0))

    def test_argument_checks(self):
        f = Fanout()
        for kw in (dict(name=""), dict(name="a\tb"), dict(name="x", maxlen=0),
                   dict(name="x", maxlen=True), dict(name="x", policy="block")):
            with self.subTest(kw), self.assertRaises(ValueError):
                f.add(**kw)
        f.add("x")
        with self.assertRaises(ValueError):
            f.add("x")
        for bad in (0, float("inf"), True):
            with self.subTest(stale=bad), self.assertRaises(ValueError):
                Fanout(stale_s=bad)


if __name__ == "__main__":
    unittest.main()
