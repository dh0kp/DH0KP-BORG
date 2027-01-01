# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Operator-keyed TX of the monitor (#30): every way a transmission ends sends PTT U. No hardware."""
import http.client
import importlib.util
import pathlib
import array
import re
import sys
import threading
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg import radio_tx as T  # noqa: E402
from borg.audio import alsa_capture as A  # noqa: E402
from borg.audio import alsa_playback as P  # noqa: E402

spec = importlib.util.spec_from_file_location("rx_monitor_tx", ROOT / "tools" / "rx_monitor.py")
M = importlib.util.module_from_spec(spec)
spec.loader.exec_module(M)


class Link:
    def __init__(self):
        self.sent = []

    def send(self, line):
        self.sent.append((time.monotonic(), line))

    def lines(self):
        return [x for _, x in self.sent]


class Sink:
    """Paces like a sound card: 20 ms per chunk."""
    def __init__(self, fail_after=None):
        self.n, self.fail_after, self.closed = 0, fail_after, False

    def write(self, pcm):
        self.n += 1
        if self.fail_after is not None and self.n > self.fail_after:
            raise OSError(5, "Input/output error")
        time.sleep(len(pcm) / 4 / T.RATE)

    def close(self):
        self.closed = True


def wait_idle(tx, limit=5.0):
    end = time.monotonic() + limit
    while tx.mode is not None and time.monotonic() < end:
        time.sleep(0.02)
    return tx.mode is None


class TxTests(unittest.TestCase):
    def setUp(self):
        self.saved = (T.TONE_S, T.VOICE_MAX_S, T.KEYUP_S)
        T.TONE_S, T.VOICE_MAX_S, T.KEYUP_S = 0.4, 0.8, 0.04
        self.link, self.sink = Link(), Sink()
        self.tx = T.Transmitter(self.link, lambda: self.sink)

    def tearDown(self):
        self.tx.abort("test end")
        wait_idle(self.tx)
        T.TONE_S, T.VOICE_MAX_S, T.KEYUP_S = self.saved

    def test_starts_released(self):
        self.assertEqual(self.link.lines(), ["PTT U"])

    def test_tone_is_bounded_and_unkeys(self):
        self.assertTrue(self.tx.start_tone(-20))
        self.assertFalse(self.tx.start_tone(-20))            # one at a time
        self.assertTrue(wait_idle(self.tx))
        self.assertEqual(self.link.lines()[-1], "PTT U")
        self.assertIn("PTT K", self.link.lines())
        self.assertEqual(self.tx.last_reason, "tone done")
        self.assertTrue(self.sink.closed)

    def test_keepalive_often_enough_for_the_firmware_watchdog(self):
        T.TONE_S = 1.0
        self.tx.start_tone(-20)
        wait_idle(self.tx)
        ks = [t for t, x in self.link.sent if x == "PTT K"]
        self.assertGreaterEqual(len(ks), 4)
        self.assertLess(max(b - a for a, b in zip(ks, ks[1:])), 0.5)   # firmware releases after 1 s

    def test_a_stalled_host_loop_is_counted_and_logged(self):
        # #23: the node's watchdog released during 1750 Hz; a stall on the host must show up as such
        class SlowSink(Sink):
            def write(self, pcm):
                if self.n == 3:
                    time.sleep(0.7)              # one stall longer than KEEPALIVE_GAP_S
                super().write(pcm)
        logs = []
        T.TONE_S = 0.6
        tx = T.Transmitter(self.link, SlowSink, log=logs.append)
        tx.start_tone(-20)
        self.assertTrue(wait_idle(tx))
        self.assertEqual(tx.status["k_gaps"], 1)
        self.assertGreater(tx.status["max_k_gap_s"], 0.5)
        self.assertEqual(len(logs), 1)
        self.assertIn("host stalled", logs[0])
        self.tx.start_tone(-20)                              # a normal run counts none
        self.assertTrue(wait_idle(self.tx))
        self.assertIn("PTT K", self.link.lines())
        self.assertEqual(self.tx.status["k_gaps"], 0)
        tx.start_tone(-20)                                   # and the count is per transmission
        self.assertTrue(wait_idle(tx))
        self.assertEqual(tx.status["k_gaps"], 1)

    def test_node_watchdog_release_is_latched(self):
        # #23: after a network gap the node released; a late K must not key it again (only U unlocks)
        src = (ROOT / "firmware/borg-node/main/main.c").read_text()
        i = src.index('ptt_release("watchdog", &st.keyed);')
        self.assertIn("locked = true;", src[i:i + 80])
        self.assertIn('if (!*keyed && !locked && !s_clone)', src)

    def test_voice_chunks_are_played_in_number_order(self):
        # #23: POSTs overtake each other; the host must play them by number, not by arrival
        def chunk(v):
            return array.array("h", [v] * 480).tobytes()
        order = [0, 2, 1, 3, 5, 4]
        for s in order:
            self.assertTrue(self.tx.voice(chunk(100 + s), press=7, seq=s))
        with self.tx._lock:
            got = [array.array("h", c)[0] for c in self.tx._audio]
        self.assertEqual(got, [100, 101, 102, 103, 104, 105])
        self.assertEqual(self.tx.reordered, 2)
        self.assertTrue(self.tx.voice(chunk(1), press=7, seq=1))          # played already: dropped
        self.assertEqual((self.tx.duplicates, self.tx.late), (1, 0))      # a copy, not late

    def test_only_a_block_given_up_as_lost_counts_as_late(self):
        # review hint #218: late means "skipped as lost, then arrived", a played block again is a duplicate
        def chunk(v):
            return array.array("h", [v] * 480).tobytes()
        self.tx.voice(chunk(0), press=8, seq=0)
        for s in range(2, 2 + T.REORDER_MAX + 1):                        # 1 is missing past REORDER_MAX
            self.tx.voice(chunk(s), press=8, seq=s)
        self.assertEqual(self.tx.lost, 1)
        self.tx.voice(chunk(1), press=8, seq=1)                           # the lost one arrives
        self.tx.voice(chunk(1), press=8, seq=1)                           # and once more
        self.tx.voice(chunk(3), press=8, seq=3)                           # a copy of a played block
        self.assertEqual((self.tx.late, self.tx.duplicates), (1, 2))

    def test_a_huge_sequence_jump_returns_at_once_and_stays_bounded(self):
        # review #220: one bogus seq must not build a giant set while the lock is held
        self.tx.voice(bytes(960), press=9, seq=0)
        t0 = time.monotonic()
        self.tx.voice(bytes(960), press=9, seq=10 ** 10)
        self.assertLess(time.monotonic() - t0, 0.5)              # the old code ran for minutes
        with self.tx._lock:
            self.assertLessEqual(len(self.tx._skipped), T.SKIP_MEMO)
        for s in range(10 ** 10 + 2, 10 ** 10 + 400, 2):                  # every other block lost
            self.tx.voice(bytes(960), press=9, seq=s)
        with self.tx._lock:
            self.assertLessEqual(len(self.tx._skipped), T.SKIP_MEMO + 1)
        self.tx.abort("test")
        self.assertTrue(wait_idle(self.tx))

    def test_first_block_overtaken_is_not_lost(self):
        # review #218: the numbering starts at 0 even when block 1 arrives first
        def chunk(v):
            return array.array("h", [v] * 480).tobytes()
        for s in (1, 0, 2):
            self.tx.voice(chunk(10 + s), press=11, seq=s)
        with self.tx._lock:
            got = [array.array("h", c)[0] for c in self.tx._audio]
        self.assertEqual(got, [10, 11, 12])
        self.assertEqual((self.tx.late, self.tx.lost), (0, 0))
        self.tx.voice(chunk(5), press=11, seq=5)
        self.tx.voice(chunk(5), press=11, seq=5)                           # a duplicate
        self.assertEqual(self.tx.duplicates, 1)
        self.assertIn('&seq=', M.PAGE)

    def test_release_plays_out_the_buffer_for_at_most_tail_s(self):
        # operator 2026-12-30 (#23): the last syllable is not cut, but at most TAIL_S after release
        def chunk(s):
            return array.array("h", [300] * 480).tobytes()
        n = int(0.6 * T.RATE / 480)                     # 0.6 s queued, more than TAIL_S
        for s in range(n):
            self.tx.voice(chunk(s), press=12, seq=s)
        time.sleep(T.KEYUP_S + 0.05)
        t0 = time.monotonic()
        self.tx.stop(press=12)
        self.assertTrue(wait_idle(self.tx))
        took = time.monotonic() - t0
        self.assertGreater(took, 0.1)                    # it played on after release
        self.assertLess(took, T.TAIL_S + 0.15)           # but not past TAIL_S
        self.assertEqual(self.link.lines()[-1], "PTT U")
        self.assertFalse(self.tx.voice(chunk(0), press=12, seq=n))   # nothing new for that press

    def test_abort_still_releases_at_once(self):
        for s in range(30):
            self.tx.voice(array.array("h", [300] * 480).tobytes(), press=13, seq=s)
        time.sleep(T.KEYUP_S + 0.05)
        t0 = time.monotonic()
        self.tx.abort("test")
        self.assertTrue(wait_idle(self.tx))
        self.assertLess(time.monotonic() - t0, 0.1)

    def test_a_lost_chunk_does_not_stall_the_voice(self):
        def chunk(v):
            return array.array("h", [v] * 480).tobytes()
        self.tx.voice(chunk(0), press=8, seq=0)
        for s in range(2, 2 + T.REORDER_MAX + 1):          # 1 never comes
            self.tx.voice(chunk(s), press=8, seq=s)
        with self.tx._lock:
            got = [array.array("h", c)[0] for c in self.tx._audio]
        self.assertEqual(got, [0] + list(range(2, 2 + T.REORDER_MAX + 1)))
        self.assertEqual(self.tx.lost, 1)                   # one block given up
        self.tx.voice(chunk(99), press=8, seq=2 + T.REORDER_MAX + 3)       # behind a new gap
        self.tx.abort("test")
        self.assertTrue(wait_idle(self.tx))
        self.assertEqual(self.tx.unplayed, 1)

    def test_playing_waits_for_the_jitter_buffer(self):
        # one short chunk alone must not play; it waits until PRIME_S is queued
        self.tx.voice(array.array("h", [500] * 480).tobytes(), press=9, seq=0)
        time.sleep(T.KEYUP_S + 0.15)
        with self.tx._lock:
            self.assertEqual(len(self.tx._audio), 1)
        n = int(T.PRIME_S * T.RATE / 480) + 1
        for s in range(1, n + 1):
            self.tx.voice(array.array("h", [500] * 480).tobytes(), press=9, seq=s)
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline:
            with self.tx._lock:
                if not self.tx._audio:
                    break
            time.sleep(0.01)
        with self.tx._lock:
            self.assertEqual(len(self.tx._audio), 0)         # the full buffer played
        time.sleep(0.05)
        self.assertEqual(self.tx.underruns, 1)               # then it ran dry once

    def test_voice_ends_when_the_browser_goes_silent(self):
        self.assertTrue(self.tx.voice(bytes(1920), press=1))
        self.assertEqual(self.tx.mode, "voice")
        self.assertTrue(wait_idle(self.tx, 2.0))
        self.assertEqual(self.tx.last_reason, "browser silent")
        self.assertEqual(self.link.lines()[-1], "PTT U")
        # Audio of the same press after a network gap does not key again; a new press does.
        self.assertFalse(self.tx.voice(bytes(1920), press=1))
        self.assertIsNone(self.tx.mode)
        self.assertTrue(self.tx.voice(bytes(1920), press=2))

    def test_dead_serial_link_starts_nothing(self):
        self.link.alive = False
        self.assertFalse(self.tx.voice(bytes(1920), press=1))
        self.assertFalse(self.tx.start_tone(-20))
        self.assertNotIn("PTT K", self.link.lines())

    def test_queue_is_capped_in_seconds(self):
        self.tx.voice(bytes(4096), press=1)
        with self.tx._lock:
            for _ in range(200):
                self.tx._audio.append(bytes(8192))
        self.tx.voice(bytes(4096), press=1)
        self.assertLessEqual(sum(map(len, self.tx._audio)), T.MAX_QUEUE_S * T.RATE * 4)

    def test_voice_max_locks_until_release(self):
        end = time.monotonic() + 1.5
        while time.monotonic() < end and self.tx.last_reason != "max":
            self.tx.voice(bytes(1920), press=1)
            time.sleep(0.05)
        self.assertTrue(wait_idle(self.tx))
        self.assertEqual(self.tx.last_reason, "max")
        self.assertTrue(self.tx.locked)
        self.assertFalse(self.tx.voice(bytes(1920), press=1))  # held on: stays off
        self.tx.stop(press=1)
        self.assertFalse(self.tx.locked)
        self.assertTrue(self.tx.voice(bytes(1920), press=2))

    def test_no_signal_ends_and_locks_but_signal_keeps_on(self):
        # operator 2026-12-29 (#23): no signal for NO_SIGNAL_S ends the transmission
        saved = (T.NO_SIGNAL_S, T.VOICE_MAX_S)
        T.NO_SIGNAL_S, T.VOICE_MAX_S = 0.5, 30.0
        try:
            loud = array.array("h", [0, 200, 0, -200] * 240).tobytes()
            end = time.monotonic() + 1.0
            while time.monotonic() < end:                       # 1 s of signal: still on
                self.assertTrue(self.tx.voice(loud, press=1))
                time.sleep(0.02)
            self.assertEqual(self.tx.mode, "voice")
            quiet = array.array("h", [0, 5, -5, 15] * 240).tobytes()   # below SIGNAL_MIN
            end = time.monotonic() + 2.0
            while time.monotonic() < end and self.tx.mode is not None:
                self.tx.voice(quiet, press=1)
                time.sleep(0.02)
            self.assertTrue(wait_idle(self.tx))
            self.assertEqual(self.tx.last_reason, "no signal")
            self.assertTrue(self.tx.locked)
            self.assertFalse(self.tx.voice(loud, press=1))      # needs a new press
            self.assertEqual(self.link.lines()[-1], "PTT U")
        finally:
            T.NO_SIGNAL_S, T.VOICE_MAX_S = saved

    def test_release_stops_and_late_audio_does_not_rekey(self):
        self.tx.voice(bytes(1920), press=5)
        time.sleep(0.1)
        self.tx.stop(press=5)
        self.assertTrue(wait_idle(self.tx))
        self.assertEqual(self.tx.last_reason, "operator")
        self.assertFalse(self.tx.voice(bytes(1920), press=5))   # in-flight chunk of the released press
        self.assertIsNone(self.tx.mode)
        self.assertEqual(self.link.lines()[-1], "PTT U")

    def test_audio_counters_are_per_transmission(self):
        def chunk(v):
            return array.array("h", [v] * 480).tobytes()
        for s in (0, 2, 1):
            self.tx.voice(chunk(300), press=20, seq=s)
        self.tx.voice(chunk(300), press=20, seq=1)                        # a copy
        self.assertEqual((self.tx.reordered, self.tx.duplicates), (1, 1))
        self.tx.stop(press=20)
        self.assertTrue(wait_idle(self.tx))
        self.assertEqual(self.tx.status["audio"]["reordered"], 1)      # the last one stays readable
        self.tx.voice(chunk(300), press=21, seq=0)
        a = self.tx.status["audio"]
        self.assertEqual((a["reordered"], a["duplicates"], a["late"], a["lost"]), (0, 0, 0, 0))
        self.tx.abort("test")
        self.assertTrue(wait_idle(self.tx))

    def test_a_late_release_of_an_earlier_press_does_not_end_the_current_one(self):
        # review hint #218: stop(press) of an old press must not cut a newer transmission short
        self.tx.voice(bytes(1920), press=7)
        time.sleep(0.1)
        self.tx.stop(press=6)                                    # stale, arrives late
        time.sleep(0.1)
        self.assertEqual(self.tx.mode, "voice")
        with self.tx._lock:
            self.assertIsNone(self.tx._drain_until)
        self.assertFalse(self.tx.voice(bytes(1920), press=6))    # press 6 stays ended
        self.tx.stop(press=7)
        self.assertTrue(wait_idle(self.tx))
        self.assertEqual(self.link.lines()[-1], "PTT U")

    def test_release_does_not_cut_a_tone_burst_but_abort_does(self):
        self.tx.start_tone(-20)
        self.tx.stop(press=1)
        self.assertEqual(self.tx.mode, "tone")
        self.tx.abort("stop")
        self.assertTrue(wait_idle(self.tx))
        self.assertEqual(self.tx.last_reason, "stop")

    def test_sound_card_error_unkeys(self):
        self.sink.fail_after = 3
        self.tx.start_tone(-20)
        self.assertTrue(wait_idle(self.tx))
        self.assertTrue(self.tx.last_reason.startswith("error: OSError"))
        self.assertEqual(self.link.lines()[-1], "PTT U")

    def test_sink_open_error_unkeys_and_never_keys(self):
        def bad():
            raise OSError(13, "Permission denied")
        tx = T.Transmitter(self.link, bad)
        tx.start_tone(-20)
        self.assertTrue(wait_idle(tx))
        self.assertNotIn("PTT K", self.link.lines())
        self.assertEqual(self.link.lines()[-1], "PTT U")

    def test_release_before_the_worker_keys_never_keys(self):
        """#129 review: a stop that arrives before the first PTT K means no keying at all."""
        gate = threading.Event()

        def slow():
            gate.wait(2)
            return Sink()
        tx = T.Transmitter(self.link, slow)
        self.assertTrue(tx.voice(b"\0" * 640, press=1))
        tx.stop(press=1)
        gate.set()
        self.assertTrue(wait_idle(tx))
        self.assertNotIn("PTT K", self.link.lines())
        self.assertEqual(self.link.lines()[-1], "PTT U")

    def test_serial_eof_after_hangup_marks_link_dead(self):
        src = (ROOT / "src/borg/radio_tx.py").read_text()
        self.assertIn("if not os.path.exists(self.path):", src)

    def test_level_is_clamped(self):
        self.assertAlmostEqual(T.db_to_amp(0), 10 ** (-6 / 20))
        self.assertAlmostEqual(T.db_to_amp(-99), 10 ** (-60 / 20))

    def test_mono_to_stereo(self):
        self.assertEqual(T.mono_to_stereo(b"\x01\x00\x02\x00"), b"\x01\x00\x01\x00\x02\x00\x02\x00")


class PlaybackTests(unittest.TestCase):
    def test_only_playback_devices(self):
        for dev in ("/dev/snd/pcmC1D0c", "/dev/snd/pcmC1D0p\n", "/dev/snd/controlC1", "pcmC1D0p",
                    "/dev/snd/pcmC1D0p/../pcmC1D0c"):
            with self.subTest(dev=dev), self.assertRaises(A.CaptureError):
                P.Playback(dev)

    def test_ioctl_numbers(self):
        # <sound/asound.h> on LP64: _IOW('A', 0x50, 24), _IO('A', 0x43)
        self.assertEqual((P.IOCTL_WRITEI_FRAMES, P.IOCTL_DROP), (0x40184150, 0x4143))


class HttpTests(unittest.TestCase):
    def serve(self, tx):
        srv = M.ThreadingHTTPServer(("127.0.0.1", 0), M.handler(M.Hub(M.TestTone()), tx))
        srv.daemon_threads = True
        threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return srv.server_address[1]

    def post(self, port, path, headers):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        c.request("POST", path, body=b"", headers=headers)
        r = c.getresponse()
        r.read()
        c.close()
        return r.status

    def test_tx_refused_without_header_foreign_origin_or_when_disabled(self):
        saved = T.TONE_S
        T.TONE_S = 0.2
        self.addCleanup(setattr, T, "TONE_S", saved)
        link = Link()
        tx = T.Transmitter(link, Sink)
        port = self.serve(tx)
        own = f"http://127.0.0.1:{port}"
        self.assertEqual(self.post(port, "/tx/tone", {}), 403)
        self.assertEqual(self.post(port, "/tx/tone", {"X-BORG-TX": "1", "Origin": "http://evil.example"}), 403)
        self.assertEqual(self.post(port, "/tx/tone", {"X-BORG-TX": "1", "Host": "evil.example"}), 421)
        self.assertEqual(link.lines(), ["PTT U"])           # none of these keyed
        self.assertEqual(self.post(port, "/tx/tone?level=-30", {"X-BORG-TX": "1", "Origin": own}), 200)
        self.assertTrue(wait_idle(tx))
        self.assertEqual(link.lines()[-1], "PTT U")
        off = self.serve(None)
        self.assertEqual(self.post(off, "/tx/tone", {"X-BORG-TX": "1"}), 403)

    def test_page_script_has_no_string_broken_over_a_line(self):
        # a "\n" in the Python page text became a real newline inside a JS string (#208): the whole
        # script failed to parse, so the page showed neither TX nor K1. Every script line must close
        # its single-quoted strings and template literals.
        js = re.search(r"<script>(.*)</script>", M.PAGE, re.S).group(1)
        for n, line in enumerate(js.splitlines(), 1):
            for q in ("'", "`"):
                self.assertEqual(len(re.findall(r"(?<!\\)" + q, line)) % 2, 0, f"script line {n}: {line[:80]}")

    def test_page_has_hold_to_talk_that_stops_on_every_release(self):
        page = M.PAGE
        for ev in ("'pointerup'", "'pointercancel'", "'pointerleave'", "'blur'", "visibilitychange"):
            self.assertIn(ev, page)
        self.assertIn("'X-BORG-TX':'1'", page)
        self.assertIn("1750 Hz (halten)", page)
        for ev in ("t1750.addEventListener('pointerdown',tdown)", "'pointerleave'].forEach(t=>t1750.addEventListener(t,tup))",
                   "if(document.hidden)tup();", "post('/tx/stop?press='+press);};\nt1750"):
            self.assertIn(ev, page)                                  # the tone stops on every release
        self.assertNotIn("t1750.onclick", page)
        self.assertIn('id="txf" type="checkbox" checked', page)   # TX filter on by default
        self.assertIn('id="txk" type="checkbox" checked', page)   # TX comb on by default, own switch
        self.assertIn("txf.onchange=txroute;txk.onchange=txroute;", page)
        for f in ("if(txf.checked){o.connect(hp);o=lp2;}", "if(txk.checked){o.connect(k0);o=k1;}", "o.connect(g);"):
            self.assertIn(f, page)                                   # either filter alone, both or none
        self.assertIn("if(!mute.checked)", page)

    def test_sigterm_releases(self):
        src = (ROOT / "tools/rx_monitor.py").read_text()
        self.assertIn('signal.signal(signal.SIGTERM, _term)', src)
        self.assertIn('signal.signal(signal.SIGINT, _term)', src)
        self.assertIn('tx.link.send("PTT U")', src)


class FirmwareTests(unittest.TestCase):
    def test_ptt_pin_is_open_drain_with_watchdog(self):
        src = (ROOT / "firmware/borg-node/main/main.c").read_text()
        self.assertIn("GPIO_MODE_OUTPUT_OD", src)
        # push-pull exists only in clone mode (#6, 0.7.5, operator GO 2026-12-30), never for PTT
        a = src.index("static void clone_attach")
        b = src.index("}", src.index("s_clone = true;", a))
        outside = src[:a] + src[b:]
        self.assertNotRegex(outside, r"GPIO_MODE_OUTPUT[^_]|GPIO_MODE_INPUT_OUTPUT[^_]")
        self.assertEqual(len(re.findall(r"GPIO_MODE_OUTPUT[^_]", src[a:b])), 1)
        self.assertEqual(int(re.search(r"#define PTT_WATCHDOG_MS (\d+)", src).group(1)), 1000)
        self.assertLessEqual(int(re.search(r"#define PTT_MAX_MS (\d+)", src).group(1)), 185000)   # #23, 29.12.
        start = src[src.index("static bool ptt_start(void)"):]
        self.assertLess(start.index("gpio_set_level(PTT_GPIO, 1);"), start.index("gpio_config(&s_ptt_io)"))
        self.assertNotIn("esp_wifi", src)

    def test_host_ends_before_node(self):
        # ADR-0014 amendment 3 (#23): the host's maximum comes first, so the node's PTT_MAX_MS is only
        # the fallback; the node lock after the maximum must never be what ends a normal transmission.
        src = (ROOT / "firmware/borg-node/main/main.c").read_text()
        ptt_max_ms = int(re.search(r"#define PTT_MAX_MS (\d+)", src).group(1))
        self.assertLess(T.VOICE_MAX_S * 1000, ptt_max_ms)
        self.assertLess(T.TONE_S * 1000, ptt_max_ms)
        # The radio TOT: at most 180 s since the operator's decision (ADR-0013 amendment, #23); the
        # K1 guard profile keeps tx_timeout_s + tick_s below it (docs/GUARD.md).
        import json
        prof = json.loads((ROOT / "contracts/station/guard-profile.k1-adapter.example.json").read_text())
        self.assertLessEqual(prof["radio_tot_s"], 180)
        self.assertLessEqual(T.VOICE_MAX_S, prof["radio_tot_s"])
        # no-signal stage: host before node (ADR-0014 amendment 4)
        nosig = int(re.search(r"#define PTT_NOSIGNAL_MS (\d+)", src).group(1))
        self.assertLess(T.NO_SIGNAL_S * 1000, nosig)
        self.assertLess(nosig, ptt_max_ms)
        self.assertLess(prof["tx"]["tx_timeout_s"] + prof["tick_s"], prof["radio_tot_s"])


if __name__ == "__main__":
    unittest.main()
