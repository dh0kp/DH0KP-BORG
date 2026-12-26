# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Audio over IP with a simulated radio (#9). Loopback sockets only, no hardware, no RF."""
import pathlib
import random
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg.audio import control  # noqa: E402
from borg.audio.control import ControlEndpoint, ControlSession  # noqa: E402
from borg.audio.jitter import JitterBuffer  # noqa: E402
from borg.audio.packet import (HEADER_SIZE, Codec, Packet, PacketError,  # noqa: E402
                               seq_diff)
from borg.audio.sim import (ChannelConfig, LoopbackUdp, SimulatedChannel,  # noqa: E402
                            SimulatedRadio, StreamSpec, ToneSource, peak,
                            require_loopback, run_loopback)
from borg.guard import LOCAL, TxConfig, TxGuard, TxState  # noqa: E402

FRAME = 160  # 20 ms at 8 kHz


def pkt(seq, ts=None, payload=None, codec=Codec.PCM16_8K, stream=7):
    return Packet(stream, seq % 65536, (ts if ts is not None else seq * FRAME) % 2**32,
                  codec, payload if payload is not None else bytes(2 * FRAME))


class PacketTests(unittest.TestCase):
    def test_roundtrip_both_codecs(self):
        for codec, n in ((Codec.PCM16_8K, 160), (Codec.PCM16_16K, 320)):
            p = Packet(0xDEADBEEF, 65535, 2**32 - 1, codec, ToneSource(codec, n)())
            data = p.encode()
            self.assertEqual(len(data), HEADER_SIZE + 2 * n)
            self.assertEqual(Packet.decode(data), p)
            self.assertEqual(p.samples, n)
        self.assertEqual(Codec.PCM16_16K.sample_rate, 16000)

    def test_strict_validation(self):
        good = pkt(1).encode()
        bad = {
            "short": good[:HEADER_SIZE - 1],
            "magic": b"XX" + good[2:],
            "version": good[:2] + b"\x02" + good[3:],
            "codec": good[:3] + b"\x09" + good[4:],
            "length+1": good + b"\x00",
            "truncated": good[:-1],
            "odd payload": (good[:14] + (3).to_bytes(2, "big") + b"\x00\x00\x00"),
        }
        for name, data in bad.items():
            with self.subTest(name), self.assertRaises(PacketError):
                Packet.decode(data)
        for kwargs in ({"seq": 65536}, {"codec": 3}, {"payload": b"\x00"},
                       {"payload": bytes(1922)}):
            args = dict(stream_id=1, seq=0, timestamp=0, codec=Codec.PCM16_8K, payload=b"")
            args.update(kwargs)
            with self.subTest(kwargs), self.assertRaises(PacketError):
                Packet(**args)

    def test_fuzz_random_bytes_never_crash(self):
        rng = random.Random(9)
        good = pkt(3).encode()
        accepted = 0
        for i in range(5000):
            if i % 2:
                data = bytes(rng.randrange(256) for _ in range(rng.randrange(64)))
            else:  # mutate a valid packet
                b = bytearray(good)
                for _ in range(rng.randrange(1, 4)):
                    b[rng.randrange(len(b))] = rng.randrange(256)
                data = bytes(b[:rng.randrange(len(b) + 1)]) if rng.random() < 0.3 else bytes(b)
            try:
                p = Packet.decode(data)
            except PacketError:
                continue
            accepted += 1
            self.assertEqual(p.encode(), data)  # whatever is accepted is canonical
        self.assertGreater(accepted, 0)

    def test_sequence_wraparound(self):
        self.assertEqual(seq_diff(0, 65535), 1)
        self.assertEqual(seq_diff(65535, 0), -1)
        self.assertEqual(seq_diff(10, 65530), 16)
        jb = JitterBuffer(Codec.PCM16_8K, FRAME, target_depth=2)
        for s in range(65533, 65533 + 6):
            self.assertEqual(jb.push(pkt(s)), "received")
        seqs = [jb.pop().seq for _ in range(6)]
        self.assertEqual(seqs, list(range(65533, 65539)))
        self.assertEqual((jb.stats.lost, jb.stats.played), (0, 6))


class JitterTests(unittest.TestCase):
    def jb(self, depth=3):
        return JitterBuffer(Codec.PCM16_8K, FRAME, target_depth=depth)

    def test_prefill_then_fixed_playout(self):
        jb = self.jb()
        self.assertTrue(jb.pop().concealed)
        jb.push(pkt(0)); jb.push(pkt(1))  # noqa: E702
        self.assertFalse(jb.started)
        jb.push(pkt(2))
        self.assertTrue(jb.started)
        self.assertEqual([jb.pop().seq for _ in range(3)], [0, 1, 2])
        self.assertEqual(jb.stats.lost, 0)

    def test_loss_concealed_with_silence(self):
        jb = self.jb(2)
        for s in (0, 1, 3):
            jb.push(pkt(s, payload=b"\x01\x00" * FRAME))
        frames = [jb.pop() for _ in range(4)]
        self.assertEqual([f.concealed for f in frames], [False, False, True, False])
        self.assertEqual(frames[2].payload, bytes(2 * FRAME))
        self.assertEqual((jb.stats.lost, jb.stats.played), (1, 3))

    def test_duplicate_reordered_late(self):
        jb = self.jb(2)
        self.assertEqual(jb.push(pkt(0)), "received")
        self.assertEqual(jb.push(pkt(2)), "received")
        self.assertEqual(jb.push(pkt(1)), "reordered")
        self.assertEqual(jb.push(pkt(1)), "duplicate")
        jb.pop(); jb.pop(); jb.pop()  # noqa: E702
        self.assertEqual(jb.push(pkt(0)), "duplicate")   # already played
        jb.pop()                                         # slot 3 concealed
        self.assertEqual(jb.push(pkt(3)), "late")
        s = jb.stats
        self.assertEqual((s.received, s.reordered, s.duplicate, s.late, s.lost, s.played),
                         (3, 1, 2, 1, 1, 3))

    def test_rejects_other_stream_codec_size_and_overflow(self):
        jb = JitterBuffer(Codec.PCM16_8K, FRAME, target_depth=1, capacity=8)
        self.assertEqual(jb.push(pkt(0)), "received")
        self.assertEqual(jb.push(pkt(1, stream=8)), "rejected")
        self.assertEqual(jb.push(pkt(1, codec=Codec.PCM16_16K)), "rejected")
        self.assertEqual(jb.push(pkt(1, payload=bytes(10))), "rejected")
        self.assertEqual(jb.push(pkt(50)), "overflow")
        self.assertEqual((jb.stats.rejected, jb.stats.overflow), (3, 1))


class LoopbackTests(unittest.TestCase):
    def test_non_loopback_bind_refused(self):
        for host in ("0.0.0.0", "", "::", "::1", "localhost", "192.0.2.1", "127.0.0.2"):
            with self.subTest(host), self.assertRaises(ValueError):
                LoopbackUdp(host)
        with LoopbackUdp() as u:
            self.assertEqual(u.address[0], "127.0.0.1")
            self.assertNotEqual(u.address[1], 0)
            with self.assertRaises(ValueError):
                u.send(b"x", ("192.0.2.1", 9))
        with self.assertRaises(ValueError):
            require_loopback("0.0.0.0")

    def test_channel_is_deterministic(self):
        cfg = ChannelConfig(delay_ms=10, jitter_ms=20, loss=0.2, reorder=0.1, seed=42)
        runs = []
        for _ in range(2):
            ch = SimulatedChannel(cfg)
            out = []
            for t in range(200):
                ch.submit(bytes([t]), t)
                out += [(t, d) for d in ch.due(t)]
            runs.append((out, ch.dropped))
        self.assertEqual(runs[0], runs[1])

    def test_end_to_end_measured_within_tolerance(self):
        for depth in (4, 1):
            with self.subTest(depth=depth):
                self._end_to_end(depth)

    def _end_to_end(self, depth):
        n = 500
        cfg = ChannelConfig(delay_ms=40, jitter_ms=30, loss=0.05, seed=9)
        played = []
        spec = StreamSpec(ToneSource(Codec.PCM16_8K, FRAME), played.append, cfg,
                          target_depth=depth, stream_id=11, seq0=65400, ts0=2**32 - 800)
        (r,) = run_loopback([spec], n)
        self.assertEqual(r.sent, n)
        self.assertEqual((r.malformed, r.foreign), (0, 0))
        self.assertAlmostEqual(r.loss_rate, cfg.loss, delta=0.03)
        # Transit = configured delay plus jitter, measured from timestamps.
        self.assertGreaterEqual(r.transit_ms["min"], 40)
        self.assertLessEqual(r.transit_ms["max"], 70)
        self.assertAlmostEqual(r.transit_ms["mean"], 55, delta=3)
        # Fixed playout: constant end-to-end latency, bounded by delay+jitter+buffer.
        lat = r.latency_ms
        self.assertEqual(lat["min"], lat["max"])
        self.assertGreaterEqual(lat["min"], 40 + (depth - 1) * 20)
        self.assertLessEqual(lat["min"], 70 + depth * 20)
        # Every frame was played or concealed; concealment = channel loss + late.
        s = r.jitter
        self.assertEqual(s.played + s.lost, n)
        self.assertEqual(len(played), n)
        self.assertEqual(s.lost, round(r.loss_rate * n) + s.late)
        self.assertEqual(s.received + s.late, r.arrived_unique)
        if depth == 1:  # a buffer shallower than the jitter must produce late packets
            self.assertGreater(s.late, 0)
        else:
            self.assertEqual(s.late, 0)

    def test_reorder_and_duplicates_counted(self):
        cfg = ChannelConfig(delay_ms=20, reorder=0.1, reorder_ms=30, duplicate=0.05, seed=3)
        spec = StreamSpec(ToneSource(Codec.PCM16_16K, 320), lambda p: None, cfg,
                          codec=Codec.PCM16_16K, target_depth=4)
        (r,) = run_loopback([spec], 300)
        self.assertEqual(r.loss_rate, 0.0)
        self.assertGreater(r.jitter.reordered, 0)
        self.assertGreater(r.jitter.duplicate, 0)
        self.assertEqual(r.jitter.played + r.jitter.lost, 300)


class SafetyTests(unittest.TestCase):
    def guard(self):
        return TxGuard(TxConfig(link_timeout_s=2.0), now=0.0)

    def test_audio_alone_never_keys(self):
        g = self.guard()
        g.set_hw_inhibit(False, 0.0)
        self.assertTrue(g.authorize(LOCAL, 0.0))
        g.heartbeat(0.0)  # armed, link alive: only a PTT request is missing
        radio = SimulatedRadio(Codec.PCM16_8K, FRAME, ptt=lambda: g.ptt)
        loud = ToneSource(Codec.PCM16_8K, FRAME, amplitude=32000)
        self.assertGreater(peak(loud()), 30000)
        rx = []
        specs = [StreamSpec(loud, radio.feed_tx, ChannelConfig(delay_ms=10), stream_id=1),
                 StreamSpec(radio.rx_frame, rx.append, ChannelConfig(delay_ms=10),
                            stream_id=2)]
        (tx_r, rx_r) = run_loopback(specs, 50)
        self.assertEqual(tx_r.jitter.played, 50)
        self.assertEqual(len(rx), 50)
        self.assertFalse(g.ptt)
        self.assertEqual(g.state, TxState.ARMED)
        self.assertEqual(radio.tx_on_air, 0)
        self.assertEqual(radio.tx_discarded, 50)
        self.assertFalse(any("keyed" in e for _, e in g.events))

    def test_no_ptt_call_outside_control(self):
        pkg = ROOT / "src" / "borg" / "audio"
        for f in pkg.glob("*.py"):
            if f.name == "control.py":
                continue
            src = f.read_text()
            for name in ("request_ptt", "authorize", "guard", "heartbeat"):
                self.assertNotIn(name + "(", src, f"{f.name} calls {name}")

    def test_control_keys_only_inside_local_authorization(self):
        g = self.guard()
        g.set_hw_inhibit(False, 0.0)
        g.authorize(LOCAL, 0.0)
        s = ControlSession(g, source="net", timeout_s=0.5)
        s.handle(control.encode("hb"), 0.0)
        self.assertTrue(s.handle(control.encode("ptt", True), 0.1))
        self.assertTrue(g.ptt)
        s.handle(control.encode("ptt", False), 0.2)
        self.assertFalse(g.ptt)
        with self.assertRaises(ValueError):
            ControlSession(g, source=LOCAL)
        with self.assertRaises(ValueError):
            ControlSession(g, timeout_s=5.0)  # longer than the guard link watchdog

    def test_control_timeout_releases_ptt(self):
        g = self.guard()
        g.set_hw_inhibit(False, 0.0)
        g.authorize(LOCAL, 0.0)
        s = ControlSession(g, source="net", timeout_s=0.5)
        s.handle(control.encode("hb"), 0.0)
        s.handle(control.encode("ptt", True), 0.1)
        self.assertTrue(g.ptt)
        s.tick(0.5)
        self.assertTrue(g.ptt)       # within the control timeout
        s.tick(0.7)                  # control silent > 0.5 s, guard link (2 s) still ok
        self.assertFalse(g.ptt)
        self.assertEqual(g.state, TxState.ARMED)
        self.assertEqual(s.timeouts, 1)

    def test_close_and_malformed_never_key(self):
        g = self.guard()
        g.set_hw_inhibit(False, 0.0)
        g.authorize(LOCAL, 0.0)
        s = ControlSession(g, source="net", timeout_s=0.5)
        bad = [b"", b"{", b'{"v":1,"type":"ptt","on":1}', b'{"v":true,"type":"hb"}',
               b'{"v":1,"type":"authorize"}', b'{"v":2,"type":"ptt","on":true}',
               b'{"v":1,"type":"ptt","on":true,"x":0}', b"\xff" * 10, b"[" * 300,
               pkt(1).encode()]
        for i, data in enumerate(bad):
            self.assertFalse(s.handle(data, 0.01 * i))
        self.assertEqual(s.rejected, len(bad))
        self.assertFalse(g.ptt)
        self.assertIsNone(g.last_heartbeat)  # malformed data does not feed the watchdog
        s.handle(control.encode("hb"), 0.2)
        s.handle(control.encode("ptt", True), 0.2)
        self.assertTrue(g.ptt)
        s.close(0.3)
        self.assertFalse(g.ptt)

    def test_shadow_without_local_authorization_never_keys(self):
        g = self.guard()
        g.set_hw_inhibit(False, 0.0)  # inhibit released, but nobody authorized locally
        ep = ControlEndpoint(ControlSession(g, source="shadow", timeout_s=0.5))
        radio = SimulatedRadio(Codec.PCM16_8K, FRAME, ptt=lambda: g.ptt)
        loud = ToneSource(Codec.PCM16_8K, FRAME, amplitude=32000)
        try:
            with LoopbackUdp() as client:
                for i in range(20):
                    now = 0.1 * i
                    client.send(control.encode("hb"), ep.address)
                    client.send(control.encode("ptt", True), ep.address)
                    client.send(b'{"v":1,"type":"authorize"}', ep.address)
                    got = 0
                    while got < 2:  # hb and ptt are valid; "authorize" is rejected
                        got += ep.poll(now, timeout=1.0)
                    radio.feed_tx(loud())
                    self.assertFalse(g.ptt)
        finally:
            ep.close(2.0)
        self.assertEqual(g.state, TxState.INHIBITED)
        self.assertEqual(radio.tx_on_air, 0)
        self.assertGreaterEqual(ep.session.rejected, 1)
        self.assertTrue(any(e == "deny-ptt:shadow" for _, e in g.events))

    def test_udp_control_timeout_releases(self):
        g = self.guard()
        g.set_hw_inhibit(False, 0.0)
        g.authorize(LOCAL, 0.0)
        ep = ControlEndpoint(ControlSession(g, source="net", timeout_s=0.5))
        try:
            with LoopbackUdp() as client:
                client.send(control.encode("hb"), ep.address)
                client.send(control.encode("ptt", True), ep.address)
                got = 0
                while got < 2:
                    got += ep.poll(0.0, timeout=1.0)
                self.assertTrue(g.ptt)
                self.assertEqual(ep.poll(1.0), 0)  # nothing arrives: control link lost
                self.assertFalse(g.ptt)
        finally:
            ep.close(1.0)


if __name__ == "__main__":
    unittest.main()
