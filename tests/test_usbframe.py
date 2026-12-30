# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""USB console frames (ADR-0019 amendment 3, #23): pack, the node's reader, seq rule. Stage A."""
import array
import math
import pathlib
import random
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg.node import usbframe as U  # noqa: E402


def pcm(n, v=1000):
    return array.array("h", [v] * n).tobytes()


class Pack(unittest.TestCase):
    def test_layout_and_crc(self):
        f = U.pack(b"T", 7, pcm(320))
        self.assertEqual(f[:2], b"\xa5\x5a")
        self.assertEqual(len(f), 8 + 640 + 4)
        self.assertEqual(f[2], 1)
        self.assertEqual(f[3:4], b"T")
        self.assertEqual(int.from_bytes(f[4:6], "little"), 7)
        self.assertEqual(int.from_bytes(f[6:8], "little"), 320)

    def test_bad_inputs(self):
        for args in ((b"X", 0), (b"T", 0, b""), (b"T", 0, pcm(321)), (b"K", 0, pcm(1)), (b"T", 1 << 16, pcm(1)),
                     (b"T", -1, pcm(1)), (b"T", 0, b"\x00")):
            with self.assertRaises(ValueError):
                U.pack(*args)

    def test_frames_never_start_with_ascii(self):
        self.assertGreaterEqual(U.pack(b"K", 0)[0], 0x80)


class Parser(unittest.TestCase):
    def setUp(self):
        self.p = U.FrameParser()

    def test_text_and_frames_share_the_line(self):
        data = b"PTT K\n" + U.pack(b"T", 0, pcm(5)) + U.pack(b"K", 1) + b"PROV X\n" + U.pack(b"U", 2)
        ev = self.p.feed(data, 0.0)
        self.assertEqual([e[0] if e[0] == "text" else e[1] for e in ev], ["text", b"T", b"K", "text", b"U"])
        self.assertEqual(ev[0][1], "PTT K")
        self.assertEqual(ev[1][3], pcm(5))

    def test_ptt_text_inside_audio_is_never_text(self):
        evil = (b"PTT K\n" * 100)[:640]                        # PCM bytes that look like commands
        ev = self.p.feed(U.pack(b"T", 0, evil), 0.0)
        self.assertEqual(ev, [("frame", b"T", 0, evil)])

    def test_crc_error_hunts_and_accepts_no_text(self):
        bad = bytearray(U.pack(b"T", 0, pcm(10)))
        bad[-1] ^= 1
        ev = self.p.feed(bytes(bad) + b"PTT K\n" + U.pack(b"K", 1), 0.0)
        self.assertEqual(self.p.crc_err, 1)
        self.assertEqual(ev, [("frame", b"K", 1, b"")])        # the text line in HUNT is dropped

    def test_bad_n_does_not_skip_bytes(self):
        hdr = b"\xa5\x5a\x01T\x00\x00" + (999).to_bytes(2, "little")   # n out of range
        good = U.pack(b"K", 3)
        ev = self.p.feed(hdr + good, 0.0)
        self.assertEqual(self.p.bad_frame, 1)
        self.assertEqual(ev, [("frame", b"K", 3, b"")])

    def test_sync_found_inside_a_bad_frame(self):
        # the hunt starts at the byte after the old sync, so a frame inside the garbage is found
        good = U.pack(b"U", 9)
        ev = self.p.feed(b"\xa5\x00" + good, 0.0)
        self.assertEqual(ev, [("frame", b"U", 9, b"")])

    def test_idle_ends_hunt_and_cuts_a_partial_frame(self):
        f = U.pack(b"T", 0, pcm(100))
        self.p.feed(f[:50], 0.0)                                # cable pulled mid-frame
        self.p.feed(b"", U.IDLE_S + 0.001)                      # the poll that finds the line quiet
        ev = self.p.feed(b"PTT U\n", U.IDLE_S + 0.002)
        self.assertEqual(self.p.cut_frame, 1)
        self.assertEqual(ev, [("text", "PTT U")])
        bad = bytearray(U.pack(b"K", 0))
        bad[-1] ^= 1
        self.p.feed(bytes(bad), 1.0)
        self.assertEqual(self.p.feed(b"PTT U\n", 1.0), [])     # in HUNT
        self.p.feed(b"", 1.0 + U.IDLE_S + 0.001)
        self.assertEqual(self.p.feed(b"PTT U\n", 1.0 + U.IDLE_S + 0.002), [("text", "PTT U")])

    def test_a_cut_text_line_does_not_swallow_the_next_frame(self):
        # review #225: "PTT" without a newline, then 20 ms quiet, then a frame
        self.p.feed(b"PTT", 0.0)
        self.p.feed(b"", U.IDLE_S + 0.001)
        ev = self.p.feed(U.pack(b"U", 4), U.IDLE_S + 0.002)
        self.assertEqual(self.p.cut_line, 1)
        self.assertEqual(ev, [("frame", b"U", 4, b"")])

    def test_a_late_poll_with_bytes_is_no_gap(self):
        # the node polls every 10 ms; a poll delayed by 50 ms that finds the rest of a frame
        # in the UART buffer must not cut it
        f = U.pack(b"T", 0, pcm(100))
        self.p.feed(f[:50], 0.0)
        self.assertEqual(self.p.feed(f[50:], 0.05), [("frame", b"T", 0, pcm(100))])
        self.assertEqual(self.p.cut_frame, 0)

    def test_random_garbage_never_yields_a_frame_or_crash(self):
        rnd = random.Random(1)
        frames = 0
        for _ in range(200):
            for e in self.p.feed(bytes(rnd.getrandbits(8) for _ in range(500)), 0.0):
                frames += e[0] == "frame"
        self.assertEqual(frames, 0)

    def test_byte_by_byte_equals_bulk(self):
        data = b"A\n" + U.pack(b"T", 1, pcm(7)) + b"B\n"
        p2 = U.FrameParser()
        one = [e for b in data for e in p2.feed(bytes([b]), 0.0)]
        self.assertEqual(one, self.p.feed(data, 0.0))


class Seq(unittest.TestCase):
    def test_first_after_reset_then_ahead_only(self):
        g = U.SeqGate()
        self.assertTrue(g.accept(0))                            # first frame of a press, seq 0
        self.assertFalse(g.accept(0))
        self.assertTrue(g.accept(2))
        self.assertFalse(g.accept(1))
        self.assertEqual((g.dups, g.late), (1, 1))
        g.reset()
        self.assertTrue(g.accept(0))                            # a new press after U
        g.last = 0xFFFF
        self.assertTrue(g.accept(3))                            # wrap within the window


class Resample(unittest.TestCase):
    def test_length_and_1750_hz_kept(self):
        n = 4800
        src = array.array("h", (int(10000 * math.sin(2 * math.pi * 1750 * i / 48000)) for i in range(n))).tobytes()
        out = array.array("h")
        out.frombytes(U.downsample_48k_to_16k(src))
        self.assertEqual(len(out), n // 3)
        rms = math.sqrt(sum(v * v for v in out) / len(out))
        self.assertGreater(rms, 10000 / math.sqrt(2) * 0.95)    # the box filter loses < 5 % at 1750 Hz


class FakeSerial:
    baud = U.BAUD
    alive = True

    def __init__(self):
        self.data = b""

    def write_raw(self, d):
        self.data += d


class Link(unittest.TestCase):
    def frames(self, s):
        return [e for e in U.FrameParser().feed(s.data, 0.0)]

    def test_press_keys_with_k_frames_audio_in_20_ms_frames_and_releases(self):
        s = FakeSerial()
        link = U.UsbLink(s)
        link.send_audio(pcm(480))                          # before keying: dropped
        link.send("PTT K")
        for _ in range(5):
            link.send_audio(pcm(480, 300))                # 5 x 10 ms at 48 kHz
        link.send("PTT K")
        link.send("PTT U")
        ev = self.frames(s)
        self.assertNotIn("text", [e[0] for e in ev])      # never text in frame mode
        self.assertEqual([e[1] for e in ev], [b"K", b"T", b"T", b"K", b"T", b"U"])
        self.assertEqual([e[2] for e in ev], [0, 1, 2, 3, 4, 5])
        self.assertEqual([len(e[3]) // 2 for e in ev if e[1] == b"T"], [320, 320, 160])
        link.send("PTT K")                                 # the next press starts at 0
        self.assertEqual(self.frames(s)[-1][1:3], (b"K", 0))

    def test_only_frame_baud(self):
        s = FakeSerial()
        s.baud = 115200
        with self.assertRaises(ValueError):
            U.UsbLink(s)

    def test_node_sink_paces_usb_frames(self):
        s = FakeSerial()
        link = U.UsbLink(s)
        link.send("PTT K")
        sink = U.sink_factory(link)()
        sink.write(bytes(4 * 480 * 10))                    # 100 ms stereo 48 kHz
        sink.close()
        t = [e for e in self.frames(s) if e[1] == b"T"]
        self.assertEqual(sum(len(e[3]) for e in t) // 2, 1600)                 # 100 ms at 16 kHz


class SerialBaud(unittest.TestCase):
    def test_auto_keeps_921600_when_the_node_answers_else_115200(self):
        from borg import radio_tx
        from unittest import mock
        made = []

        class Fake:
            def __init__(self, path, baud=115200):
                self.baud, self.lines, self.closed = baud, [], False
                if baud == answering:
                    self.lines.append("BORG HB n=1")
                made.append(self)

            def close(self):
                self.closed = True
                return True

        t = [0.0]

        def sleep(s):
            t[0] += s
        for answering, want in ((921600, [921600]), (115200, [921600, 115200]), (None, [921600, 115200])):
            made.clear()
            t[0] = 0.0
            with mock.patch.object(radio_tx.SerialLink, "__init__", Fake.__init__), \
                    mock.patch.object(radio_tx.SerialLink, "close", Fake.close, create=True):
                logged = []
                link = radio_tx.SerialLink.auto("/dev/x", sleep=sleep, clock=lambda: t[0], log=logged.append)
            self.assertEqual(bool(logged), answering is None)      # silence on both rates is said
            self.assertEqual([m.baud for m in made], want)
            self.assertEqual(link.baud, want[-1])
            self.assertTrue(all(m.closed for m in made[:-1]))   # the 921600 try is given back
        # a heartbeat 2.4 s after opening (no reset, unlucky phase) still keeps 921600
        class Late(Fake):
            def __init__(self, path, baud=115200):
                Fake.__init__(self, path, baud)
                self.lines = _LateLines(t, 2.4)

        class _LateLines(list):
            def __init__(self, clock, at):
                super().__init__()
                self.clock, self.at = clock, at

            def __bool__(self):
                return self.clock[0] >= self.at
        made.clear()
        t[0] = 0.0
        answering = None
        with mock.patch.object(radio_tx.SerialLink, "__init__", Late.__init__), \
                mock.patch.object(radio_tx.SerialLink, "close", Fake.close, create=True):
            link = radio_tx.SerialLink.auto("/dev/x", sleep=sleep, clock=lambda: t[0], log=lambda m: None)
        self.assertEqual(link.baud, 921600)
        # a reader that does not stop is never reopened over
        with mock.patch.object(radio_tx.SerialLink, "__init__", Fake.__init__), \
                mock.patch.object(radio_tx.SerialLink, "close", lambda self: False, create=True):
            t[0] = 0.0
            with self.assertRaises(OSError):
                radio_tx.SerialLink.auto("/dev/x", sleep=sleep, clock=lambda: t[0], log=lambda m: None)

    def test_serial_link_opens_at_921600_and_writes_frames_whole(self):
        import os
        import termios
        from borg import radio_tx
        from unittest import mock
        master, slave = os.openpty()
        try:
            with mock.patch("fcntl.ioctl"):                  # a pty has no DTR/RTS lines
                link = radio_tx.SerialLink(os.ttyname(slave), baud=921600)
            self.assertEqual(termios.tcgetattr(link.fd)[4], termios.B921600)
            f = U.pack(b"K", 0)
            link.write_raw(f)
            self.assertEqual(os.read(master, 64), f)
            with self.assertRaises(ValueError):
                radio_tx.SerialLink(os.ttyname(slave), baud=9600)
            self.assertTrue(link.close())
        finally:
            os.close(master)
            os.close(slave)


if __name__ == "__main__":
    unittest.main()
