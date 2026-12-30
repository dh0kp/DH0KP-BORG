# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""ADR-0019 host side (#23): control lines, sessions, audio datagrams, OTA trailer. Stage A.

Localhost sockets only; no hardware, nothing transmitted."""
import contextlib
import hashlib
import importlib.util
import io
import os
import pathlib
import socket
import stat
import struct
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg.node import link as L  # noqa: E402
from borg.node import telemetry as T  # noqa: E402

try:
    import cryptography  # noqa: F401
    HAVE_CRYPTO = True
except ImportError:
    HAVE_CRYPTO = False
need_crypto = unittest.skipUnless(HAVE_CRYPTO, "the cryptography package is not installed")

KEY = bytes(range(32))
NODE = "borg-4f7e04"
NBOOT = "1a2b3c4d"
HBOOT = 0x01020304
LO = ("127.0.0.1", 47801)


def telem(seq, boot=NBOOT, payload="BORG HB n=1", key=KEY, node=NODE):
    return T.sign(key, f"BORG/1 node={node} boot={boot} seq={seq} {payload}").encode()


def finder(boot=NBOOT):
    f = L.NodeFinder(KEY, NODE)
    f.feed(telem(1, boot), LO)
    return f


def line(seq, cmd="sub", snonce=0, hboot=HBOOT, nboot=NBOOT, node=NODE, args=""):
    return L.control_line(KEY, node, nboot, hboot, snonce, seq, cmd, args).encode()


class ControlTests(unittest.TestCase):
    def test_round_trip(self):
        ln = L.control_line(KEY, NODE, NBOOT, 0xDEADBEEF, 0xCAFE, 7, "ota", "port=4000 size=12 sha=" + "a" * 64)
        self.assertTrue(ln.startswith(f"BORG/1C node={NODE} nboot={NBOOT} hboot=deadbeef snonce=0000cafe seq=7 "
                                      "cmd=ota port=4000"))
        self.assertLessEqual(len(ln), L.MAX_CONTROL)
        m = L.parse_control(KEY, ln.encode())
        self.assertEqual((m["hboot"], m["snonce"], m["seq"], m["cmd"], m["args"]["size"]),
                         (0xDEADBEEF, 0xCAFE, 7, "ota", "12"))

    def test_wrong_mac_and_garbage(self):
        ln = L.control_line(KEY, NODE, NBOOT, 1, 0, 1, "sub")
        self.assertIsNone(L.parse_control(bytes(32), ln.encode()))
        bad = ln[:-1] + ("0" if ln[-1] != "0" else "1")
        leading = T.sign(KEY, f"BORG/1C node={NODE} nboot={NBOOT} hboot=00000001 snonce=00000000 seq=01 cmd=sub")
        for d in (bad.encode(), b"", b"\xff" * 10, ln.encode()[:-5], ln.encode() + b" ", b"x" * 500, None, 5,
                  leading.encode()):
            self.assertIsNone(L.parse_control(KEY, d))

    def test_bad_fields_refused(self):
        for args in (("BORG-1", NBOOT, 1, 0, 1, "sub"), (NODE, "XYZ", 1, 0, 1, "sub"), (NODE, NBOOT, 1, 0, 0, "sub"),
                     (NODE, NBOOT, 0, 0, 1, "sub"), (NODE, NBOOT, 1 << 32, 0, 1, "sub"),
                     (NODE, NBOOT, 1, 1 << 32, 1, "sub"), (NODE, NBOOT, 1, 0, 1, "sub mac=1"),
                     (NODE, NBOOT, 1, 0, 1, "toolongcmd")):
            with self.assertRaises(ValueError):
                L.control_line(KEY, *args)

    def test_session_reply(self):
        r = L.session_reply(KEY, NODE, NBOOT, HBOOT, 0xABCDEF01).encode()
        self.assertEqual(L.parse_session(KEY, r), {"node": NODE, "nboot": NBOOT, "hboot": HBOOT, "snonce": 0xABCDEF01})
        self.assertIsNone(L.parse_session(bytes(32), r))
        for d in (r[:-1], b"", None, r.replace(b"1S", b"1C")):
            self.assertIsNone(L.parse_session(KEY, d))


class AcceptorTests(unittest.TestCase):
    def acc(self):
        nonces = iter([0, 0x11111111, 0x22222222, 0x33333333, 0x44444444])
        return L.ControlAcceptor(KEY, NODE, NBOOT, rand=lambda: next(nonces))

    def test_opening_rules(self):
        a = self.acc()
        self.assertIsNone(a.accept(line(1, "ptt_k")))                  # snonce 0: only sub
        self.assertIsNone(a.accept(line(1, "ota", args="port=1 size=1 sha=" + "0" * 64)))
        self.assertIsNotNone(a.accept(line(5)))                        # any seq opens
        self.assertEqual(a.snonce, 0x11111111)                         # 0 is never drawn
        self.assertEqual(L.parse_session(KEY, a.reply.encode())["snonce"], 0x11111111)
        self.assertIsNotNone(a.accept(line(1, "ptt_k", snonce=0x11111111)))   # seq restarts per session
        self.assertTrue(a.keyed)
        self.assertIsNone(a.accept(line(9)))                           # no new session while keyed
        self.assertIsNone(a.accept(line(1, "ptt_u", snonce=0x11111111)))      # replay of seq 1
        self.assertIsNone(a.accept(line(2, "ptt_u", snonce=0x11111111, hboot=9)))
        self.assertIsNone(a.accept(line(2, "ptt_u", snonce=0x11111111, nboot="00000000")))
        self.assertIsNone(a.accept(line(2, "ptt_u", snonce=0x11111111, node="borg-000000")))
        self.assertIsNotNone(a.accept(line(2, "ptt_u", snonce=0x11111111)))
        self.assertIsNotNone(a.accept(line(3, "ota", snonce=0x11111111, args="port=1 size=1 sha=" + "0" * 64)))
        self.assertIsNone(a.accept(line(1)))                           # no new session during OTA
        self.assertIsNotNone(a.accept(line(4, "ptt_k", snonce=0x11111111)))
        self.assertFalse(a.keyed)                                      # no keying during OTA

    def test_replay_of_an_old_session_never_keys(self):
        """Reviewer's attack (#201): record session A, let session B run, replay A."""
        a = self.acc()
        recorded = [line(1)]                                           # A: opening sub
        a.accept(recorded[0])
        na = a.snonce
        recorded += [line(1, "ptt_k", snonce=na), line(2, "ptt_k", snonce=na), line(3, "ptt_u", snonce=na)]
        for d in recorded[1:]:
            self.assertIsNotNone(a.accept(d))
        self.assertIsNotNone(a.accept(line(2)))                        # B opens (same host, same hboot)
        nb = a.snonce
        self.assertNotEqual(na, nb)
        a.accept(line(1, "ptt_k", snonce=nb))
        a.accept(line(2, "ptt_u", snonce=nb))                          # B released
        self.assertFalse(a.keyed)
        for d in recorded:                                             # replay A in full
            a.accept(d)
            self.assertFalse(a.keyed)
        # The replayed opening sub opened a session, but with a fresh nonce: A's keying lines carry na.
        self.assertNotIn(a.snonce, (0, na, nb))
        for d in recorded[1:]:
            self.assertIsNone(a.accept(d))
        self.assertFalse(a.keyed)


class AudioTests(unittest.TestCase):
    PCM = struct.pack("<480h", *range(-240, 240))

    def test_round_trip_and_layout(self):
        p = L.pack_audio(KEY, "R", 0x1A2B3C4D, 5, 9, self.PCM)
        self.assertEqual(len(p), 20 + 960 + 16)
        self.assertEqual(p[:4], b"BAR\x01")
        self.assertEqual(struct.unpack_from("<IIIHH", p, 4), (0x1A2B3C4D, 5, 9, 48000, 480))
        m = L.unpack_audio(KEY, p)
        self.assertEqual((m["type"], m["snonce"], m["seq"], m["pcm"]), ("R", 5, 9, self.PCM))

    def test_malformed_never_raises(self):
        p = L.pack_audio(KEY, "T", 1, 2, 3, self.PCM[:20])
        self.assertIsNotNone(L.unpack_audio(KEY, p))
        self.assertIsNone(L.unpack_audio(bytes(32), p))                 # wrong key
        flipped = bytearray(p)
        flipped[25] ^= 1
        cases = [bytes(flipped), p[:-1], p + b"\0", p[:10], b"", None, "BA",
                 b"BX" + p[2:], p[:2] + b"Q" + p[3:], p[:3] + b"\x02" + p[4:]]
        zero_n = bytearray(p)
        struct.pack_into("<H", zero_n, 18, 0)
        big_n = bytearray(p)
        struct.pack_into("<H", big_n, 18, 481)
        cases += [bytes(zero_n), bytes(big_n)]
        for c in cases:
            self.assertIsNone(L.unpack_audio(KEY, c))
        for n in (0, 481):
            with self.assertRaises(ValueError):
                L.pack_audio(KEY, "R", 1, 1, 1, bytes(2 * n))


class FinderTests(unittest.TestCase):
    def test_learns_address_and_new_boot(self):
        f = L.NodeFinder(KEY, NODE)
        self.assertIsNone(f.current())
        self.assertFalse(f.feed(telem(1, key=bytes(32)), LO))           # wrong key
        self.assertFalse(f.feed(telem(1, node="borg-000000"), LO))      # other node
        self.assertTrue(f.feed(telem(1), ("127.0.0.2", 47801)))
        self.assertEqual(f.current(), ("127.0.0.2", NBOOT))
        self.assertFalse(f.feed(telem(1), LO))                          # replay
        self.assertTrue(f.feed(telem(1, boot="99999999", payload="BORG PTT on up_ms=1"), LO))
        self.assertEqual(f.current(), ("127.0.0.1", "99999999"))
        self.assertTrue(f.ptt_on)
        self.assertEqual(f.wait(0.01, newer_than="99999999"), None)
        self.assertEqual(f.wait(0.01, newer_than=NBOOT), ("127.0.0.1", "99999999"))

    def test_alive_follows_the_heartbeat(self):
        now = [100.0]
        f = L.NodeFinder(KEY, NODE, clock=lambda: now[0])
        self.assertFalse(f.alive)
        f.feed(telem(1), LO)
        self.assertTrue(f.alive)
        now[0] += L.ALIVE_S + 0.1
        self.assertFalse(f.alive)


class FakeNode:
    """A localhost UDP socket standing in for port 47802, answering opening subs like the firmware."""

    def __init__(self, nboot=NBOOT):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.settimeout(2)
        self.acc = L.ControlAcceptor(KEY, NODE, nboot)
        self.port = self.sock.getsockname()[1]

    def step(self):
        """Receive one datagram; answer an opening. Returns the accepted line (or None) and the raw data."""
        d, addr = self.sock.recvfrom(2048)
        m = self.acc.accept(d)
        if self.acc.reply:
            self.sock.sendto(self.acc.reply.encode(), addr)
        return m, d

    def until(self, cmd):
        while True:
            m, _ = self.step()
            if m is not None and m["cmd"] == cmd and m["snonce"] != 0:
                return m

    def close(self):
        self.sock.close()


class LinkSockets(unittest.TestCase):
    def setUp(self):
        self.node = FakeNode()
        self.finder = finder()
        self.link = L.NodeLink(KEY, self.finder, want_audio=False, control_port=self.node.port,
                               bind=("127.0.0.1", 0), hboot=HBOOT, auto=False)
        self.link.tick()
        m, _ = self.node.step()                                       # the opening sub, answered
        self.assertEqual((m["cmd"], m["snonce"]), ("sub", 0))
        self.assertTrue(self.link.wait_session(2))
        self.assertEqual(self.link.snonce, self.node.acc.snonce)

    def tearDown(self):
        self.link.close()
        self.node.close()

    def r(self, seq, **k):
        return L.pack_audio(KEY, k.get("typ", "R"), k.get("nboot", int(NBOOT, 16)), k.get("snonce", self.link.snonce),
                            seq, k.get("pcm", bytes(960)), k.get("rate", 48000))

    def test_clone_on_waits_for_the_node_confirmation(self):
        # #6: the node drops cl_tx while clone mode is off; the host waits for "state=on"
        def node():
            self.node.until("cl_on")
            self.finder.feed(telem(2, payload="BORG CLONE state=on idle_ms=10000"), LO)
        th = threading.Thread(target=node)
        th.start()
        self.assertTrue(self.link.clone_on(confirm_s=2))
        th.join(2)

    def test_clone_on_is_repeated_and_reports_no_confirmation(self):
        self.assertFalse(self.link.clone_on(confirm_s=0.05, tries=3))
        cmds = []
        self.node.sock.settimeout(0.3)
        with contextlib.suppress(socket.timeout):
            while True:
                m, _ = self.node.step()
                if m is not None:
                    cmds.append(m["cmd"])
        self.assertEqual(cmds.count("cl_on"), 3)

    def test_clone_off_returns_the_node_byte_counts(self):
        self.link.clone_sent = 99
        self.finder.feed(telem(2, payload="BORG CLONE state=on idle_ms=10000"), LO)
        self.link.clone_on(confirm_s=0.05, tries=1)              # resets what was sent
        self.link.clone_write(bytes(40), gap_ms=10)              # two cl_tx lines, 32 + 8 bytes
        self.assertEqual(self.link.clone_sent, 40)

        def node():
            self.node.until("cl_off")
            self.finder.feed(telem(3, payload="BORG CLONE state=off reason=host tx_bytes=32 rx_bytes=0"), LO)
        th = threading.Thread(target=node)
        th.start()
        self.assertEqual(self.link.clone_off(confirm_s=2), (32, 0))
        th.join(2)
        self.assertIsNone(self.link.clone_off(confirm_s=0.05))   # no new state=off line

    def test_ptt_mapping_and_seq(self):
        self.link.send("PTT K")
        self.link.send("PTT U")
        m1, m2 = self.node.until("ptt_k"), self.node.until("ptt_u")
        self.assertEqual([(m["seq"], m["snonce"], m["hboot"]) for m in (m1, m2)],
                         [(1, self.link.snonce, HBOOT), (2, self.link.snonce, HBOOT)])
        with self.assertRaises(ValueError):
            self.link.send("PROV CLEAR")

    def test_no_session(self):
        link = L.NodeLink(KEY, L.NodeFinder(KEY, NODE), want_audio=False, bind=("127.0.0.1", 0))
        try:
            with self.assertRaises(OSError):
                link.send("PTT K")
            link.send("PTT U")                       # nothing to release: no error, nothing sent
            with self.assertRaises(OSError):
                L.NodeSink(link)
            self.assertFalse(link.alive)
        finally:
            link.close()
        self.link.drop_session()                     # node known, session not (yet) open
        with self.assertRaises(OSError):
            self.link.send("PTT K")
        with self.assertRaises(OSError):
            self.link.send_audio(bytes(960))
        self.link.send("PTT U")

    def test_forged_or_foreign_session_reply(self):
        old = self.link.snonce
        for d, addr in ((L.session_reply(bytes(32), NODE, NBOOT, HBOOT, 7), LO),     # wrong key
                        (L.session_reply(KEY, NODE, NBOOT, 99, 7), LO),              # other host
                        (L.session_reply(KEY, NODE, "00000000", HBOOT, 7), LO),      # old boot
                        (L.session_reply(KEY, NODE, NBOOT, HBOOT, 0), LO),           # zero nonce
                        (L.session_reply(KEY, NODE, NBOOT, HBOOT, 7), ("127.0.0.9", 1))):
            self.assertFalse(self.link.accept_session(d.encode(), addr))
        self.link._opened_at = -100.0                 # long after our opening: a replayed 1S is ignored
        self.assertFalse(self.link.accept_session(L.session_reply(KEY, NODE, NBOOT, HBOOT, 7).encode(), LO))
        self.assertEqual(self.link.snonce, old)

    def test_transmitter_uses_the_link(self):
        from borg import radio_tx
        sent = []
        with mock.patch.object(self.link, "command", side_effect=lambda c, a="": sent.append(c)):
            tx = radio_tx.Transmitter(self.link, L.sink_factory(self.link))
        self.assertEqual(sent, ["ptt_u"])
        self.assertTrue(tx.status["link_alive"])

    def test_t_audio_carries_the_session_nonce(self):
        self.link.send_audio(bytes(960))
        while True:
            d, _ = self.node.sock.recvfrom(2048)
            m = L.unpack_audio(KEY, d)
            if m is not None:
                break
        self.assertEqual((m["type"], m["snonce"], m["seq"], m["nboot"]), ("T", self.link.snonce, 1, int(NBOOT, 16)))

    def test_r_audio_checks(self):
        port = self.link.sock.getsockname()
        for pkt in (self.r(1, typ="T"), self.r(1, nboot=5), self.r(1, snonce=self.link.snonce ^ 1),
                    self.r(1, rate=8000), L.pack_audio(bytes(32), "R", int(NBOOT, 16), self.link.snonce, 1, bytes(960))):
            self.assertFalse(self.link.accept_audio(pkt, LO))
        self.assertFalse(self.link.accept_audio(self.r(1), ("127.0.0.9", 1)))   # not the node's address
        self.assertTrue(self.link.accept_audio(self.r(1), LO))
        self.assertFalse(self.link.accept_audio(self.r(1), LO))                 # replay
        self.node.sock.sendto(self.r(3), port)                                  # over the real socket
        deadline = time.monotonic() + 2
        while self.link.audio.qsize() < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
        src = L.NodeAudioSource(self.link, timeout=0.2)
        self.assertEqual(src.read(), bytes(960))
        self.assertEqual(len(src.read()), 2 * 960)                              # seq 2 filled with silence
        self.assertEqual(src.gaps, 1)
        with self.assertRaises(OSError):
            src.read()

    def test_new_boot_drops_the_session(self):
        pcm = b"\1\0" * 480
        self.assertTrue(self.link.accept_audio(self.r(50, pcm=pcm), LO))
        self.finder.feed(telem(1, boot="0000beef"), LO)
        self.assertFalse(self.link.accept_audio(L.pack_audio(KEY, "R", 0xBEEF, self.link.snonce, 51, pcm), LO))
        with self.assertRaises(OSError):
            self.link.send("PTT K")                                   # old session gone with the boot
        self.assertIsNone(self.link.snonce)
        node2 = FakeNode(nboot="0000beef")
        try:
            self.link.control_port = node2.port
            self.link.tick()                                          # re-opens with snonce 0
            m, _ = node2.step()
            self.assertEqual((m["cmd"], m["snonce"], m["nboot"]), ("sub", 0, "0000beef"))
            self.assertTrue(self.link.wait_session(2))
            self.assertTrue(self.link.accept_audio(L.pack_audio(KEY, "R", 0xBEEF, self.link.snonce, 1, pcm), LO))
            src = L.NodeAudioSource(self.link, timeout=0.2)
            self.assertEqual((src.read(), src.read()), (pcm, pcm))    # no gap fill across sessions
        finally:
            node2.close()

    def test_silent_session_is_reopened(self):
        now = [1000.0]
        self.link.clock = lambda: now[0]
        self.link.want_audio = True
        self.link._last_rx = now[0]
        self.link.finder.clock = lambda: now[0]
        self.link.finder.last_seen = now[0]
        old = self.link.snonce
        self.link.tick()                                              # in session: a sub with the nonce
        m = self.node.until("sub")
        self.assertEqual(m["snonce"], old)
        now[0] += L.SESSION_TIMEOUT_S + 0.1
        self.link.tick()                                              # silent: ptt_u, drop, open again
        self.assertEqual(self.node.until("ptt_u")["snonce"], old)
        m, _ = self.node.step()
        self.assertEqual((m["cmd"], m["snonce"]), ("sub", 0))
        self.assertTrue(self.link.wait_session(2))
        self.assertNotEqual(self.link.snonce, old)
        self.link.send("PTT K")
        self.assertEqual(self.node.until("ptt_k")["seq"], 1)          # seq restarts in the new session


    def _fake_clock(self):
        now = [1000.0]
        self.link.clock = lambda: now[0]
        self.link.finder.clock = lambda: now[0]
        self.link.finder.last_seen = now[0]
        self.link.want_audio = True
        self.link._last_rx = now[0]
        return now

    def _tick_and_ack(self):
        self.link.tick()                                              # sends sub
        self.node.until("sub")                                        # the fake node acks it
        end = time.monotonic() + 2
        n = self.link.acks
        while self.link.acks == n and time.monotonic() < end:
            time.sleep(0.01)

    def test_no_card_no_reopen(self):
        # bench 2026-12-29 (#23): without a sound card no R ever comes; the acks keep the session
        now = self._fake_clock()
        old = self.link.snonce
        for _ in range(10):
            now[0] += 1.0
            self._tick_and_ack()
        self.assertEqual(self.link.snonce, old)
        self.assertGreaterEqual(self.link.acks, 10)

    def test_node_lost_session_is_reopened(self):
        # review of #203: a short Wi-Fi loss ends the node's session (netctl_link_down) without
        # a long telemetry gap; the missing acks must make the host open a new one
        now = self._fake_clock()
        old = self.link.snonce
        self.node.acc.snonce = None                                   # the node dropped the session
        self.link.tick()                                              # sub with the old nonce: no ack
        self.assertIsNone(self.node.step()[0])
        now[0] += L.SESSION_TIMEOUT_S + 0.1
        self.link.tick()                                              # no ack for 3 s: ptt_u, re-open
        d, _ = self.node.sock.recvfrom(2048)                          # ptt_u with the old nonce
        self.assertIn(b"cmd=ptt_u", d)
        self.assertIn(("snonce=%08x" % old).encode(), d)
        m, _ = self.node.step()
        self.assertEqual((m["cmd"], m["snonce"]), ("sub", 0))
        self.assertTrue(self.link.wait_session(2))
        self.assertNotEqual(self.link.snonce, old)

    def test_late_ack_of_a_dropped_session_never_reopens_it(self):
        old = self.link.snonce
        with self.link._lock:
            self.link._drop_locked()
        late = L.session_reply(KEY, NODE, NBOOT, HBOOT, old).encode()
        self.assertFalse(self.link.accept_session(late, LO))
        self.assertIsNone(self.link.snonce)

    def test_replayed_ack_of_another_session_ignored(self):
        other = L.session_reply(KEY, NODE, NBOOT, HBOOT, (self.link.snonce or 1) ^ 0x5A5A).encode()
        self.link._opened_at = -100.0
        self.assertFalse(self.link.accept_session(other, LO))


class SinkTests(unittest.TestCase):
    def make(self):
        self.now = [0.0]
        self.sleeps = []

        def sleep(s):
            self.sleeps.append(s)
            self.now[0] += s
        self.sent = []
        link = mock.Mock()
        link._session.return_value = ("127.0.0.1", NBOOT, 5)
        link.send_audio.side_effect = lambda pcm: self.sent.append((self.now[0], pcm))
        return L.NodeSink(link, clock=lambda: self.now[0], sleep=sleep)

    def test_downmix_chunks_and_pacing(self):
        sink = self.make()
        stereo = struct.pack("<4h", 100, 300, -100, -300) * 480         # 960 frames = 20 ms
        for _ in range(50):                                             # 1 s, written as fast as possible
            sink.write(stereo)
        sink.close()
        self.assertEqual(len(self.sent), 100)
        self.assertTrue(all(len(p) == 960 for _, p in self.sent))
        self.assertEqual(struct.unpack_from("<2h", self.sent[0][1]), (200, -200))
        for i, (t, _) in enumerate(self.sent):                          # never more than 40 ms ahead
            self.assertLessEqual(i * 0.01 - t, L.SINK_LEAD_S + 1e-9)
        self.assertAlmostEqual(self.now[0], 0.99 - L.SINK_LEAD_S, places=6)

    def test_remainder_on_close_and_restart_after_stall(self):
        sink = self.make()
        sink.write(bytes(4 * 500))
        self.assertEqual(len(self.sent), 1)
        self.now[0] += 5.0                                              # stall: no burst afterwards
        sink.write(bytes(4 * 480))
        sink.close()
        self.assertEqual([len(p) for _, p in self.sent], [960, 960, 40])
        self.assertEqual(self.sleeps, [])


@need_crypto
class OtaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from cryptography.hazmat.primitives.asymmetric import ec
        cls.key = ec.generate_private_key(ec.SECP256R1())
        cls.app = b"\xe9" + os.urandom(3000)
        cls.board = "borg-node-esp32s3-n16r8-ota"

    def test_trailer_layout_and_verify(self):
        blob = L.build_ota(self.app, self.board, self.key)
        self.assertEqual(len(blob), len(self.app) + 118)
        t = blob[len(self.app):]
        self.assertEqual(t[:8], b"BORGSIG1")
        self.assertEqual(t[8:40], self.board.encode().ljust(32, b"\0"))
        length, siglen = struct.unpack_from("<IH", t, 40)
        self.assertEqual(length, len(self.app))
        self.assertTrue(1 <= siglen <= 72)
        self.assertEqual(t[46 + siglen:], bytes(72 - siglen))
        self.assertTrue(L.verify_ota(blob, self.key.public_key(), self.board))
        # the signature covers app || board field || length field, verified independently
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import ec
        self.key.public_key().verify(t[46:46 + siglen], self.app + t[8:44], ec.ECDSA(hashes.SHA256()))

    def test_refusals(self):
        from cryptography.hazmat.primitives.asymmetric import ec
        blob = L.build_ota(self.app, self.board, self.key)
        other = ec.generate_private_key(ec.SECP256R1()).public_key()
        self.assertFalse(L.verify_ota(blob, other, self.board))
        self.assertFalse(L.verify_ota(blob, self.key.public_key(), "borg-node-esp32-classic-ota"))
        tampered = bytearray(blob)
        tampered[100] ^= 1
        self.assertFalse(L.verify_ota(bytes(tampered), self.key.public_key(), self.board))
        for bad in (blob[:-1], blob[:118], b"", b"x" * 200, blob[:-118] + b"BORGSIG2" + blob[-110:]):
            self.assertIsNone(L.parse_ota(bad))
            self.assertFalse(L.verify_ota(bad, self.key.public_key(), self.board))
        for board in ("", "x" * 33, "a\0b"):
            with self.assertRaises(ValueError):
                L.build_ota(self.app, board, self.key)


class OtaToolTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("node_ota", ROOT / "tools" / "node_ota.py")
        cls.M = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.M)

    @need_crypto
    def test_keygen_build_and_refusals(self):
        M = self.M
        with tempfile.TemporaryDirectory() as d:
            kp = pathlib.Path(d) / "sub" / "ota.pem"
            key = M.keygen(kp)
            self.assertEqual(stat.S_IMODE(kp.stat().st_mode), 0o600)
            with self.assertRaises(FileExistsError):
                M.keygen(kp)
            with self.assertRaises(SystemExit):
                M.keygen(ROOT / "tests" / "never.pem")
            self.assertFalse((ROOT / "tests" / "never.pem").exists())
            app = pathlib.Path(d) / "borg-node.bin"
            app.write_bytes(b"\xe9" + bytes(100))
            out = pathlib.Path(d) / "x.ota"
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(M.main(["--build", str(app), "--profile", "borg-node-esp32s3-n16r8-ota",
                                         "--sign-key", str(kp), "--out", str(out)]), 0)
            self.assertTrue(L.verify_ota(out.read_bytes(), key.public_key(), "borg-node-esp32s3-n16r8-ota"))
            with self.assertRaises(SystemExit):
                M.build(app, "no-such-profile", key)
            app.write_bytes(b"\x00" * 10)
            with self.assertRaises(SystemExit):
                M.build(app, "borg-node-esp32s3-n16r8-ota", key)
            os.chmod(kp, 0o644)
            with self.assertRaises(SystemExit):
                M.load_signing_key(kp)

    def test_missing_cryptography_is_a_clear_error(self):
        with mock.patch.dict(sys.modules, {"cryptography": None}):
            with self.assertRaises(SystemExit) as cm:
                self.M.need_cryptography()
        self.assertIn("cryptography", str(cm.exception.code))

    def test_serve_over_localhost(self):
        blob = b"\xe9" + os.urandom(5000)                    # serving does not check the signature
        node = FakeNode()
        link = L.NodeLink(KEY, finder(), want_audio=False, control_port=node.port, bind=("127.0.0.1", 0))
        got = {}

        def fake_node():
            m = node.until("ota")
            got["cmd"] = m
            c = socket.create_connection(("127.0.0.1", int(m["args"]["port"])), timeout=5)
            buf = b""
            while len(buf) < int(m["args"]["size"]):
                part = c.recv(65536)
                if not part:
                    break
                buf += part
            c.close()
            got["data"] = buf
        th = threading.Thread(target=fake_node)
        th.start()
        try:
            ok = self.M.serve(blob, link, timeout=5, retries=1, bind_ip="127.0.0.1", log=lambda m: None, tcp_port=0)
            th.join(5)
        finally:
            link.close()
            node.close()
        self.assertTrue(ok)
        self.assertEqual(got["data"], blob)
        self.assertEqual(got["cmd"]["args"]["sha"], hashlib.sha256(blob).hexdigest())
        self.assertNotEqual(got["cmd"]["snonce"], 0)


class RxMonitorCliTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("rx_monitor_nl", ROOT / "tools" / "rx_monitor.py")
        cls.M = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.M)

    def test_option_rules(self):
        for argv in (["--node", NODE, "--device", "/dev/snd/pcmC1D0c"], ["--tx-node", "--test-tone"],
                     ["--node", NODE, "--tx-node", "--tx-serial", "/dev/ttyUSB0", "--tx-device", "/dev/snd/pcmC1D0p"],
                     ["--node", NODE, "--reconnect", "--key-file", "/nonexistent/node.key"]):
            with self.subTest(argv=argv), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                self.M.main(argv)


if __name__ == "__main__":
    unittest.main()
