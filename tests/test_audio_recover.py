# SPDX-License-Identifier: GPL-3.0-or-later
"""Sound-card RX stall recovery and audio state telemetry (#23, firmware 0.7.7): structure checks."""
import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SRC = (ROOT / "firmware/borg-node/main/audio.c").read_text()


def fn(name):
    a = SRC.index(f"static void {name}(")
    return SRC[a:SRC.index("\n}\n", a)]


class AudioRecover(unittest.TestCase):
    def test_state_lines_reach_the_host(self):
        self.assertIn("wifi_send(line);", fn("aout"))
        self.assertNotRegex(SRC, r'printf\("BORG AUDIO state')       # every state line goes through aout
        for st in ("disconnected", "failed dir=%s step=open", "streaming", "stalled"):
            self.assertIn(f"BORG AUDIO state={st}", SRC)

    def test_stall_reopen_is_bounded_and_rx_only(self):
        stall = int(re.search(r"#define RX_STALL_MS (\d+)", SRC).group(1))
        retry = int(re.search(r"#define RX_RETRY_MS (\d+)", SRC).group(1))
        self.assertGreaterEqual(stall, 1000)                          # 100 frames: not a scheduling hiccup
        self.assertGreaterEqual(retry, 2 * stall)                      # no reopen loop
        body = fn("rx_reopen")
        self.assertNotIn("s_tx", body)                                 # playback untouched (PTT path)
        self.assertNotIn("ptt", body.lower())
        self.assertLess(body.index("s_rx = NULL;"), body.index("uac_host_device_close(h);"))   # reader out first
        self.assertIn("xQueueSend(s_evq", body)                       # reopened by ctl_task like at connect
        self.assertIn("now - retried >= RX_RETRY_MS", fn("stat_task"))

    def test_reopen_uses_the_event_that_opened_rx(self):
        body = fn("open_stream")
        self.assertLess(body.index("s_rx_evt = *e;"), body.index("s_rx = h;"))


class HeartbeatAudio(unittest.TestCase):
    def test_heartbeat_carries_audio_state(self):
        main = (ROOT / "firmware/borg-node/main/main.c").read_text()
        hb = main[main.index("const unsigned as = audio_streams();"):]
        hb = hb[:hb.index("next_hb +=")]
        for k in ("aud=", "afr=", "are=", "audio_streams()", "audio_rx_frames()", "audio_reopens()"):
            self.assertIn(k, hb)
        hdr = (ROOT / "firmware/borg-node/main/audio.h").read_text()
        off = hdr[hdr.index("#else"):]
        for f in ("audio_streams", "audio_rx_frames", "audio_reopens"):
            self.assertIn(f, off)                               # stubs for builds without audio

    def test_fwlog_reads_extended_heartbeat(self):
        import sys
        sys.path.insert(0, str(ROOT / "src"))
        from borg import fwlog
        r = fwlog.parse("BORG BOOT fw=x\nBORG HB n=1 up_ms=2 heap=3 rxd_bytes=0 aud=rt afr=100 are=0\n")
        self.assertEqual(r["beats"][0]["aud"], "rt")
        self.assertEqual(r["beats"][0]["afr"], "100")


if __name__ == "__main__":
    unittest.main()
