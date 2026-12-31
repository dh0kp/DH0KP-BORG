# SPDX-License-Identifier: GPL-3.0-or-later
import collections
import json
import pathlib
import queue
import re
import sys
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from borg import radio_clone  # noqa: E402
from borg.node import link as nodelink  # noqa: E402
from borg.node import telemetry  # noqa: E402

KEY = bytes(range(32))


class FakeRadio:
    """Answers like a UV-5R in clone mode (as CHIRP's uv5r.py expects it); records every write."""

    def __init__(self, answer_magic=b"\x50\xbb\xff\x20\x12\x07\x25", ident12=False):
        self.magic, self.rx, self.writes, self.state = answer_magic, queue.Queue(), [], []
        self.ident12, self.stage, self.blocks = ident12, "idle", 0
        self.mem = bytearray(i & 0xFF for i in range(0x2000))     # a recognisable pattern
        self.mem[0x1EC0:0x2000] = b"\xff" * 0x140
        self.mem[0x1EC0 + 48:0x1EC0 + 62] = b"BFB297" + b"\x00" * 8

    def clone_on(self):
        self.state.append("on")

    def clone_off(self):
        self.state.append("off")

    def clone_write(self, data, gap_ms=0):
        self.writes.append((data, gap_ms))
        out = b""
        if data == self.magic and self.stage == "idle":
            out, self.stage = b"\x06", "magic"
        elif data == b"\x02" and self.stage == "magic":
            out = (bytes.fromhex("aa01010401300176000dd0dd") if self.ident12
                   else bytes.fromhex("aa30760400000ddd")[:-1] + b"\xdd")
            self.stage = "ident"
        elif data == b"\x06" and self.stage == "ident":
            out, self.stage = b"\x06", "clone"
        elif data == b"\x06" and self.stage == "clone":
            out = b""                                  # a block ack: answered before the next block
        elif data[:1] == b"S" and self.stage == "clone":
            addr, size = int.from_bytes(data[1:3], "big"), data[3]
            blk = bytes(self.mem[addr:addr + size])
            out = (b"\x06" if self.blocks else b"") + b"X" + data[1:4] + blk
            self.blocks += 1
        for b in out:
            self.rx.put(b)

    def clone_read(self, n, timeout):
        out = bytearray()
        while len(out) < n:
            try:
                out.append(self.rx.get_nowait())
            except queue.Empty:
                break
        return bytes(out)


class Ident(unittest.TestCase):
    def test_handshake_reads_ident_and_version_never_writes_memory(self):
        r = FakeRadio()
        res = radio_clone.ident(r, settle=0, retry_s=0)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["model"], "uv5r-291")
        self.assertEqual(res["version"], "BFB297")
        self.assertEqual(r.state, ["on", "off"])
        self.assertEqual(r.writes[0], (bytes.fromhex("50bbff20120725"), 10))   # magic byte by byte
        # read only: no 'W' (write) frame ever
        self.assertFalse(any(d[:1] == b"W" for d, _ in r.writes))

    def test_the_node_counts_are_compared_with_what_was_sent(self):
        # #6, bench 2026-12-30: two magics sent (14 bytes), the S3 reported tx_bytes=7
        class Link(FakeRadio):
            clone_sent = 0

            def clone_on(self):
                super().clone_on()
                self.clone_sent = 0
                return False                                     # no "state=on" seen

            def clone_write(self, data, gap_ms=0):
                self.clone_sent += len(data)
                return super().clone_write(data, gap_ms)

            def clone_off(self):
                super().clone_off()
                return (7, 0)
        r = Link(answer_magic=b"none")
        res = radio_clone.ident(r, settle=0, retry_s=0)
        self.assertFalse(res["ok"])
        self.assertTrue(res["steps"][0].startswith("S3: Klonmodus nicht bestätigt"))
        sent = 7 * len(radio_clone.ATTEMPTS)                      # every magic tried, 7 bytes each
        self.assertEqual(res["steps"][-1], f"S3: 7 von {sent} Bytes an den UART übergeben, 0 Bytes vom Funkgerät"
                         f" – {sent - 7} Bytes fehlen im S3 (Befehl verloren oder vor dem Klonmodus)")

    def test_a_missing_state_off_line_is_reported(self):
        class Link(FakeRadio):
            clone_sent = 0

            def clone_write(self, data, gap_ms=0):
                self.clone_sent += len(data)
                return super().clone_write(data, gap_ms)

            def clone_off(self):
                super().clone_off()
                return None                                      # the node's line never came
        res = radio_clone.ident(Link(answer_magic=b"none"), settle=0, retry_s=0)
        self.assertEqual(res["steps"][-1], f"S3: keine Zeile state=off gesehen, {7 * len(radio_clone.ATTEMPTS)} Bytes"
                         " gesendet, Zähler des S3 unbekannt")

    def test_older_magic_tried_and_clone_mode_always_ends(self):
        r = FakeRadio(answer_magic=bytes.fromhex("50bbff0125984d"))
        res = radio_clone.ident(r, settle=0, retry_s=0)
        self.assertTrue(res["ok"])
        self.assertEqual(res["model"], "uv5r-orig")
        silent = FakeRadio(answer_magic=b"never")
        res = radio_clone.ident(silent, settle=0, retry_s=0)
        self.assertFalse(res["ok"])
        self.assertEqual(silent.state, ["on", "off"])

    def test_magics_are_chirps(self):
        # chirp/drivers/uv5r.py at fcfe966d: UV5R_MODEL_291, UV5R_MODEL_ORIG (review #208);
        # the other classes at 6b872c14 (#6, bench 2026-12-30). Order: BaofengUV5R first.
        self.assertEqual(list(radio_clone.MAGICS), [
            ("uv5r-291", b"\x50\xBB\xFF\x20\x12\x07\x25"), ("uv5r-orig", b"\x50\xBB\xFF\x01\x25\x98\x4D"),
            ("uv82", b"\x50\xBB\xFF\x20\x13\x01\x05"), ("uv6", b"\x50\xBB\xFF\x20\x12\x08\x23"),
            ("uv6-orig", b"\x50\xBB\xFF\x12\x03\x98\x4D"), ("f11", b"\x50\xBB\xFF\x13\xA1\x11\xDD"),
            ("a58", b"\x50\xBB\xFF\x20\x14\x04\x13"), ("uv5g", b"\x50\xBB\xFF\x20\x12\x06\x25")])
        for _, m in radio_clone.MAGICS:
            self.assertEqual(len(m), 7)

    def test_dummy_block_first_and_twelve_byte_ident(self):
        r = FakeRadio(ident12=True)
        res = radio_clone.ident(r, settle=0, retry_s=0)
        self.assertTrue(res["ok"], res)
        self.assertEqual(len(bytes.fromhex(res["ident"])), 8)
        self.assertEqual(res["version"], "BFB297")
        reads = [d[1:3] for d, _ in r.writes if d[:1] == b"S"]
        self.assertEqual(reads, [b"\x1e\x80", b"\x1e\xc0"])

    def test_module_has_no_write_frame(self):
        src = (ROOT / "src/borg/radio_clone.py").read_text()
        self.assertNotIn("0x57", src)
        self.assertNotRegex(src, r'b"W')


    def test_page_log_shows_umlauts_not_escapes(self):
        # bench 2026-12-30: "\u00fcbergeben" in the page log; the note keeps UTF-8
        src = (ROOT / "tools/rx_monitor.py").read_text()
        self.assertIn('"HOST CLONE Ergebnis " + json.dumps(res, ensure_ascii=False)', src)


class CloneLines(unittest.TestCase):
    def _line(self, key=KEY, seq=1, hexdata="06"):
        body = f"BORG/1X node=borg-8de8ac nboot=0071ad87 hboot=00000005 snonce=0000abcd seq={seq} hex={hexdata}"
        return telemetry.sign(key, body).encode()

    def test_parse_signed_only(self):
        m = nodelink.parse_clone(KEY, self._line())
        self.assertEqual(m["data"], b"\x06")
        self.assertIsNone(nodelink.parse_clone(bytes(32), self._line()))
        self.assertIsNone(nodelink.parse_clone(KEY, self._line()[:-2] + b"00"))


class Monitor(unittest.TestCase):
    def test_clone_only_with_flag(self):
        src = (ROOT / "tools/rx_monitor.py").read_text()
        self.assertIn('if not clone or link is None:', src)
        self.assertIn('"clone": bool(clone and link is not None)', src)
        self.assertIn('<button id="cid" hidden>', src)
        unit = (ROOT / "deploy/systemd/borg-monitor.service").read_text()
        self.assertNotIn("--k1-clone", unit)                          # not released by default (#6)


class Image(unittest.TestCase):
    """#207: the whole memory, read only, as CHIRP's raw image."""

    def setUp(self):
        self.saved, radio_clone.BLOCK_PAUSE_S = radio_clone.BLOCK_PAUSE_S, 0

    def tearDown(self):
        radio_clone.BLOCK_PAUSE_S = self.saved

    def test_download_is_chirps_layout_and_read_only(self):
        r = FakeRadio()
        r.mem[0x1FC0 + 15] = 0x42                           # no dropped byte: aux in 0x40 blocks
        res = radio_clone.download(r, settle=0, retry_s=0)
        img = res["image"]
        self.assertEqual(len(img), 0x1948)
        self.assertEqual(img[8:8 + 0x1800], bytes(r.mem[0:0x1800]))
        self.assertEqual(img[8 + 0x1800:], bytes(r.mem[0x1EC0:0x2000]))
        self.assertEqual(res["version"], "BFB297")
        self.assertFalse(res["dropped_byte"])
        self.assertEqual(r.state, ["on", "off"])
        frames = {d[:1] for d, _ in r.writes}
        self.assertNotIn(b"X", frames)                      # never a write frame to the radio
        self.assertNotIn(b"W", frames)
        sizes = {d[3] for d, _ in r.writes if d[:1] == b"S"}
        self.assertEqual(sizes, {0x40})

    def test_dropped_byte_radio_reads_tail_in_16_byte_blocks(self):
        r = FakeRadio()                                     # 0x1FCF is 0xff: dropped-byte radio
        res = radio_clone.download(r, settle=0, retry_s=0)
        self.assertTrue(res["dropped_byte"])
        self.assertEqual(len(res["image"]), 0x1948)
        tail = [int.from_bytes(d[1:3], "big") for d, _ in r.writes if d[:1] == b"S" and d[3] == 0x10]
        self.assertEqual(tail, [0x1FC0, 0x1FD0, 0x1FE0, 0x1FF0])

    def _broken(self, addr, cut, times=99):
        r = FakeRadio()
        orig = r.clone_write
        hits = []

        def write(data, gap_ms=0):
            if data[:1] == b"S" and int.from_bytes(data[1:3], "big") == addr and len(hits) < times:
                hits.append(1)
                orig(data, gap_ms)
                left = []
                while not r.rx.empty():
                    left.append(r.rx.get_nowait())
                for b in cut(bytes(left)):
                    r.rx.put(b)
                return
            orig(data, gap_ms)
        r.clone_write = write
        return r

    def test_short_block_says_how_many_bytes_arrived(self):
        # bench 30.12.2026 (#246): "Block 0200 nicht gelesen" with no detail; now the error says what came
        r = self._broken(0x0200, lambda b: b[:-5])           # ACK + head + 59 of 64 data bytes
        with self.assertRaises(radio_clone.CloneError) as e:
            radio_clone.download(r, settle=0, retry_s=0)
        msg = str(e.exception)
        self.assertIn("Block 0200 nicht gelesen", msg)
        self.assertIn("Daten 59 von 64 Bytes", msg)
        self.assertIn("11 Blöcke davor", msg)               # 3 version blocks + 0x0000..0x01C0
        self.assertEqual(r.state, ["on", "off"])

    def test_missing_ack_and_wrong_head_are_named(self):
        r = self._broken(0x0040, lambda b: b"")
        with self.assertRaises(radio_clone.CloneError) as e:
            radio_clone.download(r, settle=0, retry_s=0)
        self.assertIn("ACK vor dem Block: keins", str(e.exception))
        r = self._broken(0x0040, lambda b: b[:1] + b"X\x00\x41\x40" + b[5:])
        with self.assertRaises(radio_clone.CloneError) as e:
            radio_clone.download(r, settle=0, retry_s=0)
        self.assertIn("Kopf 58004140 statt 58004040", str(e.exception))

    def test_block_lost_once_is_asked_for_again(self):
        # bench 30.12.2026 22:24 (#246): block 0a00 reached the node in full but not the host (UDP)
        r = self._broken(0x0A00, lambda b: b"", times=1)
        res = radio_clone.download(r, settle=0, retry_s=0)
        self.assertEqual(res["image"][8:8 + 0x1800], bytes(r.mem[0:0x1800]))
        self.assertTrue(any("Block 0a00" in m and "erneut angefordert" in m for m in res["steps"]))
        self.assertTrue(any(m.endswith("1 erneut angefordert") for m in res["steps"]))
        reqs = [int.from_bytes(d[1:3], "big") for d, _ in r.writes if d[:1] == b"S"]
        self.assertEqual(reqs.count(0x0A00), 2)
        frames = {d[:1] for d, _ in r.writes}
        self.assertNotIn(b"W", frames)                       # still read only

    def test_retries_are_bounded(self):
        r = self._broken(0x0A00, lambda b: b[:-5])
        with self.assertRaises(radio_clone.CloneError):
            radio_clone.download(r, settle=0, retry_s=0)
        reqs = [int.from_bytes(d[1:3], "big") for d, _ in r.writes if d[:1] == b"S"]
        self.assertEqual(reqs.count(0x0A00), 1 + radio_clone.BLOCK_RETRIES)

    def test_download_reports_block_times(self):
        res = radio_clone.download(FakeRadio(), settle=0, retry_s=0)
        self.assertTrue(any(re.match(r"\d+ Blöcke in [0-9.]+ s, langsamster [0-9.]+ s", m) for m in res["steps"]))

    def test_silent_radio_raises_and_leaves_clone_mode(self):
        r = FakeRadio(answer_magic=b"never")
        with self.assertRaises(radio_clone.CloneError):
            radio_clone.download(r, settle=0, retry_s=0)
        self.assertEqual(r.state, ["on", "off"])

    def test_save_image_is_private(self):
        import os
        import tempfile
        res = radio_clone.download(FakeRadio(), settle=0, retry_s=0)
        with tempfile.TemporaryDirectory() as t:
            p = radio_clone.save_image(res, pathlib.Path(t) / "imgs")
            self.assertEqual(p.read_bytes(), res["image"])
            self.assertEqual(os.stat(p).st_mode & 0o777, 0o600)
            self.assertEqual(os.stat(p.parent).st_mode & 0o777, 0o700)
            self.assertIn(res["sha256"][:8], p.name)

    def test_monitor_handler_gates_and_stores(self):
        # a real handler (review #209): 403 without --k1-clone, 409 while transmitting, 200 and a file
        import http.client
        import importlib.util
        import tempfile
        import threading
        spec = importlib.util.spec_from_file_location("rx_monitor_clone", ROOT / "tools" / "rx_monitor.py")
        M = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(M)
        M.CLONE_SETTLE_S = M.CLONE_RETRY_S = 0            # this module object only (#302)
        from borg import radio_tx as T

        class Finder:
            def __init__(self):
                self.lines = []

            def note(self, t):
                self.lines.append(t)

            def log_lines(self):
                return list(self.lines)

        class PttLink:
            def __init__(self):
                self.sent = []

            def send(self, line):
                self.sent.append(line)

        radio = FakeRadio()
        radio.finder = Finder()
        tx = T.Transmitter(PttLink(), lambda: None)

        def serve(clone):
            srv = M.ThreadingHTTPServer(("127.0.0.1", 0), M.handler(M.Hub(M.TestTone()), tx, link=radio,
                                                                      clone=clone))
            srv.daemon_threads = True
            threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
            self.addCleanup(srv.server_close)
            self.addCleanup(srv.shutdown)
            return srv.server_address[1]

        def post(port):
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            c.request("POST", "/radio/image", body=b"", headers={"X-BORG-TX": "1"})
            r = c.getresponse()
            body = r.read()
            c.close()
            return r.status, body

        with tempfile.TemporaryDirectory() as d:
            saved_dir, saved_retry = M.IMAGE_DIR, radio_clone.RETRY_S
            M.IMAGE_DIR, radio_clone.RETRY_S = pathlib.Path(d) / "imgs", 0
            self.addCleanup(setattr, M, "IMAGE_DIR", saved_dir)
            self.addCleanup(setattr, radio_clone, "RETRY_S", saved_retry)
            self.assertEqual(post(serve(False))[0], 403)
            self.assertEqual(radio.writes, [])                     # nothing sent to the radio
            on = serve(True)
            tx.mode = "voice"                                       # a transmission is running
            self.assertEqual(post(on)[0], 409)
            self.assertEqual(radio.writes, [])
            tx.mode = None
            status, body = post(on)
            self.assertEqual(status, 200, body)
            res = json.loads(body)
            self.assertNotIn("image", res)
            self.assertEqual(len((pathlib.Path(d) / "imgs" / res["file"]).read_bytes()), 0x1948)


class OnlyMagicTests(unittest.TestCase):
    """#252: "Kennung lesen" with one chosen magic, to see whether the radio also answers another model's."""

    def test_only_one_magic_byte_by_byte(self):
        uv82 = dict(radio_clone.MAGICS)["uv82"]
        r = FakeRadio(answer_magic=uv82)
        res = radio_clone.ident(r, settle=0, retry_s=0, want_version=False, only="uv82")
        self.assertTrue(res["ok"])
        self.assertEqual(res["model"], "uv82")
        self.assertEqual(r.writes[0], (uv82, 10))                 # CHIRP style, 10 ms gaps

    def test_radio_answering_only_291_stays_silent_for_uv82(self):
        r = FakeRadio()                                            # answers UV5R_MODEL_291 only
        res = radio_clone.ident(r, settle=0, retry_s=0, only="uv82")
        self.assertFalse(res["ok"])
        self.assertEqual(len([d for d, _ in r.writes if d[:1] == b"P"]), 1)   # one attempt, no others
        self.assertEqual(res["steps"][0], "uv82: magic 50bbff20130105 -> keine Antwort")

    def test_unknown_name_sends_nothing(self):
        r = FakeRadio()
        with self.assertRaises(ValueError):
            radio_clone.ident(r, settle=0, retry_s=0, only="nope")
        self.assertEqual((r.writes, r.state), ([], []))

    def test_monitor_offers_and_checks_the_choice(self):
        import http.client
        import importlib.util
        import threading
        spec = importlib.util.spec_from_file_location("rx_monitor_magic", ROOT / "tools" / "rx_monitor.py")
        M = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(M)
        M.CLONE_SETTLE_S = M.CLONE_RETRY_S = 0            # this module object only (#302)
        from borg import radio_tx as T
        for n, _ in radio_clone.MAGICS:
            self.assertIn(f'<option value="{n}">', M.MAGIC_OPTIONS)
        self.assertIn("__MAGIC_OPTIONS__", M.PAGE)

        class Finder:
            def note(self, t):
                pass

            def log_lines(self):
                return []

        class PttLink:
            def send(self, line):
                pass

        radio = FakeRadio()
        radio.finder = Finder()
        tx = T.Transmitter(PttLink(), lambda: None)
        srv = M.ThreadingHTTPServer(("127.0.0.1", 0), M.handler(M.Hub(M.TestTone()), tx, link=radio, clone=True))
        srv.daemon_threads = True
        threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)

        def req(method, path):
            c = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=20)
            c.request(method, path, body=b"", headers={"X-BORG-TX": "1"})
            r = c.getresponse()
            body = r.read()
            c.close()
            return r.status, body
        status, page = req("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn(b'<option value="uv82">nur uv82</option>', page)
        self.assertNotIn(b"__MAGIC_OPTIONS__", page)
        self.assertEqual(req("POST", "/radio/ident?press=1&magic=nope")[0], 400)
        self.assertEqual(radio.writes, [])                          # nothing sent for a bad name
        status, body = req("POST", "/radio/ident?press=2&magic=uv82")
        self.assertEqual(status, 409)                               # the fake radio answers 291 only
        self.assertEqual(json.loads(body)["steps"][0], "uv82: magic 50bbff20130105 -> keine Antwort")
        status, body = req("POST", "/radio/ident?press=3&magic=nope")
        self.assertEqual(status, 400)                               # the lock was released


class LinkClone(unittest.TestCase):
    """accept_clone: seq per node boot, reset with the session (review #208)."""

    def test_seq_restarts_with_a_new_session_after_node_reboot(self):
        f = nodelink.NodeFinder(KEY, "borg-8de8ac")
        link = nodelink.NodeLink(KEY, f, bind=("127.0.0.1", 0), hboot=5, auto=False)
        try:
            def sess(nboot, snonce):
                body = f"BORG/1S node=borg-8de8ac nboot={nboot} hboot=00000005 snonce={snonce:08x}"
                return telemetry.sign(KEY, body).encode()

            def x(nboot, snonce, seq):
                body = (f"BORG/1X node=borg-8de8ac nboot={nboot} hboot=00000005 snonce={snonce:08x} "
                        f"seq={seq} hex=06")
                return telemetry.sign(KEY, body).encode()
            addr = ("127.0.0.9", 47802)
            with f._cond:
                f.nboot, f.addr, f.last_seen = "0071ad87", addr[0], time.monotonic()
            self.assertTrue(link.accept_session(sess("0071ad87", 0xabcd), addr))
            self.assertTrue(link.accept_clone(x("0071ad87", 0xabcd, 40), addr))
            self.assertFalse(link.accept_clone(x("0071ad87", 0xabcd, 40), addr))     # replay
            self.assertEqual(link.clone_gaps, 0)                    # the first one after a session is no gap
            self.assertTrue(link.accept_clone(x("0071ad87", 0xabcd, 43), addr))
            self.assertEqual(link.clone_gaps, 2)                    # 41 and 42 lost on the way (#246)
            # the node reboots: new boot id, its seq starts at 1 again
            with f._cond:
                f.nboot = "11111111"
            with self.assertRaises(OSError):
                link._session()                     # drops the old session
            self.assertTrue(link.accept_session(sess("11111111", 0x1234), addr))
            self.assertTrue(link.accept_clone(x("11111111", 0x1234, 1), addr))
            self.assertEqual(link.clone_read(3, 0.1), b"\x06\x06\x06")
        finally:
            link.close()

    def test_node_log_is_read_under_the_lock(self):
        f = nodelink.NodeFinder(KEY, "borg-8de8ac")
        f.note("HOST CLONE x")
        self.assertEqual(f.log_lines()[0][1], "HOST CLONE x")
        src = (ROOT / "tools/rx_monitor.py").read_text()
        self.assertNotIn("list(link.finder.log)", src)
        self.assertNotIn("finder.log.append", src)


class Firmware(unittest.TestCase):
    def setUp(self):
        d = ROOT / "firmware/borg-node/main"
        self.main = (d / "main.c").read_text()
        self.net = (d / "netctl.c").read_text()

    def test_clone_tx_only_in_clone_mode_push_pull_ptt_locked(self):
        # 0.7.5 (operator GO 2026-12-30, #6): push-pull only in clone mode, open drain outside it
        self.assertIn("if (!*keyed && !locked && !s_clone)", self.main)      # no keying in clone mode
        attach = self.main[self.main.index("static void clone_attach"):self.main.index("static void clone_detach")]
        self.assertEqual(attach.count("gpio_set_direction(PTT_GPIO, GPIO_MODE_OUTPUT)"), 1)   # only before
        self.assertLess(attach.index("gpio_set_level(PTT_GPIO, 1)"), attach.index("GPIO_MODE_OUTPUT)"))  # high first
        after = attach[attach.index("uart_set_pin"):]
        self.assertNotIn("gpio_set_direction(", after)     # would route the GPIO back and cut UART TX (review #208)
        self.assertIn("gpio_od_disable(PTT_GPIO)", after)
        self.assertNotIn("gpio_od_enable(PTT_GPIO)", attach)
        self.assertLess(attach.index("GPIO_MODE_OUTPUT)"), attach.index("uart_set_pin"))
        detach = self.main[self.main.index("static void clone_detach"):]
        detach = detach[:detach.index("\n}\n")]
        self.assertIn("gpio_config(&s_ptt_io)", detach)     # back to open drain, released
        self.assertIn(".mode = GPIO_MODE_OUTPUT_OD", self.main)
        self.assertEqual(self.main.count("uart_write_bytes(RXD_UART"), 2)     # both in the clone queue loop
        loop = self.main[self.main.index("while (s_clone && xQueueReceive(s_cloneq"):]
        self.assertIn("uart_write_bytes(RXD_UART", loop[:600])
        self.assertIn('clone_detach("idle")', self.main)
        self.assertIn("ptt_release(\"clone\", &st.keyed);", self.main)

    def test_rx_pull_up_only_in_clone_mode(self):
        # #6, 0.6.13: the loop test BLAU-BRAUN needs a pull-up; outside clone mode none is set
        attach = self.main[self.main.index("static void clone_attach"):self.main.index("static void clone_detach")]
        detach = self.main[self.main.index("static void clone_detach"):]
        detach = detach[:detach.index("\n}\n")]
        self.assertIn("gpio_pullup_en(RXD_GPIO)", attach)
        self.assertIn("gpio_pullup_dis(RXD_GPIO)", detach)
        self.assertEqual(self.main.count("gpio_pullup_en("), 1)
        self.assertIn("rxd_level=%d", self.main)

    def test_clone_only_signed_in_session_and_ends_on_link_loss(self):
        self.assertIn('strcmp(cmd, "cl_on") == 0', self.net)
        on = self.net[self.net.index('strcmp(cmd, "cl_on")'):]
        self.assertIn("!s_ota && !ptt_keyed()", on[:200])
        down = self.net[self.net.index("void netctl_link_down"):]
        self.assertIn("ptt_net('E')", down[:300])
        self.assertIn("ptt_clone_active()", self.net[self.net.index('"ota") == 0'):][:600])  # no OTA in clone

class WrongAnswerRestTests(unittest.TestCase):
    """#6, bench 2026-12-30 17:24: the radio sent 10 bytes, the log showed only the first."""

    class Link:
        def __init__(self, rx):
            self.rx = bytearray(rx)

        def clone_read(self, n, timeout):
            out, self.rx = bytes(self.rx[:n]), self.rx[n:]
            return out

    def test_rest_after_wrong_byte_is_shown(self):
        link = self.Link(b"\x00\xf8\x80\x00")
        first = link.clone_read(1, 1.0)
        self.assertEqual(radio_clone._rest(link, first), " (danach 3 Bytes: f88000)")

    def test_no_rest_after_ack_or_silence(self):
        link = self.Link(b"\x99")
        self.assertEqual(radio_clone._rest(link, radio_clone.ACK), "")
        self.assertEqual(radio_clone._rest(link, b""), "")
        self.assertEqual(link.rx, bytearray(b"\x99"))          # nothing consumed

    def test_wrong_byte_without_rest(self):
        self.assertEqual(radio_clone._rest(self.Link(b""), b"\x00"), " (danach nichts)")


class SettleTests(unittest.TestCase):
    def test_line_held_high_before_the_first_magic(self):
        # #6, bench 2026-12-30: the radio did not answer 0.3 s after clone mode on
        import inspect
        self.assertGreaterEqual(radio_clone.SETTLE_S, 2.0)
        self.assertLess(radio_clone.SETTLE_S, 5.0)          # well inside the node's 10 s idle limit
        for f in (radio_clone.ident, radio_clone.download):
            self.assertEqual(inspect.signature(f).parameters["settle"].default, radio_clone.SETTLE_S)

    def test_monitor_uses_the_radio_clone_defaults(self):
        # #302: the monitor passes its own names, so tests can set 0; their values are radio_clone's
        import importlib.util
        spec = importlib.util.spec_from_file_location("rx_monitor_settle", ROOT / "tools" / "rx_monitor.py")
        M = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(M)
        self.assertEqual((M.CLONE_SETTLE_S, M.CLONE_RETRY_S), (radio_clone.SETTLE_S, radio_clone.RETRY_S))


class AttemptTests(unittest.TestCase):
    def test_order_and_burst(self):
        # #6, bench 2026-12-30: uv5r.py style first, then one-write bursts as baofeng_common.py does
        a = radio_clone.ATTEMPTS
        self.assertEqual(a[0], ("uv5r-291", bytes.fromhex("50bbff20120725"), 10))
        self.assertEqual(a[1], ("uv5r-291 burst", bytes.fromhex("50bbff20120725"), 0))
        self.assertEqual(a[2], ("wp970i burst", b"\x50\xBB\xFF\x20\x14\x04\x13", 0))
        self.assertEqual(a[3], ("uv9g burst", b"\x50\xBB\xFF\x20\x12\x05\x25", 0))
        self.assertEqual([x[0] for x in a[4:]], [n for n, _ in radio_clone.MAGICS[1:]])
        self.assertTrue(all(g == 10 for _, _, g in a[4:]))
        self.assertEqual(len({(m, g) for _, m, g in a}), len(a))      # no attempt twice

    def test_burst_attempt_found_by_ident(self):
        r = FakeRadio(answer_magic=bytes.fromhex("50bbff20140413"))
        res = radio_clone.ident(r, settle=0, retry_s=0)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["model"], "wp970i burst")


class WritingRadio(FakeRadio):
    """FakeRadio that also takes CHIRP write frames 'X' addr 0x10 + 16 bytes (#6)."""

    def __init__(self, refuse_at=None, ack_now=False, **kw):
        super().__init__(**kw)
        self.refuse_at, self.ack_now, self.written = refuse_at, ack_now, []

    def clone_write(self, data, gap_ms=0):
        if data[:1] == b"X" and len(data) == 4 + 0x10 and self.stage == "clone":
            self.writes.append((data, gap_ms))
            addr = int.from_bytes(data[1:3], "big")
            if addr == self.refuse_at:
                return
            self.mem[addr:addr + 0x10] = data[4:]
            self.written.append(addr)
            out = (b"\x06" if self.blocks and not self.written[:-1] and not self.ack_now else b"") + b"\x06"
            for b in out:
                self.rx.put(b)
            return
        if self.ack_now and self.stage == "clone" and data[:1] == b"S":
            self.writes.append((data, gap_ms))
            addr, size = int.from_bytes(data[1:3], "big"), data[3]
            for b in b"X" + data[1:4] + bytes(self.mem[addr:addr + size]):
                self.rx.put(b)
            self.blocks += 1
            return
        if self.ack_now and data == b"\x06" and self.stage == "clone" and self.blocks:
            self.writes.append((data, gap_ms))
            self.rx.put(0x06)                  # this radio answers the block ack at once
            return
        super().clone_write(data, gap_ms)


def _image_of(r):
    return bytes.fromhex("aa30760400000ddd")[:-1] + b"\xdd" + bytes(r.mem[0:0x1800]) + bytes(r.mem[0x1EC0:0x2000])


class UploadUnchanged(unittest.TestCase):
    def setUp(self):
        saved = radio_clone.WRITE_PAUSE_S, radio_clone.BLOCK_PAUSE_S
        radio_clone.WRITE_PAUSE_S = radio_clone.BLOCK_PAUSE_S = 0       # the fake answers at once

        def restore():
            radio_clone.WRITE_PAUSE_S, radio_clone.BLOCK_PAUSE_S = saved
        self.addCleanup(restore)

    def _radio(self, **kw):
        r = WritingRadio(**kw)
        r.mem[0x1FC0 + 15] = 0x00                      # no dropped byte: aux read in 0x40 blocks
        return r

    def test_unchanged_image_is_written_back_main_only(self):
        for ack_now in (False, True):
            with self.subTest(ack_now=ack_now):
                r = self._radio(ack_now=ack_now)
                img = _image_of(r)
                before = bytes(r.mem)
                res = radio_clone.upload_unchanged(r, img, settle=0, retry_s=0)
                self.assertEqual(res["written_blocks"], (0xCF0 + 0xF0 + 0xA00) // 0x10)
                self.assertEqual(bytes(r.mem), before)                   # nothing changed
                w = set(r.written)
                self.assertFalse(w & set(range(0x0CF0, 0x0D00)) or w & set(range(0x0DF0, 0x0E00)))
                self.assertTrue(all(a < 0x1800 for a in w))             # aux never written
                self.assertEqual(r.state, ["on", "off"])

    def test_a_different_radio_memory_refuses_before_any_write(self):
        r = self._radio()
        img = bytearray(_image_of(r))
        img[3860] ^= 0x01                                                # one bit, VFO A frequency
        with self.assertRaisesRegex(radio_clone.CloneError, "weicht in 1 Bytes"):
            radio_clone.upload_unchanged(r, bytes(img), settle=0, retry_s=0)
        self.assertEqual(r.written, [])
        self.assertEqual(r.state, ["on", "off"])

    def test_other_ident_refuses(self):
        r = self._radio()
        img = b"\x00" * 8 + _image_of(r)[8:]
        with self.assertRaisesRegex(radio_clone.CloneError, "Kennung"):
            radio_clone.upload_unchanged(r, img, settle=0, retry_s=0)
        self.assertEqual(r.written, [])

    def test_missing_ack_stops_and_memory_is_unchanged(self):
        r = self._radio(refuse_at=0x0400)
        img = _image_of(r)
        before = bytes(r.mem)
        with self.assertRaisesRegex(radio_clone.CloneError, "Block 0400 nicht bestätigt.*64 Blöcke davor"):
            radio_clone.upload_unchanged(r, img, settle=0, retry_s=0)
        self.assertEqual(bytes(r.mem), before)
        self.assertNotIn(0x0410, r.written)                              # stops at the first refusal
        self.assertEqual(r.state, ["on", "off"])

    def test_wrong_size_never_enters_clone_mode(self):
        r = self._radio()
        with self.assertRaises(radio_clone.CloneError):
            radio_clone.upload_unchanged(r, b"short", settle=0, retry_s=0)
        self.assertEqual(r.state, [])

    def test_download_never_sends_a_write_frame(self):
        r = self._radio()
        radio_clone.download(r, settle=0, retry_s=0)
        self.assertFalse(any(d[:1] == b"X" for d, _ in r.writes))
        self.assertEqual(r.written, [])

class MonitorUpload(unittest.TestCase):
    """#6: /radio/upload and /radio/images in a real rx_monitor handler with a simulated radio."""

    def setUp(self):
        import importlib.util
        import tempfile
        import threading
        spec = importlib.util.spec_from_file_location("rx_monitor_upload", ROOT / "tools" / "rx_monitor.py")
        self.M = M = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(M)
        from borg import radio_tx as T
        saved = (radio_clone.WRITE_PAUSE_S, radio_clone.BLOCK_PAUSE_S, radio_clone.upload_unchanged,
                 radio_clone.download)
        up, down = radio_clone.upload_unchanged, radio_clone.download
        radio_clone.WRITE_PAUSE_S = radio_clone.BLOCK_PAUSE_S = 0
        radio_clone.upload_unchanged = lambda link, image, **kw: up(link, image, **kw | {"settle": 0, "retry_s": 0})
        radio_clone.download = lambda link, **kw: down(link, **kw | {"settle": 0, "retry_s": 0})

        def restore():
            (radio_clone.WRITE_PAUSE_S, radio_clone.BLOCK_PAUSE_S, radio_clone.upload_unchanged,
             radio_clone.download) = saved
        self.addCleanup(restore)
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.dir = pathlib.Path(t.name) / "imgs"
        saved_dir, M.IMAGE_DIR, M.VERIFY_PAUSE_S = M.IMAGE_DIR, self.dir, 0
        self.addCleanup(setattr, M, "IMAGE_DIR", saved_dir)

        class Finder:
            def __init__(self):
                self.lines = []

            def note(self, t):
                self.lines.append(t)

            def log_lines(self):
                return list(self.lines)

        class PttLink:
            def send(self, line):
                pass

        class SessionRadio(WritingRadio):
            def clone_on(self):                       # each clone session starts with a new handshake
                super().clone_on()
                self.stage, self.blocks = "idle", 0

        self.radio = r = SessionRadio()
        r.mem[0x1FC0 + 15] = 0x00                      # no dropped byte: aux read in 0x40 blocks
        r.finder = Finder()
        self.tx = T.Transmitter(PttLink(), lambda: None)
        self.ports = {}
        for clone in (False, True):
            srv = M.ThreadingHTTPServer(("127.0.0.1", 0), M.handler(M.Hub(M.TestTone()), self.tx, link=r,
                                                                      clone=clone))
            srv.daemon_threads = True
            threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
            self.addCleanup(srv.server_close)
            self.addCleanup(srv.shutdown)
            self.ports[clone] = srv.server_address[1]
        # a saved image under an older name, so the verify image saved later never collides with it
        img = _image_of(r)
        import hashlib
        self.dir.mkdir(mode=0o700)
        self.name = "20261231T100000Z-" + hashlib.sha256(img).hexdigest()[:8] + ".img"
        (self.dir / self.name).write_bytes(img)
        self.image = img

    def _req(self, method, path, clone=True):
        import http.client
        c = http.client.HTTPConnection("127.0.0.1", self.ports[clone], timeout=10)
        c.request(method, path, body=b"", headers={"X-BORG-TX": "1"})
        r = c.getresponse()
        body = r.read()
        c.close()
        return r.status, body

    def _upload(self, name, clone=True):
        return self._req("POST", f"/radio/upload?press=1&file={name}", clone)

    def test_needs_the_clone_release(self):
        self.assertEqual(self._upload(self.name, clone=False)[0], 403)
        self.assertEqual(self._req("GET", "/radio/images", clone=False)[0], 403)
        self.assertEqual((self.radio.writes, self.radio.state), ([], []))

    def test_busy_while_transmitting_or_cloning(self):
        self.tx.mode = "voice"
        self.assertEqual(self._upload(self.name)[0], 409)
        self.tx.mode = None
        self.assertTrue(self.M._clone_lock.acquire(blocking=False))
        try:
            self.assertEqual(self._upload(self.name)[0], 409)
        finally:
            self.M._clone_lock.release()
        self.assertEqual((self.radio.writes, self.radio.state), ([], []))

    def test_bad_names_symlinks_and_sizes_are_refused(self):
        import os
        sha8 = self.name[17:25]
        (self.dir / f"20261231T100001Z-{sha8}.img").write_bytes(self.image[:-1])           # wrong size
        (self.dir / f"20261231T100002Z-{sha8}.img").write_bytes(self.image + b"\x00")
        os.symlink(self.dir / self.name, self.dir / f"20261231T100003Z-{sha8}.img")         # symlink
        (self.dir / "20261231T100004Z-00000000.img").write_bytes(self.image)               # sha8 mismatch
        outside = self.dir.parent / self.name
        outside.write_bytes(self.image)
        for name in ("", "x.img", self.name[:-4], self.name + ".json", "../" + self.name,
                     "..%2F" + self.name, "imgs/" + self.name, "/" + self.name, self.name.upper(),
                     f"20261231T100001Z-{sha8}.img", f"20261231T100002Z-{sha8}.img",
                     f"20261231T100003Z-{sha8}.img", "20261231T100004Z-00000000.img",
                     "20261231T100009Z-12345678.img"):
            with self.subTest(name=name):
                self.assertEqual(self._upload(name)[0], 400)
        self.assertEqual((self.radio.writes, self.radio.state), ([], []))

    def test_symlinked_image_directory_is_refused(self):
        import os
        link = self.dir.parent / "linked"
        os.symlink(self.dir, link)
        self.M.IMAGE_DIR = link
        self.assertEqual(self._upload(self.name)[0], 400)
        self.assertEqual(self.radio.state, [])

    def test_unchanged_image_is_written_and_verified(self):
        before = bytes(self.radio.mem)
        status, body = self._upload(self.name)
        self.assertEqual(status, 200, body)
        res = json.loads(body)
        self.assertEqual(res["written_blocks"], (0xCF0 + 0xF0 + 0xA00) // 0x10)
        self.assertTrue(res["ok"] and res["verify_ok"])
        self.assertIsNone(res["error"])
        self.assertEqual(res["sha256"], res["verify_sha256"])
        self.assertEqual(res["file"], self.name)
        self.assertEqual((self.dir / res["verify_file"]).read_bytes(), self.image)
        self.assertNotIn("image", res)
        self.assertEqual(bytes(self.radio.mem), before)
        self.assertEqual(self.radio.state, ["on", "off", "on", "off"])          # upload, then verify
        notes = [x for x in self.radio.finder.lines if x.startswith("HOST CLONE Upload ")]
        self.assertEqual(len(notes), 1)
        self.assertEqual(json.loads(notes[0][len("HOST CLONE Upload "):]), res)

    def test_a_differing_radio_is_not_written(self):
        self.radio.mem[0x0F00] ^= 0x01
        status, body = self._upload(self.name)
        self.assertEqual(status, 409)
        res = json.loads(body)
        self.assertFalse(res["ok"])
        self.assertIsNone(res["written_blocks"])
        self.assertIsNone(res["verify_ok"])
        self.assertIn("nichts geschrieben", res["error"])
        self.assertEqual(self.radio.written, [])
        self.assertFalse(any(d[:1] == b"X" for d, _ in self.radio.writes))
        self.assertEqual(self.radio.state, ["on", "off"])                       # no verify session

    def test_verify_mismatch_is_not_ok(self):
        down = radio_clone.download

        def changed(link, **kw):
            res = down(link, **kw)
            return res | {"sha256": "0" * 64}
        radio_clone.download = changed
        status, body = self._upload(self.name)
        res = json.loads(body)
        self.assertEqual(status, 409)
        self.assertEqual(res["written_blocks"], (0xCF0 + 0xF0 + 0xA00) // 0x10)
        self.assertFalse(res["ok"] or res["verify_ok"])
        self.assertIn("verify", res["error"])

    def test_images_lists_names_only(self):
        import os
        for i in range(12):
            (self.dir / f"20261230T{i:06d}Z-0000000{i % 10}.img").write_bytes(b"x" * i)
        os.symlink(self.dir / self.name, self.dir / "20261231T235959Z-11111111.img")
        (self.dir / "20261231T235958Z-22222222.json").write_text("{}")
        (self.dir / "notes.img").write_bytes(b"")
        status, body = self._req("GET", "/radio/images")
        self.assertEqual(status, 200)
        lst = json.loads(body)
        self.assertEqual(len(lst), 10)
        self.assertEqual(lst[0], {"file": self.name, "sha8": self.name[17:25], "size": len(self.image)})
        self.assertEqual([x["file"] for x in lst], sorted((x["file"] for x in lst), reverse=True))
        self.assertTrue(all(set(x) == {"file", "sha8", "size"} for x in lst))
        self.assertNotIn("20261231T235959Z-11111111.img", body.decode())
        self.assertEqual(self.radio.state, [])                                  # no radio traffic

    def test_page_offers_the_button_only_with_clone_and_confirms(self):
        page = self.M.PAGE
        self.assertIn('<button id="cupb" hidden>Unverändert zurückschreiben (nur bytegleich, Dummy-Load!)</button>', page)
        self.assertIn("cup.hidden=cupb.hidden=!s.clone", page)
        self.assertRegex(page, r"if\(!confirm\('Abbild '\+f\+")


class SaveImageNames(unittest.TestCase):
    def test_same_content_in_the_same_second_gets_the_next_second(self):
        import tempfile
        from unittest import mock
        res = {"image": b"x" * 8, "sha256": "ab" * 32, "model": "m"}
        with tempfile.TemporaryDirectory() as d, mock.patch.object(radio_clone.time, "time", return_value=1798711200):
            a = radio_clone.save_image(res, d)
            b = radio_clone.save_image(res, d)
        self.assertEqual(a.name, "20261231T100000Z-abababab.img")
        self.assertEqual(b.name, "20261231T100001Z-abababab.img")


if __name__ == "__main__":
    unittest.main()

