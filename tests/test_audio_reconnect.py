# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Reconnecting capture source (#9). Fake sources only."""
import ast
import errno
import pathlib
import sys
import threading
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg.audio.reconnect import Reconnecting, Stopped  # noqa: E402


class Src:
    def __init__(self, frames, name):
        self.frames, self.name, self.closed, self.overruns = list(frames), name, False, 1

    def read(self):
        if not self.frames:
            raise OSError(errno.ENODEV, "No such device")
        return self.frames.pop(0)

    def close(self):
        self.closed = True


class Opener:
    """Opens the given sources in turn; None in the plan means 'card not there yet'."""
    def __init__(self, plan):
        self.plan, self.opened = list(plan), []

    def __call__(self):
        s = self.plan.pop(0)
        if s is None:
            raise OSError(errno.ENOENT, "no sound card with id 'Device'")
        self.opened.append(s)
        return s


class ReconnectTests(unittest.TestCase):
    def test_reopens_after_unplug(self):
        a, b = Src([b"a1", b"a2"], "a"), Src([b"b1"], "b")
        op = Opener([a, None, None, b])
        logs = []
        r = Reconnecting(op, min_delay_s=0.001, max_delay_s=0.004, log=logs.append)
        self.assertEqual([r.read() for _ in range(3)], [b"a1", b"a2", b"b1"])
        self.assertTrue(a.closed)
        h = r.health()
        self.assertEqual((h["state"], h["reconnects"], h["failed_attempts"]), ("open", 1, 2))
        self.assertIn("no sound card", h["last_error"])
        self.assertIsNone(h["seconds_down"])
        self.assertEqual(r.overruns, 2)                    # counted across sources
        self.assertTrue(any("back after" in m for m in logs))

    def test_backoff_doubles_and_is_bounded(self):
        waits = []

        class Ev(threading.Event):
            def wait(self, t=None):
                waits.append(t)
                return False
        op = Opener([None] * 6 + [Src([b"x"], "x")])
        r = Reconnecting(op, min_delay_s=0.5, max_delay_s=4)
        r._stop = Ev()
        self.assertEqual(r.read(), b"x")
        self.assertEqual(waits, [0.5, 1, 2, 4, 4, 4])
        self.assertEqual(r.reconnects, 1)

    def test_first_open_has_no_delay(self):
        waits = []

        class Ev(threading.Event):
            def wait(self, t=None):
                waits.append(t)
                return False
        r = Reconnecting(Opener([Src([b"x"], "x")]))
        r._stop = Ev()
        self.assertEqual(r.read(), b"x")
        self.assertEqual((waits, r.reconnects), ([], 0))

    def test_stop_ends_a_waiting_read(self):
        r = Reconnecting(lambda: (_ for _ in ()).throw(OSError(errno.ENODEV, "gone")),
                         min_delay_s=5, max_delay_s=5)
        out = []
        th = threading.Thread(target=lambda: out.append(self._read(r)))
        th.start()
        r.stop()
        th.join(2)
        self.assertFalse(th.is_alive())
        self.assertEqual(out, ["stopped"])
        self.assertEqual(r.health()["state"], "stopped")

    @staticmethod
    def _read(r):
        try:
            r.read()
        except Stopped:
            return "stopped"

    def test_stop_during_read_is_stopped_not_an_error(self):
        r = None

        class Src:
            def read(self):
                r.stop()                                       # another thread closes it mid-read
                raise OSError(errno.EBADF, "Bad file descriptor")
        r = Reconnecting(lambda: Src())
        with self.assertRaises(Stopped):
            r.read()
        self.assertEqual(r.health()["state"], "stopped")
        self.assertIsNone(r.last_error)

    def test_backoff_not_reset_by_an_open_that_fails_at_once(self):
        waits = []

        class Ev(threading.Event):
            def wait(self, t=None):
                waits.append(t)
                return False

        class Dead:
            def read(self):
                raise OSError(errno.EIO, "I/O error")
        plan = [Src([b"a"], "a"), Dead(), Dead(), Dead(), Src([b"b", b"c"], "b")]
        r = Reconnecting(lambda: plan.pop(0), min_delay_s=0.5, max_delay_s=8)
        r._stop = Ev()
        self.assertEqual([r.read(), r.read()], [b"a", b"b"])
        self.assertEqual(waits, [0.5, 1, 2, 4])
        self.assertEqual(r._delay, 0.5)                        # reset after a good read

    def test_stop_while_opening_does_not_keep_the_source(self):
        r = None
        made = []

        class Src:
            closed = False

            def read(self):
                return b"x"

            def close(self):
                self.closed = True

        def opener():
            s = Src()
            made.append(s)
            r.stop()                                           # stop lands right after the open
            return s
        r = Reconnecting(opener)
        with self.assertRaises(Stopped):
            r.read()
        self.assertTrue(made[0].closed)
        self.assertEqual(r.health()["state"], "stopped")
        with self.assertRaises(Stopped):                       # and stays stopped
            r.read()

    def test_bugs_are_not_retried(self):
        class Bad:
            def read(self):
                raise ValueError("bug")
        r = Reconnecting(lambda: Bad())
        with self.assertRaises(ValueError):
            r.read()

    def test_argument_checks(self):
        for kw in (dict(min_delay_s=0), dict(max_delay_s=float("inf")), dict(min_delay_s=5, max_delay_s=1),
                   dict(min_delay_s=True)):
            with self.subTest(kw), self.assertRaises(ValueError):
                Reconnecting(lambda: None, **kw)

    def test_no_tx_path(self):
        tree = ast.parse((ROOT / "src/borg/audio/reconnect.py").read_text())
        mods = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
        mods |= {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        self.assertEqual(mods, {"__future__", "math", "threading", "time", "typing"})


if __name__ == "__main__":
    unittest.main()
