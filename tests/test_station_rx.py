# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""FIRST CONTACT RX chain (#30): profiles, path rules, activity detection,
RX capture and the manual logbook CLI. Simulation only; synthetic callsigns."""
import math
import os
import pathlib
import random
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg.audio import Codec, Packet  # noqa: E402
from borg.audio.sim import pcm16  # noqa: E402
from borg.logbook import Kind, Logbook, Path, adif  # noqa: E402
from borg.station import (RADIO_PROFILES, ActiveChannel, ActivityDetector,  # noqa: E402
                          DetectorConfig, PathCategory, ProfileError, Purpose,
                          RepeaterProfile, RxCapture, Status, counts_as_direct_rf,
                          direct_rf_distance_km, load_repeaters, plan)
from borg.station import path as station_path  # noqa: E402
from borg.station.profiles import repeater_from_dict  # noqa: E402
from borg.station.rx import confidence, dbfs, frame_power  # noqa: E402

REPEATERS = ROOT / "contracts" / "station" / "repeaters.v1.json"
T0 = datetime(2026, 12, 27, 18, 30, 0, tzinfo=timezone.utc)
RATE, FRAME = 8000, 160   # 20 ms frames at 8 kHz


def amp_for(level_dbfs):
    """Sine amplitude whose RMS is `level_dbfs`."""
    return 32768 * math.sqrt(2) * 10 ** (level_dbfs / 20)


def tone(level_dbfs, n_frames, freq=1000.0):
    a = amp_for(level_dbfs)
    return [pcm16([round(a * math.sin(2 * math.pi * freq * i / RATE)) for i in range(FRAME)])
            for _ in range(n_frames)]


def silence(n_frames):
    return [bytes(2 * FRAME)] * n_frames


def noise(sigma, n_frames, seed=7):
    rng = random.Random(seed)
    return [pcm16([max(-32768, min(32767, round(rng.gauss(0, sigma)))) for _ in range(FRAME)])
            for _ in range(n_frames)]


def run(frames, cfg=None):
    det = ActivityDetector(RATE, lambda: T0, cfg)
    segs = []
    for f in frames:
        segs += det.feed(f)
    return segs + det.flush()


class ProfileTests(unittest.TestCase):
    def setUp(self):
        self.reps = load_repeaters(REPEATERS)

    def test_db0se_planning_values_and_shift(self):
        self.assertEqual(list(self.reps), ["DB0SE"])
        r = self.reps["DB0SE"]
        self.assertEqual((r.output_hz, r.input_hz, r.shift_hz, r.mode),
                         (438_950_000, 431_350_000, -7_600_000, "FM"))
        self.assertIs(r.status, Status.UNVERIFIED)
        self.assertIsNone(r.tone_access)
        self.assertIsNone(r.verified_on)
        self.assertIsNone(r.verified_by)

    def test_inconsistent_shift_is_rejected(self):
        d = dict(id="Q0RPT", output_hz=438_950_000, input_hz=431_350_000, shift_hz=-7_000_000,
                 mode="FM", status="unverified")
        with self.assertRaises(ProfileError):
            repeater_from_dict(d)
        d["shift_hz"] = 7_600_000   # wrong sign
        with self.assertRaises(ProfileError):
            repeater_from_dict(d)
        d["shift_hz"] = -7_600_000
        self.assertEqual(repeater_from_dict(d).shift_hz, -7_600_000)
        for bad in (dict(output_hz=438.95), dict(input_hz=438_950_000), dict(output_hz=True),
                    dict(mode="XX"), dict(status="verified"), dict(extra_field=1)):
            with self.subTest(bad=bad), self.assertRaises(ProfileError):
                repeater_from_dict({**d, **bad})

    def test_unverified_profile_rx_only(self):
        r = self.reps["DB0SE"]
        p = plan(r, "rx")
        self.assertEqual((p.purpose, p.frequency_hz, p.mode), (Purpose.RX, 438_950_000, "FM"))
        with self.assertRaises(ProfileError):
            plan(r, Purpose.TX)
        with self.assertRaises(ProfileError):
            plan(r, "tx")

    def test_operator_verified_profile_allows_tx_planning_only_as_plan(self):
        r = RepeaterProfile("Q0RPT", 438_950_000, 431_350_000, "FM", tone_access="1750",
                            status="operator-verified", verified_on="2026-12-27",
                            verified_by="Q0OP")
        p = plan(r, "tx")
        self.assertEqual((p.frequency_hz, p.tone_access), (431_350_000, "1750"))

    def test_verification_fields_are_consistent_with_status(self):
        base = ("Q0RPT", 438_950_000, 431_350_000, "FM")
        with self.assertRaises(ProfileError):
            RepeaterProfile(*base, status="operator-verified", verified_on="2026-12-27")
        with self.assertRaises(ProfileError):
            RepeaterProfile(*base, status="operator-verified", verified_by="Q0OP",
                            verified_on="yesterday")
        with self.assertRaises(ProfileError):
            RepeaterProfile(*base, status="unverified", verified_by="Q0OP")

    def test_tone_access_values(self):
        base = ("Q0RPT", 438_950_000, 431_350_000, "FM")
        for ok in (None, "1750", "ctcss:88.5", "ctcss:131.8"):
            self.assertEqual(RepeaterProfile(*base, tone_access=ok).tone_access, ok)
        for bad in ("1750Hz", "ctcss:88", "ctcss:5.0", "ctcss:999.9", "dcs:023", 1750, ""):
            with self.subTest(bad=bad), self.assertRaises(ProfileError):
                RepeaterProfile(*base, tone_access=bad)

    def test_radio_profile_claims_nothing_beyond_issue(self):
        r = RADIO_PROFILES["uv5r-class-sim"]
        self.assertTrue(r.simulated)
        self.assertEqual((r.interface, r.cat, r.frequency_control), ("K1", None, "manual"))


class PathTests(unittest.TestCase):
    def test_mapping_onto_logbook_path(self):
        self.assertEqual(station_path.to_logbook("internet-linked"), Path.NETWORK_LINKED)
        self.assertEqual(station_path.to_logbook(PathCategory.REPEATER), Path.REPEATER)
        self.assertEqual(station_path.to_logbook("direct"), Path.DIRECT)
        for c in PathCategory:
            self.assertIs(station_path.from_logbook(station_path.to_logbook(c)), c)
        self.assertIsNone(station_path.from_logbook(Path.UNKNOWN))
        # The logbook path set is unchanged: no duplicate store, no new value.
        self.assertEqual({p.value for p in Path},
                         {"direct", "repeater", "network-linked", "unknown"})

    def test_only_direct_gives_rf_reach(self):
        self.assertEqual(direct_rf_distance_km("direct", 120), 120.0)
        self.assertEqual(direct_rf_distance_km(Path.DIRECT, 0), 0.0)
        for p in ("internet-linked", PathCategory.INTERNET_LINKED, Path.NETWORK_LINKED,
                  "network-linked", "repeater", Path.REPEATER, Path.UNKNOWN, "unknown"):
            with self.subTest(path=p):
                self.assertIsNone(direct_rf_distance_km(p, 650))
                self.assertFalse(counts_as_direct_rf(p))
        self.assertTrue(counts_as_direct_rf(PathCategory.DIRECT))
        for bad in (-1, float("nan"), float("inf"), "650", True):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                direct_rf_distance_km("direct", bad)


class DetectorTests(unittest.TestCase):
    def test_levels(self):
        self.assertEqual(dbfs(*frame_power(silence(1)[0])), -120.0)
        self.assertAlmostEqual(dbfs(*frame_power(tone(-20, 1)[0])), -20, delta=0.1)
        self.assertAlmostEqual(dbfs(*frame_power(noise(100, 1)[0])),
                               20 * math.log10(100 / 32768), delta=1.0)
        with self.assertRaises(ValueError):
            frame_power(b"\x00\x01\x02")

    def test_silence_gives_nothing(self):
        self.assertEqual(run(silence(200)), [])

    def test_noise_below_threshold_gives_nothing(self):
        self.assertEqual(run(noise(100, 300)), [])   # about -50 dBFS, open at -35

    def test_tone_above_threshold_gives_one_segment(self):
        segs = run(silence(50) + tone(-15, 50) + silence(50))   # tone from 1.0 s to 2.0 s
        self.assertEqual(len(segs), 1)
        s = segs[0]
        self.assertEqual(s.start_utc, T0 + timedelta(seconds=1))
        # End: last tone frame plus the energy window (4 frames = 80 ms) smear.
        self.assertGreaterEqual(s.end_utc, T0 + timedelta(seconds=2))
        self.assertLessEqual(s.end_utc, T0 + timedelta(seconds=2.1))
        self.assertAlmostEqual(s.peak_dbfs, -15, delta=0.2)
        self.assertEqual(s.confidence, 1.0)   # 27 dB above close, span 20 dB

    def test_short_spike_below_min_duration_is_dropped(self):
        self.assertEqual(run(silence(20) + tone(-6, 1) + silence(20)), [])
        self.assertEqual(run(silence(20) + tone(-6, 10) + silence(20)), [])   # 200 ms < 300 ms
        self.assertEqual(len(run(silence(20) + tone(-6, 20) + silence(20))), 1)

    def test_hysteresis_prevents_flutter(self):
        # Level alternates above open (-33) and between close and open (-38).
        frames = silence(10) + [f for _ in range(50) for f in tone(-33, 1) + tone(-38, 1)] \
            + silence(10)
        hyst = DetectorConfig(open_dbfs=-35, close_dbfs=-42, window_frames=1, hang_s=0,
                              min_duration_s=0)
        self.assertEqual(len(run(frames, hyst)), 1)
        # Counter-check: with (almost) no hysteresis the same signal flutters.
        none = DetectorConfig(open_dbfs=-35, close_dbfs=-35.5, window_frames=1, hang_s=0,
                              min_duration_s=0)
        self.assertGreater(len(run(frames, none)), 10)

    def test_hang_time_bridges_short_gaps(self):
        frames = silence(10) + tone(-15, 25) + silence(10) + tone(-15, 25) + silence(30)
        self.assertEqual(len(run(frames)), 1)                                  # hang 0.3 s
        self.assertEqual(len(run(frames, DetectorConfig(hang_s=0.05))), 2)

    def test_confidence_formula(self):
        cfg = DetectorConfig()
        self.assertEqual(confidence(cfg.close_dbfs, cfg), 0.0)
        self.assertEqual(confidence(cfg.close_dbfs + 10, cfg), 0.5)
        self.assertEqual(confidence(cfg.close_dbfs + 40, cfg), 1.0)
        self.assertEqual(confidence(-120, cfg), 0.0)
        seg = run(silence(10) + tone(-32, 50) + silence(30))[0]
        self.assertAlmostEqual(seg.confidence, (seg.mean_dbfs + 42) / 20, places=2)
        self.assertTrue(0 < seg.confidence < 1)

    def test_accepts_audio_packets_and_checks_inputs(self):
        det = ActivityDetector.for_codec(Codec.PCM16_8K, lambda: T0)
        segs = []
        for i, f in enumerate(tone(-15, 30) + silence(30)):
            segs += det.feed(Packet(1, i, i * FRAME, Codec.PCM16_8K, f))
        self.assertEqual(len(segs), 1)
        with self.assertRaises(ValueError):
            det.feed(Packet(1, 0, 0, Codec.PCM16_16K, b"\x00\x00"))
        with self.assertRaises(ValueError):
            ActivityDetector(RATE, lambda: datetime(2026, 12, 27)).feed(silence(1)[0])
        for bad in (dict(close_dbfs=-30), dict(open_dbfs=3), dict(window_frames=0),
                    dict(min_duration_s=-1), dict(open_dbfs=float("nan"))):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                DetectorConfig(**bad)


class CaptureTests(unittest.TestCase):
    def setUp(self):
        self.lb = Logbook()
        self.ch = ActiveChannel.from_repeater(load_repeaters(REPEATERS)["DB0SE"],
                                              RADIO_PROFILES["uv5r-class-sim"])
        self.cap = RxCapture(self.lb, self.ch)

    def tearDown(self):
        self.lb.close()

    def test_writes_only_rx_events_without_call_or_locator(self):
        segs = run(silence(50) + tone(-15, 50) + silence(50) + tone(-25, 60) + silence(50))
        self.assertEqual(len(segs), 2)
        ids = [self.cap.capture(s) for s in segs]
        self.assertTrue(all(ids))
        entries = self.lb.entries()
        self.assertEqual(len(entries), 2)
        for e in entries:
            self.assertIs(e.kind, Kind.RX_EVENT)
            self.assertIsNone(e.call_raw)
            self.assertIsNone(e.call)
            self.assertIsNone(e.own_call)
            self.assertFalse({"GRIDSQUARE", "MY_GRIDSQUARE", "CALL"} & {k.upper() for k in e.extra})
            self.assertIsNone(e.tx_mhz)
            self.assertEqual((e.rx_mhz, e.band, e.mode), (438.95, "70cm", "FM"))
            self.assertEqual((e.path, e.repeater_id), (Path.REPEATER, "DB0SE"))
            self.assertEqual(e.source, "rx-capture-sim")
            self.assertTrue(0 <= e.confidence <= 1)
            self.assertEqual(e.extra["APP_BORG_RADIO_PROFILE"], "uv5r-class-sim")
        for k in (Kind.SWL, Kind.QSO_CANDIDATE, Kind.QSO):
            self.assertEqual(self.lb.entries(k), [])
        self.assertNotIn("<CALL", adif.export(entries).split("<EOH>")[1])   # never exported

    def test_same_segment_is_logged_once(self):
        seg = run(silence(10) + tone(-15, 50) + silence(30))[0]
        first = self.cap.capture(seg)
        self.assertIsNotNone(first)
        self.assertIsNone(self.cap.capture(seg))
        self.assertEqual(len(self.lb.entries()), 1)
        self.assertEqual(self.cap.skipped_duplicates, 1)

    def test_rx_chain_has_no_tx_path(self):
        src = (ROOT / "src" / "borg" / "station" / "rx.py").read_text()
        for word in ("borg.guard", "request_ptt", "authorize", "Purpose.TX", "confirm_qso"):
            self.assertNotIn(word, src)


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "log.sqlite")
        self.env = dict(os.environ, PYTHONPATH=str(ROOT / "src"))

    def tearDown(self):
        self.tmp.cleanup()

    def cli(self, *args):
        return subprocess.run([sys.executable, "-m", "borg.logbook", "--db", self.db, *args],
                              capture_output=True, text=True, env=self.env, cwd=str(ROOT),
                              timeout=30)

    def test_manual_rx_and_swl_list_and_export(self):
        r = self.cli("add-rx", "--utc", "2026-12-27T18:30:00Z", "--freq-mhz", "438.95",
                     "--mode", "fm", "--path", "repeater", "--repeater-id", "DB0SE",
                     "--note", "carrier, no ID")
        self.assertEqual(r.returncode, 0, r.stderr)
        r = self.cli("add-swl", "--utc", "2026-12-27T18:31:00Z", "--freq-mhz", "438.95",
                     "--mode", "FM", "--call", "q0test")
        self.assertEqual(r.returncode, 0, r.stderr)
        r = self.cli("list")
        self.assertEqual(r.returncode, 0, r.stderr)
        rows = [line.split("\t") for line in r.stdout.splitlines()]
        self.assertEqual([(x[1], x[6]) for x in rows], [("rx_event", ""), ("swl", "Q0TEST")])
        self.assertEqual(self.cli("list", "--kind", "swl").stdout.count("\n"), 1)
        out = os.path.join(self.tmp.name, "out.adi")
        r = self.cli("export-adif", "--out", out)
        self.assertEqual(r.returncode, 0, r.stderr)
        text = pathlib.Path(out).read_text()
        self.assertEqual(text.count("<EOR>"), 1)   # the SWL only; RX events are never exported
        self.assertIn("<CALL:6>Q0TEST", text)
        self.assertIn("<SWL:1>Y", text)

    def test_owner_option(self):
        base = ["--utc", "2026-12-27T18:30:00Z", "--freq-mhz", "438.95", "--mode", "FM"]
        self.assertEqual(self.cli("add-swl", *base, "--call", "Q1TEST",
                                  "--owner", "u-trainee-1").returncode, 0)
        self.assertEqual(self.cli("add-swl", "--utc", "2026-12-27T18:40:00Z", "--freq-mhz",
                                  "438.95", "--mode", "FM", "--call", "Q2TEST").returncode, 0)
        rows = [line.split("\t") for line in self.cli("list").stdout.splitlines()]
        self.assertEqual([(x[6], x[10]) for x in rows],
                         [("Q1TEST", "u-trainee-1"), ("Q2TEST", "station")])
        mine = self.cli("list", "--owner", "u-trainee-1").stdout
        self.assertIn("Q1TEST", mine)
        self.assertNotIn("Q2TEST", mine)
        st = self.cli("export-adif", "--owner", "station").stdout
        self.assertIn("Q2TEST", st)
        self.assertNotIn("Q1TEST", st)
        self.assertNotIn("u-trainee-1", self.cli("export-adif").stdout)  # never in ADIF
        r = self.cli("add-swl", *base, "--call", "Q3TEST", "--owner", "alice")
        self.assertEqual(r.returncode, 1)
        self.assertIn("owner_id", r.stderr)

    def test_refusals(self):
        base = ["--utc", "2026-12-27T18:30:00Z", "--freq-mhz", "438.95", "--mode", "FM"]
        r = self.cli("add-rx", *base, "--call", "Q0TEST")
        self.assertEqual(r.returncode, 1)
        self.assertIn("add-swl", r.stderr)
        self.assertEqual(self.cli("add-swl", *base).returncode, 2)          # --call required
        r = self.cli("add-rx", "--utc", "2026-12-27T18:30:00", "--freq-mhz", "438.95",
                     "--mode", "FM")
        self.assertEqual(r.returncode, 1)                                  # naive time
        self.assertEqual(self.cli("add-swl", *base, "--call", "not a call").returncode, 1)
        self.assertEqual(self.cli("add-rx", *base[:2], "--freq-mhz", "-1", "--mode",
                                  "FM").returncode, 1)
        self.assertEqual(self.cli("add-swl", *base, "--call", "Q0TEST").returncode, 0)
        r = self.cli("add-swl", *base, "--call", "Q0TEST")
        self.assertEqual(r.returncode, 1)
        self.assertIn("duplicate", r.stderr)
        self.assertEqual(self.cli("add-swl", *base, "--call", "Q0TEST",
                                  "--allow-duplicate").returncode, 0)
        for cmd in ("confirm-qso", "add-qso"):
            self.assertEqual(self.cli(cmd).returncode, 2)                  # no such command
        self.assertEqual(self.cli("list", "--kind", "qso").stdout, "")


if __name__ == "__main__":
    unittest.main()
