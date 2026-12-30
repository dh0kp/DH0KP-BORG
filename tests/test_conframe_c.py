# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""The firmware's console reader (conframe.c) against the Python reference (#23). Stage A.

Compiles conframe.c with the host C compiler (CC, default cc) and feeds both readers the same
bytes. Skipped without a compiler."""
import array
import os
import pathlib
import random
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg.node import usbframe as U  # noqa: E402

CC = os.environ.get("CC", "cc")
HAVE_CC = shutil.which(CC.split()[0]) is not None


def scenario():
    """(time_ms, bytes) records: text, frames, damage, cuts, idle ticks, random garbage."""
    rnd = random.Random(7)
    pcm = array.array("h", (rnd.randint(-30000, 30000) for _ in range(320))).tobytes()
    evil = (b"PTT K\n" * 120)[:640]
    recs, t = [], 0
    recs.append((t, b"PTT K\r\nPROV X\n" + b"A" * 400 + b"\nok\n"))
    recs.append((t, U.pack(b"T", 0, pcm) + U.pack(b"K", 1) + U.pack(b"T", 2, evil) + U.pack(b"U", 3)))
    bad = bytearray(U.pack(b"T", 4, pcm))
    bad[100] ^= 0xFF
    recs.append((t, bytes(bad) + b"PTT K\n" + U.pack(b"K", 5)))              # CRC error, text in HUNT
    big = bytearray(U.pack(b"T", 6, pcm[:20]))
    big[6:8] = (300).to_bytes(2, "little")                                      # n too large ...
    recs.append((t, bytes(big) + U.pack(b"K", 7) + U.pack(b"U", 8) + bytes(600)))   # ... swallows two frames
    recs.append((t, b"\xa5\x5a\x01T\x00\x00" + (999).to_bytes(2, "little") + U.pack(b"K", 9)))
    recs.append((t, U.pack(b"T", 10, pcm)[:100]))                               # cut frame
    t += 25
    recs.append((t, b""))
    recs.append((t, b"PTT"))                                                     # cut line
    t += 25
    recs.append((t, b""))
    recs.append((t, U.pack(b"U", 11)))
    recs.append((t + 60, U.pack(b"K", 12)[:5]))
    recs.append((t + 120, U.pack(b"K", 12)[5:]))                                 # late poll: no cut
    for _ in range(50):
        t += 1
        recs.append((t, bytes(rnd.getrandbits(8) for _ in range(rnd.randint(1, 700)))))
    t += 30
    recs.append((t, b""))
    data = U.pack(b"T", 13, pcm) + b"tail\n"
    for i in range(0, len(data), 7):                                             # in small pieces
        recs.append((t, data[i:i + 7]))
    return recs


def python_events(recs):
    p, lines = U.FrameParser(), []
    for t, d in recs:
        for e in p.feed(d, t / 1000):
            if e[0] == "text":
                lines.append("L " + e[1].encode("ascii").hex())
            else:
                lines.append(f"F {e[1].decode()} {e[2]} {len(e[3]) // 2} {zlib.crc32(e[3]) & 0xFFFFFFFF:08x}")
    lines.append(f"C {p.crc_err} {p.bad_frame} {p.cut_frame} {p.cut_line}")
    g = U.SeqGate()
    for s in (0, 0, 2, 1, 65535, 3):
        lines.append(f"S {s} {int(g.accept(s))}")
    return lines


@unittest.skipUnless(HAVE_CC, f"no C compiler ({CC})")
class ConframeC(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.exe = pathlib.Path(cls.tmp.name) / "harness"
        src = ROOT / "firmware/borg-node/main"
        subprocess.run(CC.split() + ["-std=c11", "-Wall", "-Wextra", "-Werror", "-O1", f"-I{src}",
                                     str(src / "conframe.c"), str(ROOT / "tests/c/conframe_harness.c"),
                                     "-o", str(cls.exe)], check=True)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_same_events_as_the_python_reference(self):
        recs = scenario()
        blob = b"".join(struct.pack("<IH", t, len(d)) + d for t, d in recs)
        out = subprocess.run([str(self.exe)], input=blob, capture_output=True, check=True).stdout.decode("ascii", "replace")
        got = out.splitlines()
        want = python_events(recs)
        self.assertEqual(got[:-1], want)
        self.assertIn("F K 7 0", "\n".join(want))                  # the swallowed frames were found
        self.assertIn("F U 8 0", "\n".join(want))
        self.assertNotIn("L " + b"PTT K".hex(), want[2:])         # the line in HUNT never counted

    def test_upsample_line(self):
        out = subprocess.run([str(self.exe)], input=b"", capture_output=True, check=True).stdout.decode("ascii", "replace")
        self.assertEqual(out.splitlines()[-1], "U 100 200 300 100 -100 -300 100 500 900")


class FirmwareRules(unittest.TestCase):
    """main.c and netctl.c keep the rules of ADR-0019 amendment 3 (source checks, run everywhere)."""

    @classmethod
    def setUpClass(cls):
        d = ROOT / "firmware/borg-node/main"
        cls.main = (d / "main.c").read_text()
        cls.net = (d / "netctl.c").read_text()
        cls.ev = cls.main[cls.main.index("static void con_event"):cls.main.index("static void ptt_task")]

    def test_one_path_per_keying(self):
        k = self.ev[self.ev.index("r->type == 'K'"):self.ev.index("r->type == 'T'")]
        self.assertLess(k.index("if (p->keyed && s_path != PATH_USB)"), k.index("ptt_key("))
        net = self.main[self.main.index("if (nc == 'K') {"):]
        self.assertLess(net.index("if (st.keyed && s_path == PATH_USB)"), net.index("ptt_key("))
        self.assertIn("if (!ptt_audio_from_net()) {", self.net)            # Wi-Fi T not into a USB keying
        self.assertLess(self.net.index("if (!ptt_audio_from_net()) {"), self.net.index("audio_tx_pcm(pcm, samples)"))

    def test_usb_audio_only_while_keyed_over_usb(self):
        self.assertIn("r->type == 'T' && p->keyed && s_path == PATH_USB", self.ev)

    def test_release_works_on_every_path_and_resets_seq(self):
        u = self.ev[self.ev.index("r->type == 'U'"):self.ev.index("r->type == 'K'")]
        self.assertIn('ptt_release("host", &p->keyed);', u)              # no path check before it
        self.assertNotIn("s_path", u)
        self.assertIn("cf_seq_reset(&p->gate);", u)
        tail = self.main[self.main.index('ptt_release("nosignal", &st.keyed);'):]
        block = tail[tail.index("if (!st.keyed) {"):tail.index("vTaskDelay(")]
        self.assertIn("cf_seq_reset(&st.gate);", block)

    def test_u_frame_never_dropped_and_text_k_keeps_the_path(self):
        # review #227: a U frame releases whatever its seq; a text K does not feed another path
        self.assertLess(self.ev.index("r->type == 'U'"), self.ev.index("cf_seq_accept(&p->gate, r->seq)"))
        line = self.main[self.main.index("static void con_line"):self.main.index("static void con_event")]
        k = line[line.index('strcmp(line, "PTT K") == 0'):]
        self.assertLess(k.index("if (p->keyed && s_path != PATH_TEXT)"), k.index("ptt_key("))

    def test_usb_report_after_every_release_of_a_usb_keying(self):
        # 0.7.2: one BORG USBA line per transmission over USB frames, whatever ended it
        self.assertIn('out("BORG USBA frames=%"', self.main)
        loop = self.main[self.main.index("static void ptt_task"):]
        tail = loop[loop.index('ptt_release("nosignal", &st.keyed);'):]
        self.assertLess(tail.index("usb_report(&st, &rd);"), tail.index("cf_seq_reset(&st.gate);"))
        k = self.ev[self.ev.index("r->type == 'K'"):self.ev.index("r->type == 'T'")]
        self.assertLess(k.index("ptt_key("), k.index("p->usb_tx = true;"))   # only a K that really keyed

    def test_nosignal_also_for_usb_audio(self):
        self.assertIn("st.keyed && s_path != PATH_TEXT && (uint32_t)now - s_signal_ms > PTT_NOSIGNAL_MS", self.main)
        self.assertIn("ptt_signal();", self.ev)

    def test_idle_only_on_a_quiet_poll_and_room_for_frames(self):
        loop = self.main[self.main.index("static void ptt_task"):]
        self.assertIn("if (polled == 0) {\n            cf_idle(", loop)
        self.assertIn("uart_driver_install(CON_UART, 8192,", self.main)
        cf = (ROOT / "firmware/borg-node/main/conframe.c").read_text()
        feed = cf[cf.index("void cf_feed"):]
        self.assertNotIn("cf_idle", feed)
        self.assertNotIn("hunt(", cf)                                       # iterative, no recursion

    def test_console_at_921600(self):
        cfg = (ROOT / "firmware/borg-node/sdkconfig.defaults").read_text()
        self.assertIn("CONFIG_ESP_CONSOLE_UART_BAUDRATE=921600", cfg)
        self.assertIn('"conframe.c"', (ROOT / "firmware/borg-node/main/CMakeLists.txt").read_text())


if __name__ == "__main__":
    unittest.main()
