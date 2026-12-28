# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""ADR-0019 host side (#23): control lines, audio datagrams, OTA trailer. Stage A.

Localhost sockets only; no hardware, nothing transmitted."""
import importlib.util
import os
import pathlib
import socket
import stat
import struct
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg.node import link as L  # noqa: E402
from borg.node import telemetry as T  # noqa: E402

KEY = bytes(range(32))
NODE = "borg-4f7e04"
NBOOT = "1a2b3c4d"
LO = ("127.0.0.1", 47801)


def telem(seq, boot=NBOOT, payload="BORG HB n=1", key=KEY, node=NODE):
    return T.sign(key, f"BORG/1 node={node} boot={boot} seq={seq} {payload}").encode()


def finder(boot=NBOOT):
    f = L.NodeFinder(KEY, NODE)
    f.feed(telem(1, boot), LO)
    return f


class ControlTests(unittest.TestCase):
    def test_round_trip(self):
        line = L.control_line(KEY, NODE, NBOOT, 0xDEADBEEF, 7, "ota", "port=4000 size=12 sha=" + "a" * 64)
        self.assertTrue(line.startswith(f"BORG/1C node={NODE} nboot={NBOOT} hboot=deadbeef seq=7 cmd=ota port=4000"))
        self.assertLessEqual(len(line), L.MAX_CONTROL)
        m = L.parse_control(KEY, line.encode())
        self.assertEqual((m["hboot"], m["seq"], m["cmd"], m["args"]["size"]), (0xDEADBEEF, 7, "ota", "12"))

    def test_wrong_mac_and_garbage(self):
        line = L.control_line(KEY, NODE, NBOOT, 1, 1, "sub")
        self.assertIsNone(L.parse_control(bytes(32), line.encode()))
        bad = line[:-1] + ("0" if line[-1] != "0" else "1")
        for d in (bad.encode(), b"", b"\xff" * 10, line.encode()[:-5], line.encode() + b" ", b"x" * 500, None, 5):
            self.assertIsNone(L.parse_control(KEY, d))

    def test_bad_fields_refused(self):
        for args in (("BORG-1", NBOOT, 1, 1, "sub"), (NODE, "XYZ", 1, 1, "sub"), (NODE, NBOOT, 1, 0, "sub"),
                     (NODE, NBOOT, 1 << 32, 1, "sub"), (NODE, NBOOT, 1, 1, "sub mac=1")):
            with self.assertRaises(ValueError):
                L.control_line(KEY, *args)

    def test_acceptor_nboot_replay_session(self):
        acc = L.ControlAcceptor(KEY, NODE, NBOOT)
        ln = lambda **k: L.control_line(KEY, k.get("node", NODE), k.get("nboot", NBOOT),  # noqa: E731
                                        k.get("hboot", 1), k["seq"], k.get("cmd", "sub")).encode()
        self.assertIsNotNone(acc.accept(ln(seq=1)))
        self.assertIsNone(acc.accept(ln(seq=1)))                        # replay
        self.assertIsNone(acc.accept(ln(seq=2, nboot="00000000")))      # old boot
        self.assertIsNone(acc.accept(ln(seq=2, node="borg-000000")))
        self.assertIsNotNone(acc.accept(ln(seq=3, cmd="ptt_k")))
        self.assertIsNone(acc.accept(ln(seq=1, hboot=2)))               # new session while keyed
        self.assertIsNotNone(acc.accept(ln(seq=4, cmd="ptt_u")))
        self.assertIsNotNone(acc.accept(ln(seq=1, hboot=2)))            # released: takes over


class AudioTests(unittest.TestCase):
    PCM = struct.pack("<480h", *range(-240, 240))

    def test_round_trip_and_layout(self):
        p = L.pack_audio(KEY, "R", 0x1A2B3C4D, 5, 9, self.PCM)
        self.assertEqual(len(p), 20 + 960 + 16)
        self.assertEqual(p[:4], b"BAR\x01")
        self.assertEqual(struct.unpack_from("<IIIHH", p, 4), (0x1A2B3C4D, 5, 9, 48000, 480))
        m = L.unpack_audio(KEY, p)
        self.assertEqual((m["type"], m["seq"], m["pcm"]), ("R", 9, self.PCM))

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


class LinkSockets(unittest.TestCase):
    """A fake node: one localhost UDP socket standing in for port 47802."""

    def setUp(self):
        self.node = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.node.bind(("127.0.0.1", 0))
        self.node.settimeout(2)
        self.finder = finder()
        self.link = L.NodeLink(KEY, self.finder, want_audio=False, control_port=self.node.getsockname()[1],
                               bind=("127.0.0.1", 0), hboot=0x01020304)

    def tearDown(self):
        self.link.close()
        self.node.close()

    def recv(self):
        return self.node.recvfrom(2048)

    def test_ptt_mapping_and_seq(self):
        acc = L.ControlAcceptor(KEY, NODE, NBOOT)
        self.link.send("PTT K")
        self.link.send("PTT U")
        cmds = []
        for _ in range(2):
            d, _ = self.recv()
            m = acc.accept(d)
            self.assertIsNotNone(m)
            cmds.append((m["cmd"], m["seq"], m["hboot"]))
        self.assertEqual(cmds, [("ptt_k", 1, 0x01020304), ("ptt_u", 2, 0x01020304)])
        with self.assertRaises(ValueError):
            self.link.send("PROV CLEAR")

    def test_unknown_node(self):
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

    def test_transmitter_uses_the_link(self):
        from borg import radio_tx
        sent = []
        with mock.patch.object(self.link, "command", side_effect=lambda c, a="": sent.append(c)):
            tx = radio_tx.Transmitter(self.link, L.sink_factory(self.link))
        self.assertEqual(sent, ["ptt_u"])
        self.assertTrue(tx.status["link_alive"])

    def test_r_audio_checks(self):
        port = self.link.sock.getsockname()
        pcm = bytes(960)
        nb = int(NBOOT, 16)
        good = lambda seq, **k: L.pack_audio(KEY, k.get("typ", "R"), k.get("nboot", nb),  # noqa: E731
                                             k.get("hboot", 0x01020304), seq, pcm, k.get("rate", 48000))
        for pkt in (good(1, typ="T"), good(1, nboot=5), good(1, hboot=0), good(1, rate=8000),
                    L.pack_audio(bytes(32), "R", nb, 0x01020304, 1, pcm)):
            self.assertFalse(self.link.accept_audio(pkt, LO))
        self.assertFalse(self.link.accept_audio(good(1), ("127.0.0.9", 1)))   # not the node's address
        self.assertTrue(self.link.accept_audio(good(1), LO))
        self.assertFalse(self.link.accept_audio(good(1), LO))                 # replay
        self.node.sendto(good(3), port)                                       # over the real socket
        deadline = time.monotonic() + 2
        while self.link.audio.qsize() < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
        src = L.NodeAudioSource(self.link, timeout=0.2)
        self.assertEqual(src.read(), pcm)
        self.assertEqual(len(src.read()), 2 * 960)                            # seq 2 filled with silence
        self.assertEqual(src.gaps, 1)
        with self.assertRaises(OSError):
            src.read()

    def test_new_boot_resets_replay_without_gap_fill(self):
        pcm = b"\1\0" * 480
        self.assertTrue(self.link.accept_audio(L.pack_audio(KEY, "R", int(NBOOT, 16), 0x01020304, 50, pcm), LO))
        self.finder.feed(telem(1, boot="0000beef"), LO)
        self.assertTrue(self.link.accept_audio(L.pack_audio(KEY, "R", 0xBEEF, 0x01020304, 1, pcm), LO))
        src = L.NodeAudioSource(self.link, timeout=0.2)
        self.assertEqual((src.read(), src.read()), (pcm, pcm))

    def test_sub_thread(self):
        link = L.NodeLink(KEY, self.finder, want_audio=True, control_port=self.node.getsockname()[1],
                          bind=("127.0.0.1", 0))
        try:
            d, _ = self.recv()
            self.assertEqual(L.parse_control(KEY, d)["cmd"], "sub")
        finally:
            link.close()


class SinkTests(unittest.TestCase):
    def make(self):
        self.now = [0.0]
        self.sleeps = []

        def sleep(s):
            self.sleeps.append(s)
            self.now[0] += s
        self.sent = []
        link = mock.Mock()
        link._target.return_value = ("127.0.0.1", NBOOT)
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
            import contextlib
            import io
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

    def test_serve_over_localhost(self):
        M = self.M
        from cryptography.hazmat.primitives.asymmetric import ec
        blob = L.build_ota(b"\xe9" + bytes(5000), "borg-node-esp32s3-n16r8-ota", ec.generate_private_key(ec.SECP256R1()))
        node = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        node.bind(("127.0.0.1", 0))
        node.settimeout(5)
        link = L.NodeLink(KEY, finder(), want_audio=False, control_port=node.getsockname()[1], bind=("127.0.0.1", 0))
        got = {}

        def fake_node():
            d, _ = node.recvfrom(2048)
            m = L.parse_control(KEY, d)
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
        import threading
        th = threading.Thread(target=fake_node)
        th.start()
        try:
            ok = M.serve(blob, link, timeout=5, retries=1, bind_ip="127.0.0.1", log=lambda m: None)
            th.join(5)
        finally:
            link.close()
            node.close()
        self.assertTrue(ok)
        self.assertEqual(got["data"], blob)
        import hashlib
        self.assertEqual(got["cmd"]["args"]["sha"], hashlib.sha256(blob).hexdigest())
        self.assertEqual(got["cmd"]["cmd"], "ota")


class RxMonitorCliTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("rx_monitor_nl", ROOT / "tools" / "rx_monitor.py")
        cls.M = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.M)

    def test_option_rules(self):
        import contextlib
        import io
        for argv in (["--node", NODE, "--device", "/dev/snd/pcmC1D0c"], ["--tx-node", "--test-tone"],
                     ["--node", NODE, "--tx-node", "--tx-serial", "/dev/ttyUSB0", "--tx-device", "/dev/snd/pcmC1D0p"],
                     ["--node", NODE, "--reconnect"]):
            with self.subTest(argv=argv), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                self.M.main(argv)


if __name__ == "__main__":
    unittest.main()
