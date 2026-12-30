# SPDX-License-Identifier: GPL-3.0-or-later
"""Clone edge trace (#246): decoder vectors and the firmware side, offline."""
import pathlib
import random
import re
import subprocess
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg import clone_trace as ct  # noqa: E402

MAGIC_A = bytes.fromhex("50bbff20120725")       # CHIRP uv5r.py UV5R_MODEL_291
MAGIC_B = bytes.fromhex("50bbff0125984d")       # CHIRP uv5r.py UV5R_MODEL_ORIG
GAP = 10_000 + 1_042                            # 10 ms after each byte plus wait_tx_done slack
IDENT = bytes.fromhex("aa30760400002edd")       # 8-byte ident shape: 0xAA ... 0xDD (synthetic)


def request(magic=MAGIC_A, t0=300_000.0):
    return ct.encode(magic, t0=t0, gap_us=GAP)


def req_end(magic=MAGIC_A, t0=300_000.0):
    return t0 + len(magic) * (10 * 1e6 / ct.BAUD + GAP) - GAP


def trace(blau, braun, **kw):
    return ct.parse(ct.render(blau, braun, **kw))


class Vectors(unittest.TestCase):
    def test_both_chirp_sequences_decode_bytewise(self):
        for m in (MAGIC_A, MAGIC_B):
            r = ct.report(trace(request(m), []), m)
            self.assertEqual(r["request"], m.hex())
            self.assertTrue(r["request_framing_ok"])
            self.assertEqual(len(r["gaps_us"]), 6)
            self.assertTrue(all(abs(g - GAP) <= 2 for g in r["gaps_us"]))

    def test_silence_stops_at_no_answer(self):
        r = ct.report(trace(request(), []), MAGIC_A)
        self.assertEqual(r["answer"], "")
        self.assertEqual(r["stops_at"], "no answer on BRAUN")
        self.assertIsNone(r["latency_us"])

    def test_single_00_is_not_ack(self):
        ans = ct.encode(b"\x00", t0=req_end() + 5_000)
        r = ct.report(trace(request(), ans), MAGIC_A)
        self.assertEqual(r["answer"], "00")
        self.assertEqual(r["stops_at"], "answer 00 is not ACK 06")

    def test_echo_is_seen_as_answer_bytes_not_ack(self):
        r = ct.report(trace(request(), request()), MAGIC_A)   # loopback: BRAUN mirrors BLAU
        self.assertEqual(r["answer"], MAGIC_A.hex())
        self.assertEqual(r["stops_at"], "answer 50 is not ACK 06")

    def test_ack_and_latency(self):
        t = req_end() + 3_000
        r = ct.report(trace(request(), ct.encode(b"\x06", t0=t)), MAGIC_A)
        self.assertEqual(r["answer"], "06")
        self.assertIsNone(r["stops_at"])
        self.assertAlmostEqual(r["latency_us"], 3_000, delta=3)

    def test_late_answer_still_decoded(self):
        t = req_end() + 900_000
        r = ct.report(trace(request(), ct.encode(b"\x06", t0=t)), MAGIC_A)
        self.assertEqual(r["answer"], "06")
        self.assertGreater(r["latency_us"], 800_000)

    def test_answer_past_window_is_cut(self):
        t = 1_499_500
        r = ct.report(trace(request(), ct.encode(b"\x06", t0=t)), MAGIC_A)
        self.assertEqual(r["answer"], "")

    def test_full_ident_and_short_ident(self):
        e = req_end()
        braun = ct.encode(b"\x06", t0=e + 2_000) + ct.encode(IDENT, t0=e + 30_000)
        blau = request() + ct.encode(b"\x02", t0=e + 15_000)
        r = ct.report(trace(blau, braun), MAGIC_A)
        self.assertEqual(r["answer"], "06" + IDENT.hex())
        self.assertEqual(r["request"], MAGIC_A.hex() + "02")
        short = ct.encode(b"\x06", t0=e + 2_000) + ct.encode(IDENT[:5], t0=e + 30_000)
        self.assertEqual(ct.report(trace(blau, short), MAGIC_A)["answer"], "06" + IDENT[:5].hex())

    def test_wrong_request_and_no_request(self):
        r = ct.report(trace(request(MAGIC_B), []), MAGIC_A)
        self.assertTrue(r["stops_at"].startswith("request differs"))
        self.assertEqual(ct.report(trace([], []), MAGIC_A)["stops_at"], "no request on BLAU")

    def test_framing_error_on_low_stop_bit(self):
        bit = 1e6 / ct.BAUD
        t0 = 1000.0
        blau = [(int(t0), 0), (int(t0 + 12 * bit), 1)]     # line held low across the stop bit
        r = ct.report(trace(blau, []), None)
        self.assertEqual(r["request"], "00")
        self.assertFalse(r["request_framing_ok"])
        self.assertEqual(r["stops_at"], "request framing error on BLAU")

    def test_jitter_of_interrupt_latency_tolerated(self):
        rnd = random.Random(246)
        jit = lambda es: [(t + rnd.randint(-15, 15), lv) for t, lv in es]   # noqa: E731
        r = ct.report(trace(jit(request()), jit(ct.encode(b"\x06", t0=req_end() + 4_000))), MAGIC_A)
        self.assertEqual((r["request"], r["answer"]), (MAGIC_A.hex(), "06"))

    def test_overflow_and_missing_parts_reported(self):
        text = ct.render(request(), [], per_line=8).replace("ovf=0", "ovf=1")
        self.assertEqual(ct.report(ct.parse(text), MAGIC_A)["stops_at"],
                         "trace incomplete (overflow or lost parts)")
        lines = ct.render(request(), [], per_line=8).splitlines()
        tr = ct.parse("\n".join(l for l in lines if "part=2/" not in l))
        self.assertEqual(tr.missing_parts, [2])

    def test_parse_takes_last_trace_amid_other_lines(self):
        a = ct.render(request(MAGIC_B), [])
        b = ct.render(request(MAGIC_A), ct.encode(b"\x06", t0=req_end() + 2_000))
        text = "t=1 BORG CLONE state=on\n" + a + "noise\n" + b + "BORG CLONE state=off\n"
        self.assertEqual(ct.report(ct.parse(text), MAGIC_A)["answer"], "06")

    def test_count_mismatch_raises(self):
        text = ct.render(request(), [])
        text = re.sub(r"n=\d+", "n=3", text, count=1)
        with self.assertRaises(ct.TraceError):
            ct.parse(text)
        with self.assertRaises(ct.TraceError):
            ct.parse("nothing here")

    def test_cli(self):
        text = ct.render(request(), [])
        p = subprocess.run([sys.executable, "-I", str(ROOT / "tools/clone_trace.py"), "-"], input=text,
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("50bbff20120725", p.stdout)
        self.assertIn("no answer on BRAUN", p.stdout)
        p = subprocess.run([sys.executable, "-I", str(ROOT / "tools/clone_trace.py"), "-"], input="x",
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 2)


class Firmware(unittest.TestCase):
    def setUp(self):
        self.main = (ROOT / "firmware/borg-node/main/main.c").read_text()

    def _fn(self, name):
        a = self.main.index(f"static void {name}(")
        return self.main[a:self.main.index("\n}\n", a)]

    def test_trace_only_reads_pads(self):
        for fn in ("edge_isr", "edge_arm", "edge_dump"):
            body = self._fn(fn)
            for bad in ("gpio_set_level", "gpio_set_direction", "gpio_pullup_en", "gpio_pulldown_en",
                        "gpio_config", "uart_write", "gpio_od_"):
                self.assertNotIn(bad, body, f"{fn} must not drive or pull ({bad})")
        self.assertNotIn("out(", self._fn("edge_isr"))           # no printing while recording

    def test_trace_window_covers_handshake_and_answer(self):
        win = int(re.search(r"#define EDGE_WINDOW_US (\d+)", self.main).group(1))
        n = int(re.search(r"#define EDGE_MAX (\d+)", self.main).group(1))
        self.assertGreaterEqual(win, 70_000 + 1_000_000)          # seven bytes with gaps + 1 s answer
        self.assertGreaterEqual(n, 2 * 9 * 8 + 2 * 9 * 13)         # both lines, request + ident, worst case
        self.assertNotIn("clone_wave", self.main)

    def test_trace_armed_only_in_clone_queue_and_dumped_on_detach(self):
        loop = self.main[self.main.index("while (s_clone && xQueueReceive(s_cloneq"):]
        self.assertIn("edge_arm();", loop[:200])
        self.assertEqual(self.main.count("edge_arm();"), 1)
        self.assertIn("edge_dump();", self._fn("clone_detach"))
        self.assertIn("s_edge_done = false;", self.main)          # one trace per clone session
        start = self.main[self.main.index("static bool ptt_start(void)"):]
        self.assertIn("gpio_install_isr_service(0)", start[:900])

    def test_byte_gap_never_shorter_than_requested(self):
        # vTaskDelay(pdMS_TO_TICKS(10)) is one tick at 100 Hz and may return at once (#246)
        self.assertIn("vTaskDelay(pdMS_TO_TICKS(cm.gap_ms) + 1);", self.main)
        self.assertNotIn("vTaskDelay(pdMS_TO_TICKS(cm.gap_ms));", self.main)


if __name__ == "__main__":
    unittest.main()
