# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""End-to-end RX over IP in simulation (#30, #9). Loopback UDP only, no hardware."""
import pathlib
import sys
import unittest
from datetime import datetime, timezone

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg.audio import Codec  # noqa: E402
from borg.audio.sim import ChannelConfig  # noqa: E402
from borg.logbook import Kind, Logbook  # noqa: E402
from borg.station import RADIO_PROFILES, ActiveChannel, load_repeaters  # noqa: E402
from borg.station.pipeline import ScriptedRxAudio, run_rx_over_ip  # noqa: E402

REPEATERS = ROOT / "contracts" / "station" / "repeaters.v1.json"
T0 = datetime(2026, 12, 27, 18, 30, tzinfo=timezone.utc)
ONE_OVER = [(1.0, 0), (2.0, 8000), (1.0, 0)]     # silence, 2 s carrier/tone, silence


class RxOverIpTests(unittest.TestCase):
    def setUp(self):
        self.lb = Logbook()
        self.addCleanup(self.lb.close)
        self.ch = ActiveChannel.from_repeater(load_repeaters(REPEATERS)["DB0SE"],
                                              RADIO_PROFILES["uv5r-class-sim"])

    def run_link(self, parts, link=None, lb=None):
        src = ScriptedRxAudio(Codec.PCM16_8K, 20, parts)
        return run_rx_over_ip(src, src.n_frames, lb or self.lb, self.ch, T0, link=link)

    def test_one_over_gives_one_rx_event(self):
        r = self.run_link(ONE_OVER)
        self.assertEqual(len(r.entry_ids), 1)
        e = self.lb.get(r.entry_ids[0])
        self.assertIs(e.kind, Kind.RX_EVENT)
        self.assertIsNone(e.call_raw)
        self.assertEqual(e.source, "rx-capture-sim")
        self.assertEqual(e.repeater_id, "DB0SE")
        self.assertAlmostEqual(e.rx_mhz, 438.95)
        dur = (e.end_utc - e.start_utc).total_seconds()
        self.assertTrue(1.5 <= dur <= 2.5, dur)
        start = (e.start_utc - T0).total_seconds()
        self.assertTrue(0.8 <= start <= 1.3, start)
        self.assertEqual(r.report.loss_rate, 0.0)

    def test_lossy_jittery_link_still_one_event(self):
        link = ChannelConfig(delay_ms=40, jitter_ms=30, loss=0.05, reorder=0.1,
                             duplicate=0.05, seed=7)
        r = self.run_link(ONE_OVER, link)
        self.assertGreater(r.report.loss_rate, 0.0)
        self.assertEqual(len(r.entry_ids), 1, [s.duration_s for s in r.segments])

    def test_two_overs_two_events(self):
        r = self.run_link([(0.5, 0), (1.0, 8000), (1.5, 0), (1.0, 8000), (0.5, 0)])
        self.assertEqual(len(r.entry_ids), 2)

    def test_over_at_end_of_stream_is_logged(self):
        r = self.run_link([(1.0, 0), (1.5, 8000)])
        self.assertEqual(len(r.entry_ids), 1)

    def test_dead_link_creates_no_phantom_event(self):
        r = self.run_link(ONE_OVER, ChannelConfig(loss=1.0, seed=3))
        self.assertEqual(r.report.arrived_unique, 0)
        self.assertEqual(r.entry_ids, [])
        self.assertEqual(self.lb.entries(), [])

    def test_lossy_link_on_silence_conceals_without_phantom_event(self):
        r = self.run_link([(4.0, 0)], ChannelConfig(loss=0.5, seed=11))
        self.assertGreater(r.report.jitter.lost, 10)   # concealed frames were played
        self.assertEqual(r.entry_ids, [])

    def test_silence_and_weak_noise_give_nothing(self):
        r = self.run_link([(3.0, 0)])
        self.assertEqual(r.entry_ids, [])
        r = self.run_link([(3.0, 60)])  # about -55 dBFS, below the squelch
        self.assertEqual(r.entry_ids, [])

    def test_rerun_is_deduplicated(self):
        link = ChannelConfig(delay_ms=40, jitter_ms=10, seed=5)
        a = self.run_link(ONE_OVER, link)
        b = self.run_link(ONE_OVER, link)
        self.assertEqual(len(a.entry_ids), 1)
        self.assertEqual(b.entry_ids, [])
        self.assertEqual(len(self.lb.entries()), 1)

    def test_naive_start_refused(self):
        src = ScriptedRxAudio(Codec.PCM16_8K, 20, ONE_OVER)
        with self.assertRaises(ValueError):
            run_rx_over_ip(src, src.n_frames, self.lb, self.ch, datetime(2026, 12, 27))

    def test_scripted_audio_checks(self):
        with self.assertRaises(ValueError):
            ScriptedRxAudio(Codec.PCM16_8K, 20, [(-1.0, 0)])
        with self.assertRaises(ValueError):
            ScriptedRxAudio(Codec.PCM16_8K, 20, [(1.0, 40000)])
        s = ScriptedRxAudio(Codec.PCM16_8K, 20, [(0.03, 100)])
        self.assertEqual(s.n_frames, 2)
        self.assertEqual(len(s()), 320)


if __name__ == "__main__":
    unittest.main()
