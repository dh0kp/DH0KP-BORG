# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Host selection of the TX path (ADR-0019 amendment 3, #23): USB only after a passing check."""

import collections
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from borg.node import txpath  # noqa: E402
from borg.node.link import NodeFinder  # noqa: E402


class Clock:
    def __init__(self):
        self.t = 0.0
        self.events = {}           # time -> callable

    def __call__(self):
        return self.t

    def sleep(self, s):
        end = self.t + s
        for at in sorted(self.events):
            if self.t < at <= end:
                self.t = at
                self.events.pop(at)()
        self.t = end


class Console:
    def __init__(self, baud=921600):
        self.baud = baud
        self.lines = collections.deque(maxlen=50)
        self.alive = True


class Finder:
    def __init__(self, hb_n=40):
        self.boots = 1
        self.hb_n = hb_n


class CheckConsole(unittest.TestCase):
    def setUp(self):
        self.c, self.f, self.clk = Console(), Finder(), Clock()

    def check(self):
        return txpath.check_console(self.c, self.f, clock=self.clk, sleep=self.clk.sleep)

    def test_matching_heartbeat_passes(self):
        self.clk.events[1.0] = lambda: self.c.lines.append("BORG HB n=41 up_ms=82000 heap=1 rxd_bytes=0")
        ok, why = self.check()
        self.assertTrue(ok, why)

    def test_a_heartbeat_of_another_board_fails(self):
        self.clk.events[1.0] = lambda: self.c.lines.append("BORG HB n=7 up_ms=14000 heap=1 rxd_bytes=0")
        ok, why = self.check()
        self.assertFalse(ok)
        self.assertIn("does not match", why)

    def test_silence_fails(self):
        ok, why = self.check()
        self.assertFalse(ok)
        self.assertIn("no heartbeat", why)

    def test_wrong_rate_never_checks(self):
        self.c.baud = 115200
        self.assertFalse(self.check()[0])

    def test_a_boot_at_opening_is_never_taken_but_checked_again(self):
        def boot():
            self.c.lines.append("BORG BOOT fw=0.7.1")
            self.f.boots += 1
        self.clk.events[0.5] = boot
        self.clk.events[1.0] = lambda: self.c.lines.append("BORG HB n=1 up_ms=2000 heap=1 rxd_bytes=0")
        # after the 5 s pause the node runs and its heartbeats match
        def later():
            self.f.hb_n = 4
            self.c.lines.append("BORG HB n=4 up_ms=8000 heap=1 rxd_bytes=0")
        self.clk.events[7.0] = later
        ok, why = self.check()
        self.assertTrue(ok, why)
        self.assertGreaterEqual(self.clk.t, 5.5)          # not in the first window

    def test_a_second_boot_leaves_wifi(self):
        def boot():
            self.c.lines.append("BORG BOOT fw=0.7.1")
        self.clk.events[0.5] = boot
        self.clk.events[6.0] = boot
        ok, why = self.check()
        self.assertFalse(ok)
        self.assertIn("after a boot", why)


    def test_a_boot_right_after_opening_is_not_cleared_away(self):
        # review #229: lines that came before the first look still count
        self.c.lines.append("BORG BOOT fw=0.7.1")
        self.c.lines.append("BORG HB n=40 up_ms=2000 heap=1 rxd_bytes=0")   # a stale hb_n could match
        self.clk.events[6.0] = lambda: self.c.lines.append("BORG HB n=41 up_ms=4000 heap=1 rxd_bytes=0")
        ok, why = self.check()
        self.assertTrue(ok, why)
        self.assertGreaterEqual(self.clk.t, 5.0)          # passed only in the second look


class SerialClose(unittest.TestCase):
    def test_close_ends_the_reader_before_the_fd_number_is_free(self):
        import os
        from unittest import mock
        from borg import radio_tx
        master, slave = os.openpty()
        try:
            with mock.patch("fcntl.ioctl"):                  # a pty has no DTR/RTS lines
                link = radio_tx.SerialLink(os.ttyname(slave), baud=921600)
            fd = link.fd
            self.assertTrue(link.close())                    # reader gone within the timeout
            self.assertFalse(link.alive)
            with self.assertRaises(OSError):
                os.fstat(fd)                                 # closed by the reader itself
            with self.assertRaises(OSError):
                link.write_raw(b"x")
        finally:
            os.close(master)
            os.close(slave)


class UsbPathInMonitor(unittest.TestCase):
    def test_a_failing_check_gives_the_console_back_and_keeps_wifi(self):
        import importlib.util
        from unittest import mock
        spec = importlib.util.spec_from_file_location("rx_monitor_t", ROOT / "tools/rx_monitor.py")
        mon = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mon)
        con = mock.Mock(baud=921600)
        with mock.patch.object(mon.radio_tx, "SerialLink", return_value=con), \
                mock.patch.object(mon.txpath, "check_console", return_value=(False, "no heartbeat")):
            self.assertIsNone(mon._usb_path("/dev/null", Finder()))
        con.close.assert_called_once()
        with mock.patch.object(mon.radio_tx, "SerialLink", return_value=con), \
                mock.patch.object(mon.txpath, "check_console", return_value=(True, "ok")):
            usb = mon._usb_path("/dev/null", Finder())
        self.assertIsInstance(usb, mon.usbframe.UsbLink)
        with mock.patch.object(mon.radio_tx, "SerialLink", side_effect=OSError("busy")):
            self.assertIsNone(mon._usb_path("/dev/null", Finder()))


class Link:
    def __init__(self, name, alive=True):
        self.name, self.alive, self.sent, self.audio = name, alive, [], []
        self.ptt_confirmed = None
        self.fail = False

    def _session(self):
        if not self.alive:
            raise OSError("down")

    def send(self, line):
        if self.fail:
            raise OSError("gone")
        self.sent.append(line)

    def send_audio(self, pcm):
        self.audio.append(pcm)


class PathLinkRules(unittest.TestCase):
    def test_usb_first_wifi_without_usb(self):
        w, u = Link("w"), Link("u")
        self.assertEqual(txpath.PathLink(w, u).path, "usb")
        self.assertEqual(txpath.PathLink(w, None).path, "wifi")
        u.alive = False
        self.assertEqual(txpath.PathLink(w, u).path, "wifi")

    def test_the_path_is_kept_for_the_whole_transmission(self):
        w, u = Link("w"), Link("u")
        p = txpath.PathLink(w, u)
        p._session()
        p.send("PTT K")
        p.send_audio(b"x")
        u.alive = False                                    # USB fails mid-transmission
        p.send("PTT K")                                    # no switch: the node's watchdog releases
        p.send_audio(b"y")
        self.assertEqual(u.sent, ["PTT K", "PTT K"])
        self.assertEqual(u.audio, [b"x", b"y"])
        self.assertEqual(w.sent, [])
        self.assertFalse(p.alive)
        p.send("PTT U")
        self.assertEqual(p.path, "wifi")                   # the next press takes the path that works
        p.send("PTT K")
        self.assertEqual(w.sent[-1], "PTT K")

    def test_release_goes_to_both_paths(self):
        w, u = Link("w"), Link("u")
        p = txpath.PathLink(w, u)
        p.send("PTT K")
        p.send("PTT U")
        self.assertEqual(u.sent[-1], "PTT U")
        self.assertEqual(w.sent, ["PTT U"])

    def test_a_dead_second_path_does_not_hide_the_release(self):
        w, u = Link("w"), Link("u")
        w.fail = True
        p = txpath.PathLink(w, u)
        p.send("PTT K")
        p.send("PTT U")                                    # no exception from the Wi-Fi side
        self.assertEqual(u.sent, ["PTT K", "PTT U"])
        u.fail = True
        with self.assertRaises(OSError):                   # the path that keyed failing is reported
            p.send("PTT U")

    def test_only_ptt_lines(self):
        with self.assertRaises(ValueError):
            txpath.PathLink(Link("w")).send("PROV CLEAR")


class FinderHeartbeat(unittest.TestCase):
    def test_hb_number_is_kept(self):
        sys.path.insert(0, str(ROOT / "tests"))
        from test_node_link import KEY, NODE, LO, telem
        f = NodeFinder(KEY, NODE)
        self.assertIsNone(f.hb_n)
        f.feed(telem(1, payload="BORG HB n=17 up_ms=34000 heap=1 rxd_bytes=0"), LO)
        self.assertEqual(f.hb_n, 17)
        f.feed(telem(2, payload="BORG PTT on up_ms=35000 src=net"), LO)
        self.assertEqual(f.hb_n, 17)


class MonitorWiring(unittest.TestCase):
    def test_usb_needs_tx_node_and_fails_back_to_wifi(self):
        src = (ROOT / "tools/rx_monitor.py").read_text()
        self.assertIn('ap.error("--tx-usb needs --tx-node (Wi-Fi stays the fallback)")', src)
        self.assertIn("txpath.PathLink(link, usb)", src)
        fn = src[src.index("def _usb_path"):src.index("def main(")]
        self.assertLess(fn.index("txpath.check_console(serial, finder)"), fn.index("usbframe.UsbLink(serial)"))
        self.assertIn("serial.close()", fn)
        self.assertIn("' · Weg: '", src)


if __name__ == "__main__":
    unittest.main()
