# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Per-frame timestamps from the AFSK1200 receiver and their use in PacketCapture
(#46, #31). Receive only, simulation only."""
import pathlib
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg.logbook import Kind, Logbook  # noqa: E402
from borg.packet import Digi, Frame, ax25, decode_samples, decode_samples_timed, \
    decode_wav_timed  # noqa: E402
from borg.station import RADIO_PROFILES, ActiveChannel, PacketCapture  # noqa: E402

RATE = 48000
SPB = RATE // ax25.BAUD
T0 = datetime(2027, 4, 1, 12, 0, 0, tzinfo=timezone.utc)
BEACON = Frame(src="Q0TEST", dest="APZBRG", info=b">same beacon text")
DIGI = Frame(src="Q0TEST", dest="APZBRG", info=b">same beacon text",
             path=(Digi("Q1DIGI", 0, True),))


def schedule(items, rate=RATE):
    """items: (seconds_from_start, frame). Returns samples and expected end samples."""
    spb = rate // ax25.BAUD
    bits, ends = [], []
    for at_s, f in items:
        start_bit = round(at_s * ax25.BAUD)
        if start_bit < len(bits):
            raise ValueError("overlap")
        bits += [1] * (start_bit - len(bits))
        fb = ax25.hdlc_bits(ax25.frame_bytes(f), 30, 3)
        ends.append((len(bits) + len(fb) - 2 * 8) * spb)   # end of first closing flag
        bits += fb
    bits += [1] * 120
    return ax25.afsk1200(bits, rate), ends


class TimedDecodeTests(unittest.TestCase):
    def test_end_positions_within_one_bit(self):
        samples, ends = schedule([(0.1, BEACON), (1.5, DIGI), (4.0, BEACON)])
        timed = decode_samples_timed(samples, RATE)
        self.assertEqual([t.frame for t in timed], [BEACON, DIGI, BEACON])
        for t, e in zip(timed, ends):
            self.assertLessEqual(abs(t.end_sample - e), SPB, (t.end_sample, e))
            self.assertAlmostEqual(t.end_s, t.end_sample / RATE)

    def test_repeated_identical_beacons_are_all_returned(self):
        samples, _ = schedule([(0.1, BEACON), (0.8, BEACON), (1.5, BEACON)])
        self.assertEqual(decode_samples(samples, RATE), [BEACON] * 3)

    def test_wav(self):
        samples, ends = schedule([(0.2, BEACON)])
        with tempfile.TemporaryDirectory() as d:
            p = str(pathlib.Path(d) / "t.wav")
            ax25.write_wav(p, samples, RATE)
            (t,) = decode_wav_timed(p)
        self.assertLessEqual(abs(t.end_sample - ends[0]), SPB)


class CaptureTimedTests(unittest.TestCase):
    def setUp(self):
        self.lb = Logbook()
        ch = ActiveChannel(144_800_000, "FM", "direct", RADIO_PROFILES["uv5r-class-sim"])
        self.cap = PacketCapture(self.lb, ch)

    def test_times_come_from_the_audio(self):
        # beacon, its digipeated copy 2 s later, the same beacon again after 40 s
        low = 9600   # 40 s of audio; the lowest supported rate keeps the test fast
        samples, ends = schedule([(0.1, BEACON), (2.1, DIGI), (40.1, BEACON)], low)
        ids = self.cap.capture_timed(decode_samples_timed(samples, low), T0)
        self.assertEqual(len(ids), 2)
        self.assertEqual(self.cap.stats.duplicates, 1)
        times = sorted(e.start_utc for e in self.lb.entries(Kind.SWL))
        expected = [T0 + timedelta(seconds=ends[0] / low), T0 + timedelta(seconds=ends[2] / low)]
        for got, exp in zip(times, expected):
            self.assertLessEqual(abs((got - exp).total_seconds()), 1.0)   # logbook keeps seconds
        # The logbook keeps whole seconds (truncated). The frames are placed so that
        # they end well inside a second; this guard keeps it that way if the frames
        # change, so the fixed, independently stated expectations below stay valid.
        for e in (ends[0], ends[2]):
            frac = (e / low) % 1
            self.assertTrue(0.2 < frac < 0.8, f"frame end {e / low:.3f} s too close to a second")
        self.assertEqual(times, [datetime(2027, 4, 1, 12, 0, 0, tzinfo=timezone.utc),
                                 datetime(2027, 4, 1, 12, 0, 40, tzinfo=timezone.utc)])

    def test_naive_start_refused(self):
        with self.assertRaises(ValueError):
            self.cap.capture_timed([], datetime(2027, 4, 1, 12))


if __name__ == "__main__":
    unittest.main()
