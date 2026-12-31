# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""RX monitor (#23): capture is receive-only, levels, web endpoints. No audio device needed."""
import array
import io
import contextlib
import http.client
import importlib.util
import json
import math
import pathlib
import queue
import struct
import tempfile
import sys
import threading
import time
import unittest
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg.audio import alsa_capture as A  # noqa: E402

spec = importlib.util.spec_from_file_location("rx_monitor", ROOT / "tools" / "rx_monitor.py")
M = importlib.util.module_from_spec(spec)
spec.loader.exec_module(M)


def open_policy(until="2099-01-01T00:00:00Z"):
    from borg.ear.policy import Policy
    return Policy({"format": "borg.rx-policy", "version": "1", "decided_by": "test",
                   "decided_on": "2026-12-28",
                   "gates": {"live_processing": {"allow": True, "until": until}}})


class CaptureTests(unittest.TestCase):
    def test_only_capture_devices(self):
        for dev in ("/dev/snd/pcmC1D0c\n", "/dev/snd/pcmC1D0p", "/dev/snd/controlC1", "/dev/dsp", "/dev/snd/pcmC1D0c/../pcmC1D0p",
                    "pcmC1D0c"):
            with self.subTest(dev=dev), self.assertRaises(A.CaptureError):
                A.Capture(dev)

    def test_no_playback_code(self):
        src = (ROOT / "src/borg/audio/alsa_capture.py").read_text()
        self.assertIn("os.O_RDONLY", src)
        for word in ("WRITEI", "O_WRONLY", "O_RDWR", "os.write"):
            self.assertNotIn(word, src)

    def test_ioctl_numbers(self):
        # <sound/asound.h> on LP64: _IOWR('A', 0x11, 608), _IO('A', 0x40), _IOR('A', 0x51, 24)
        self.assertEqual((A.IOCTL_HW_PARAMS, A.IOCTL_PREPARE, A.IOCTL_READI_FRAMES),
                         (0xC2604111, 0x4140, 0x80184151))

    def test_hw_params_layout(self):
        b = A.hw_params(1, 48000, 1024, 8)
        self.assertEqual(len(b), 608)
        mask = lambda i: struct.unpack_from("<8I", b, 4 + 32 * i)  # noqa: E731
        self.assertEqual(mask(A.ACCESS)[0], 1 << A.ACCESS_RW_INTERLEAVED)
        self.assertEqual(mask(A.FORMAT)[0], 1 << A.FORMAT_S16_LE)
        interval = lambda p: struct.unpack_from("<3I", b, 260 + 12 * (p - 8))  # noqa: E731
        self.assertEqual(interval(A.RATE), (48000, 48000, 4))
        self.assertEqual(interval(A.CHANNELS), (1, 1, 4))
        self.assertEqual(interval(A.PERIOD_SIZE), (1024, 1024, 4))
        self.assertEqual(struct.unpack_from("<I", b, 512)[0], 0xFFFFFFFF)   # rmask


class LevelTests(unittest.TestCase):
    def test_rms_over_the_second(self):
        class Two:
            overruns, n = 0, 0

            def read(self):
                self.n += 1
                if self.n > 30:
                    raise OSError(5, "stop")
                time.sleep(0.04)
                v = 16384 if self.n % 2 else 0                 # half the periods loud, half silent
                return array.array("h", [v, -v] * 512).tobytes()
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            path = pathlib.Path(d) / "levels.jsonl"
            hub = M.Hub(Two(), str(path))
            hub.run()
            first = json.loads(path.read_text().splitlines()[0])
        self.assertIsNotNone(hub.status["error"])
        self.assertEqual(first["peak_dbfs"], -6.0)
        # Half the periods at -6 dBFS, half silent: RMS over the second is about -9 dBFS,
        # not the -6 dBFS of the loudest period.
        self.assertAlmostEqual(first["rms_dbfs"], -9.0, delta=0.6)

    def test_squelch_chain_runs_beside_the_capture(self):
        from borg.audio.rxchain import RxChain

        class Burst:
            overruns, n = 0, 0

            def read(self):
                self.n += 1
                if self.n > 120:
                    raise OSError(5, "stop")
                time.sleep(0.002)                            # faster than real time
                v = 8000 if 20 <= self.n < 70 else 0        # about 1 s of tone between silence
                return array.array("h", [round(v * math.sin(2 * math.pi * 1000 * (self.n * 1024 + i) / 48000))
                                         for i in range(1024)]).tobytes()   # 1 kHz, in the passband
        hub = M.Hub(Burst(), None, RxChain(in_rate=48000, channels=1, out_rate=16000))
        hub.chain_q = queue.Queue()                  # unbounded here: the test must not depend on CPU speed
        hub.run()
        sq = hub.status["squelch"]
        self.assertEqual(sq["segments"], 1)
        self.assertFalse(sq["open"])
        self.assertAlmostEqual(sq["last"]["duration_s"], 50 * 1024 / 48000, delta=0.05)
        self.assertEqual(sq["chain_drops"], 0)

    def test_chain_failure_is_reported_and_capture_goes_on(self):
        from borg.audio.rxchain import RxChain

        class Src:
            overruns, n = 0, 0

            def read(self):
                self.n += 1
                if self.n > 20:
                    raise OSError(5, "stop")
                time.sleep(0.005)
                return bytes(2048)

        class Broken(RxChain):
            def push(self, t, frame):
                raise RuntimeError("boom")
        hub = M.Hub(Src(), None, Broken(in_rate=48000, channels=1, out_rate=16000))
        q = hub.subscribe()
        hub.run()
        frames = 0
        while (x := q.get_nowait()) is not None:
            frames += 1
        self.assertEqual(frames, 20)                  # listeners got every frame
        self.assertEqual(hub.status["squelch"]["error"], "RuntimeError: boom")
        self.assertFalse(hub.status["squelch"]["open"])

    def test_reconnecting_source_and_live_status(self):
        from borg.audio.reconnect import Reconnecting

        class Src:
            overruns = 0

            def __init__(self, n):
                self.n = n

            def read(self):
                if self.n == 0:
                    raise OSError(19, "No such device")
                self.n -= 1
                time.sleep(0.002)
                return bytes(2048)
        plan = [Src(5), Src(5)]
        src = Reconnecting(lambda: plan.pop(0) if plan else (_ for _ in ()).throw(OSError(19, "gone")),
                           min_delay_s=0.001, max_delay_s=0.002)
        hub = M.Hub(src)
        q = hub.subscribe()
        th = threading.Thread(target=hub.run, daemon=True)
        th.start()
        frames = 0
        for _ in range(10):
            self.assertIsNotNone(q.get(timeout=2))
            frames += 1
        deadline = time.time() + 2
        while hub.snapshot()["source"]["state"] != "reconnecting" and time.time() < deadline:
            time.sleep(0.01)
        snap = hub.snapshot()["source"]
        self.assertEqual((frames, snap["state"], snap["reconnects"]), (10, "reconnecting", 1))
        self.assertIsNone(hub.status["error"])           # an outage is not the end of the monitor
        self.assertIsNone(hub.snapshot()["peak_dbfs"])  # no stale level during the outage
        src.stop()
        th.join(2)
        self.assertFalse(th.is_alive())

    def test_reconnect_waits_only_for_a_missing_card(self):
        from borg.audio import cards
        with self.assertRaises(cards.CardError) as cm:
            cards.capture_path("NoSuchCardHere", root=pathlib.Path("/nonexistent-borg-test"))
        self.assertTrue(M._card_missing(cm.exception))
        for msg in ("not a card id: '..'", "device must be 0..31", "more than one card with id 'X'; use --device"):
            self.assertFalse(M._card_missing(cards.CardError(msg)))
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            M.main(["--card-id", "bad id!", "--reconnect"])

    def test_reconnect_is_receive_only(self):
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            M.main(["--device", "/dev/snd/pcmC1D0c", "--reconnect", "--tx-serial", "/dev/ttyUSB0",
                    "--tx-device", "/dev/snd/pcmC1D0p"])
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            M.main(["--test-tone", "--reconnect"])

    def test_cw_candidates_per_segment_not_in_the_log(self):
        from borg.academy import morse
        from borg.audio.rxchain import RxChain
        import tempfile
        rate = 48000
        # 48 kHz is not a morse.tone_pcm16 rate: render at 16 kHz and repeat each sample 3 times
        pcm16k = morse.tone_pcm16([(False, 500)] + morse.keying_plan("DB0XX", morse.Timing(20))
                                  + [(False, 2500)], 16000, 800, 0.5)
        a16 = array.array("h")
        a16.frombytes(pcm16k)
        a48 = array.array("h", [v for v in a16 for _ in range(3)])

        class Src:
            overruns, pos = 0, 0

            def read(self):
                if self.pos >= len(a48):
                    raise OSError(5, "stop")
                fr = a48[self.pos:self.pos + 1024]
                self.pos += 1024
                time.sleep(0.001)
                return fr.tobytes()
        with tempfile.TemporaryDirectory() as d:
            log = pathlib.Path(d) / "levels.jsonl"
            hub = M.Hub(Src(), str(log), RxChain(in_rate=rate, channels=1, out_rate=16000), cw=True,
                         policy=open_policy())
            hub.chain_q = queue.Queue()
            hub.run()
            logged = log.read_text()
        snap = hub.snapshot()["cw"]
        self.assertIn("not confirmed", snap["note"])
        self.assertEqual([x["text"] for x in snap["decoded"]], ["DB0XX"])
        self.assertEqual(snap["decoded"][0]["pitch_hz"], 800)
        self.assertNotIn("DB0XX", logged)                  # never in the level log
        self.assertNotIn('"cw"', logged)
        self.assertNotIn("rx-decode-event", logged)

    @staticmethod
    def _cw_hub(squelch=None, policy=None):
        from borg.academy import morse
        from borg.audio.rxchain import RxChain
        pcm = morse.tone_pcm16([(False, 500)] + morse.keying_plan("DB0XX", morse.Timing(20))
                               + [(False, 2500)], 16000, 800, 0.5)
        hub = M.Hub(None, None, RxChain(in_rate=16000, channels=1, out_rate=16000,
                                         squelch=squelch), cw=True, policy=policy or open_policy())
        frames = [pcm[i:i + 2048] for i in range(0, len(pcm), 2048)]
        return hub, frames

    def _feed(self, hub, frames):
        for i, fr in enumerate(frames):
            hub._cw_step(bool(hub.chain.push(i * 1024 / 16000, fr)))
        hub.chain.flush()
        hub._cw_step(True)

    @staticmethod
    def _voice_frames():
        sys.path.insert(0, str(ROOT / "tests"))
        from test_ear_segclass import voice_like
        pcm = bytes(2 * 8000) + voice_like(16000, 4.0, f0=150.0, seed=11) + bytes(2 * 40000)
        return [pcm[i:i + 2048] for i in range(0, len(pcm), 2048)]

    def test_cw_text_only_from_tonal_keyed_segments(self):
        hub, frames = self._cw_hub()
        self._feed(hub, frames)
        snap = hub.snapshot()["cw"]
        self.assertEqual([(d["text"], d["class"]) for d in snap["decoded"]], [("DB0XX", "tonal_keyed")])
        self.assertEqual(snap["last_class"]["class"], "tonal_keyed")
        self.assertEqual(snap["suppressed"], [])

    def test_cw_voice_gives_no_text(self):
        hub, _ = self._cw_hub()
        self._feed(hub, self._voice_frames())
        snap = hub.snapshot()["cw"]
        self.assertEqual(snap["decoded"], [])                   # no CW text from voice
        self.assertIsNotNone(snap["last_class"])
        self.assertNotIn(snap["last_class"]["class"], ("tonal_keyed", "carrier"))
        for d in snap["suppressed"]:
            self.assertEqual(set(d), {"segment", "class", "reason", "chars"})   # no text kept
            self.assertNotEqual(d["class"], "tonal_keyed")

    def test_cw_characters_from_voice_are_counted_not_shown(self):
        from unittest import mock
        fake = [{"kind": "char", "t": 0.1, "text": "E", "code": ".", "known": True, "wpm": 20,
                 "snr_db": 20.0}, {"kind": "pause", "t": 0.5, "forced": False, "word_gap": True}]
        hub, _ = self._cw_hub()
        with mock.patch.object(M.CwDecoder, "flush", return_value=fake):
            self._feed(hub, self._voice_frames())
        snap = hub.snapshot()["cw"]
        self.assertEqual(snap["decoded"], [])
        self.assertTrue(snap["suppressed"])
        self.assertTrue(all(d["chars"] >= 1 and d["class"] != "tonal_keyed" for d in snap["suppressed"]))
        self.assertNotIn('"E"', json.dumps(snap["suppressed"]))

    def test_cw_no_candidate_from_a_dropped_burst(self):
        from borg.audio.segment import SquelchConfig
        hub, frames = self._cw_hub(SquelchConfig(min_s=10.0))   # the ~3 s ID is "too short"
        self._feed(hub, frames)
        self.assertTrue(hub.chain.dropped_ids)
        self.assertEqual(hub.snapshot()["cw"]["decoded"], [])

    def test_cw_error_stops_cw_only(self):
        from unittest import mock
        hub, frames = self._cw_hub()
        with mock.patch.object(M.CwDecoder, "feed", side_effect=RuntimeError("boom")), \
                contextlib.redirect_stderr(io.StringIO()):
            self._feed(hub, frames)
        cw = hub.snapshot()["cw"]
        self.assertEqual(cw["error"], "RuntimeError: boom")
        self.assertEqual(cw["decoded"], [])
        self.assertEqual(hub.chain.segment_count, 1)           # the squelch went on
        self.assertIsNone(hub.chain_error)

    def test_cw_result_counts_lost_frames(self):
        hub, frames = self._cw_hub()
        self._feed(hub, frames)
        d = hub.snapshot()["cw"]["decoded"]
        self.assertEqual([(x["text"], x["frames_lost"], x["first_char_uncertain"]) for x in d],
                         [("DB0XX", 0, False)])
        from borg.ear import events as E
        ev = d[0]["event"]                                   # RX decode event v1 (#180)
        self.assertEqual(E.validate(ev), [])
        self.assertEqual((ev["status"], ev["segment_id"], ev["result"]["text"]), ("candidate", 1, "DB0XX"))
        self.assertEqual(set(ev["radio"].values()), {None})     # nothing configured here
        from datetime import datetime
        seg_t0 = datetime.fromisoformat(ev["utc_start"].replace("Z", "+00:00")).timestamp()
        self.assertTrue(seg_t0 <= d[0]["start"] < seg_t0 + 2)  # first character after segment start

    def test_cw_without_policy_decodes_nothing(self):
        from borg.ear.policy import Policy
        for pol in (Policy.deny_all(), open_policy(until="2020-01-01T00:00:00Z")):
            hub, frames = self._cw_hub(policy=pol)
            self._feed(hub, frames)
            snap = hub.snapshot()["cw"]
            self.assertEqual(snap["decoded"], [])
            self.assertIn("policy denied", snap["error"])

    def test_cw_stops_when_the_gate_ends_mid_run(self):
        hub, frames = self._cw_hub()
        half = len(frames) // 3
        for i, fr in enumerate(frames[:half]):                     # no flush: mid segment
            hub._cw_step(bool(hub.chain.push(i * 1024 / 16000, fr)))
        self.assertIsNone(hub.snapshot()["cw"]["error"])
        hub.policy = open_policy(until="2020-01-01T00:00:00Z")     # as if time had passed
        for i, fr in enumerate(frames[half:], start=half):
            hub._cw_step(bool(hub.chain.push(i * 1024 / 16000, fr)))
        hub.chain.flush()
        hub._cw_step(True)
        snap = hub.snapshot()["cw"]
        self.assertEqual(snap["decoded"], [])
        self.assertIn("ended", snap["error"])
        self.assertNotIn("cw", hub.chain.fanout.health())       # no frames kept for a stopped decoder

    def test_cli_cw_needs_an_open_policy(self):
        with tempfile.TemporaryDirectory() as d:
            closed = pathlib.Path(d) / "p.json"
            closed.write_text((ROOT / "contracts/rx-policy.v1.example.json").read_text())
            for extra in ([], ["--rx-policy", str(closed)], ["--rx-policy", str(pathlib.Path(d) / "none")]):
                err = io.StringIO()
                with self.assertRaises(SystemExit), contextlib.redirect_stderr(err):
                    M.main(["--test-tone", "--squelch", "--cw"] + extra)
                self.assertIn("live_processing", err.getvalue())

    def test_cw_needs_squelch(self):
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            M.main(["--test-tone", "--cw"])

    def test_without_squelch_no_chain(self):
        self.assertNotIn("squelch", M.Hub(M.TestTone()).status)

    def test_levels(self):
        full = array.array("h", [32767, -32768] * 100).tobytes()
        p, r, c = M.level(full)
        self.assertGreater(p, -0.1)
        self.assertEqual(c, 200)
        half = array.array("h", [16384, -16384] * 100).tobytes()
        self.assertEqual(M.level(half)[:2], (-6.0, -6.0))
        self.assertEqual(M.level(b""), (-120.0, -120.0, 0))
        self.assertEqual(M.level(bytes(400))[:2], (-120.0, -120.0))


class WebTests(unittest.TestCase):
    def test_endpoints_with_test_tone(self):
        hub = M.Hub(M.TestTone())
        threading.Thread(target=hub.run, daemon=True).start()
        srv = M.ThreadingHTTPServer(("127.0.0.1", 0), M.handler(hub))
        srv.daemon_threads = True
        threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        try:
            page = urllib.request.urlopen(base + "/", timeout=5).read().decode()
            self.assertIn("BORG RX-Monitor", page)
            self.assertIn("Nur Empfang", page)
            with urllib.request.urlopen(base + "/pcm", timeout=5) as r:
                self.assertEqual(len(r.read(4096)), 4096)
            s = json.loads(urllib.request.urlopen(base + "/status", timeout=5).read())
            self.assertIn("peak_dbfs", s)
            with self.assertRaises(urllib.error.HTTPError):
                urllib.request.urlopen(base + "/x", timeout=5)
        finally:
            srv.shutdown()
            srv.server_close()

    def _serve(self, hub):
        srv = M.ThreadingHTTPServer(("127.0.0.1", 0), M.handler(hub))
        srv.daemon_threads = True
        threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return srv

    def test_foreign_host_header_is_refused(self):
        srv = self._serve(M.Hub(M.TestTone()))
        port = srv.server_address[1]
        for host, code in (("evil.example", 421), (f"evil.example:{port}", 421),
                           (f"127.0.0.1:{port}", 200), (f"localhost:{port}", 200)):
            with self.subTest(host=host):
                c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                c.request("GET", "/status", headers={"Host": host})
                r = c.getresponse()
                self.assertEqual(r.status, code)
                if code == 200:
                    self.assertIn("frame-ancestors 'none'", r.getheader("Content-Security-Policy"))
                c.close()

    def test_tailnet_needs_the_operator_login(self):
        srv = M.ThreadingHTTPServer(("127.0.0.1", 0), M.handler(M.Hub(M.TestTone()), None,
                                                                 ("station.tail0.ts.net", "op@example.org")))
        srv.daemon_threads = True
        threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        port = srv.server_address[1]
        good = {"Host": "station.tail0.ts.net", "Tailscale-User-Login": "op@example.org"}
        for method, h, code in (("GET", good, 200),
                                ("GET", {**good, "Host": f"127.0.0.1:{port}"}, 200),   # proxy rewrote Host
                                ("GET", {**good, "Tailscale-User-Login": "other@example.org"}, 403),
                                ("GET", {"Host": "station.tail0.ts.net"}, 403),        # tagged device, no login
                                ("GET", {"Host": f"127.0.0.1:{port}"}, 403),           # no login at all
                                ("GET", {**good, "Host": "evil.example"}, 403),
                                ("POST", {**good, "X-BORG-TX": "1"}, 403)):            # never TX
            with self.subTest(method=method, h=h):
                c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                c.request(method, "/status" if method == "GET" else "/tx/stop", body=b"" if method == "POST" else None,
                          headers=h)
                self.assertEqual(c.getresponse().status, code)
                c.close()

    def test_node_reconnect_keeps_the_link(self):
        # review of #204: a timeout must not close the shared link, audio later must come through
        import queue as _q
        from borg.audio.reconnect import Reconnecting
        from borg.node import link as NL

        class FakeLink:
            def __init__(self):
                self.audio, self.audio_drops, self.closed = _q.Queue(), 0, False
                self.finder = type("F", (), {"node": "borg-000000"})()

            def close(self):
                self.closed = True

        fl = FakeLink()
        src = Reconnecting(lambda: NL.NodeAudioSource(fl, timeout=0.05, owns_link=False), min_delay_s=0.01,
                           max_delay_s=0.02, log=lambda m: None)
        threading.Timer(0.3, lambda: fl.audio.put(((1, 2), 1, b"\x01\x00" * 480))).start()
        deadline = time.time() + 5
        got = None
        while time.time() < deadline:
            try:
                got = src.read()
                break
            except OSError:
                continue
        self.assertEqual(got, b"\x01\x00" * 480)
        self.assertFalse(fl.closed)
        self.assertTrue(NL.NodeAudioSource(fl).owns_link)            # default unchanged

    def test_monitor_unit_is_receive_only_and_hardened(self):
        unit = (ROOT / "deploy" / "systemd" / "borg-monitor.service").read_text()
        start = next(l for l in unit.splitlines() if l.startswith("ExecStart="))
        self.assertNotIn("--tx", start)                               # TX only through BORG_TX
        self.assertIn("Environment=BORG_TX=\n", unit)                # default: receive only
        for k in ("--tailnet ${BORG_TAILNET}", "--tailnet-login ${BORG_TAILNET_LOGIN}", "--reconnect"):
            self.assertIn(k, start)
        for k in ("NoNewPrivileges=yes", "PrivateDevices=yes", "DevicePolicy=closed", "ProtectSystem=strict",
                  "ProtectHome=read-only", "CapabilityBoundingSet=\n"):
            self.assertIn(k, unit + "\n")
        self.assertNotRegex(unit.replace("127.0.0.1", ""), r"@[a-z0-9.-]+\.[a-z]{2,}|ts\.net|\d+\.\d+\.\d+\.\d+")   # no login, name, IP

    def test_tailnet_tx_only_with_flag_login_and_origin(self):
        # operator decision 2026-12-29 (#23): keying from the page on the tailnet
        class Tx:
            status = {"state": "idle"}

            def __init__(self):
                self.calls = []

            def stop(self, press):
                self.calls.append(("stop", press))

        tx = Tx()
        name, login = "station.tail0.ts.net", "op@example.org"
        srv = M.ThreadingHTTPServer(("127.0.0.1", 0), M.handler(M.Hub(M.TestTone()), tx, (name, login), True))
        srv.daemon_threads = True
        threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        port = srv.server_address[1]
        good = {"Host": name, "Tailscale-User-Login": login, "X-BORG-TX": "1", "Origin": f"https://{name}"}
        for h, code in ((good, 200),
                        ({**good, "Tailscale-User-Login": "other@example.org"}, 403),
                        ({k: v for k, v in good.items() if k != "Tailscale-User-Login"}, 403),
                        ({**good, "Origin": "https://evil.example"}, 403),
                        ({k: v for k, v in good.items() if k != "Origin"}, 403),
                        ({**good, "X-BORG-TX": "0"}, 403)):
            with self.subTest(h=h):
                c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                c.request("POST", "/tx/stop?press=1", body=b"", headers=h)
                self.assertEqual(c.getresponse().status, code)
                c.close()
        self.assertEqual(tx.calls, [("stop", 1)])
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            M.main(["--test-tone", "--tailnet", name, "--tailnet-login", login, "--tailnet-tx"])   # no TX option

    def test_unit_command_line_with_borg_tx_parses(self):
        # review of #205: the unit's ExecStart with BORG_TX set must get past every argument check
        unit = (ROOT / "deploy" / "systemd" / "borg-monitor.service").read_text()
        start = next(l for l in unit.splitlines() if l.startswith("ExecStart="))
        argv = start.split("rx_monitor.py", 1)[1].split()
        env = {"${BORG_NODE}": "borg-000000", "${BORG_TAILNET}": "station.tail0.ts.net",
               "${BORG_TAILNET_LOGIN}": "op@example.org"}
        for tx in ([], ["--tx-node", "--tailnet-tx"]):
            args = [env.get(x, x) for x in argv if x != "$BORG_TX"] + tx + ["--key-file", "/nonexistent/key"]
            err = io.StringIO()
            with self.subTest(tx=tx), contextlib.redirect_stderr(err), self.assertRaises(SystemExit):
                M.main(args)
            self.assertIn("--node:", err.getvalue())          # stopped only at the missing key file

    def test_tailnet_tx_enforces_the_release_gate(self):
        # review of #205: a closed, missing or broken register stops keying at once, stop stays possible
        from unittest import mock
        from borg import release_gates as rg

        class Tx:
            status = {"state": "idle"}

            def __init__(self):
                self.calls = []

            def stop(self, press):
                self.calls.append(("stop", press))

            def start_tone(self, level):
                self.calls.append(("tone", level))
                return True

        tx = Tx()
        name, login = "station.tail0.ts.net", "op@example.org"
        srv = M.ThreadingHTTPServer(("127.0.0.1", 0), M.handler(M.Hub(M.TestTone()), tx, (name, login), True))
        srv.daemon_threads = True
        threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        port = srv.server_address[1]
        good = {"Host": name, "Tailscale-User-Login": login, "X-BORG-TX": "1", "Origin": f"https://{name}"}

        def post(path, h=good):
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            c.request("POST", path, body=b"", headers=h)
            code = c.getresponse().status
            c.close()
            return code

        self.assertEqual(post("/tx/tone?level=-20"), 200)                       # shipped register: open
        self.assertEqual(post("/tx/tone?level=-20", {**good, "Host": f"127.0.0.1:{port}"}), 403)  # TX: name only
        closed = rg.check("remote", "hf-tx", {})                                  # broken register: closed
        self.assertFalse(closed.open)
        with mock.patch.object(M.release_gates, "check", return_value=closed):
            self.assertEqual(post("/tx/tone?level=-20"), 403)
            self.assertEqual(post("/tx/stop?press=2"), 200)                       # releasing always works
            with contextlib.redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit):
                M.main(["--node", "borg-000000", "--tx-node", "--tailnet", name, "--tailnet-login", login,
                        "--tailnet-tx", "--key-file", "/nonexistent/key"])
            self.assertIn("release gate remote/hf-tx", err.getvalue())
        self.assertEqual(tx.calls, [("tone", -20.0), ("stop", 2)])

    def test_tailnet_is_receive_only(self):
        with self.assertRaises(ValueError):
            M.handler(M.Hub(M.TestTone()), object(), ("n", "l"))
        for argv in (["--test-tone", "--tailnet", "n"], ["--test-tone", "--tailnet-login", "l"],
                     ["--node", "borg-000000", "--tx-node", "--tailnet", "n", "--tailnet-login", "l"]):
            with self.subTest(argv=argv), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                M.main(argv)

    def test_page_has_switchable_notch_filter(self):
        page = M.PAGE
        self.assertIn("NOTCH=1000", page)
        self.assertIn("n.type='notch'", page)
        self.assertIn('id="flt" type="checkbox" checked', page)
        # The error text is set after the level fields, so it stays visible.
        self.assertLess(page.index("p.textContent=f(s.peak_dbfs)"), page.index("'Aufnahme gestoppt: '"))

    def test_log_failure_still_ends_streams(self):
        class Broken:
            overruns = 0

            def read(self):
                raise OSError(19, "No such device")
        hub = M.Hub(Broken(), "/nonexistent-dir/levels.jsonl")
        q = hub.subscribe()
        with self.assertRaises(OSError):
            hub.run()
        self.assertIsNone(q.get(timeout=1))

    def test_binds_loopback_only(self):
        src = (ROOT / "tools/rx_monitor.py").read_text()
        self.assertIn('ThreadingHTTPServer(("127.0.0.1", a.port)', src)
        self.assertNotIn("0.0.0.0", src)

    def test_capture_failure_is_reported(self):
        class Broken:
            overruns = 0

            def __init__(self):
                self.n = 0

            def read(self):
                self.n += 1
                if self.n > 3:
                    raise OSError(19, "No such device")
                return bytes(2048)
        hub = M.Hub(Broken())
        srv = self._serve(hub)
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        hub.run()                                   # returns after the failure
        s = json.loads(urllib.request.urlopen(base + "/status", timeout=5).read())
        self.assertIn("No such device", s["error"])
        self.assertIsNone(s["peak_dbfs"])
        with urllib.request.urlopen(base + "/pcm", timeout=5) as r:
            self.assertEqual(r.read(), b"")           # the stream ends instead of hanging


if __name__ == "__main__":
    unittest.main()
