# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Decoded AX.25 frames -> SWL entries (#31, #46). Receive only, never a QSO."""
import pathlib
import sys
import unittest
from datetime import datetime, timedelta, timezone

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg.logbook import Kind, Logbook  # noqa: E402
from borg.logbook.adif import export as export_adif  # noqa: E402
from borg.packet import Digi, Frame, afsk1200, ax25, decode_samples  # noqa: E402
from borg.station import RADIO_PROFILES, ActiveChannel, PacketCapture, PathCategory  # noqa: E402

T0 = datetime(2027, 4, 1, 12, 0, 0, tzinfo=timezone.utc)
SECRET_INFO = b"!5000.00N/00800.00E-private position of a third party"
F_DIRECT = Frame(src="Q0TEST", dest="APZBRG", src_ssid=9, info=SECRET_INFO,
                 path=(Digi("WIDE1", 1), Digi("WIDE2", 1)))
F_DIGI = Frame(src="Q0TEST", dest="APZBRG", src_ssid=9, info=SECRET_INFO,
               path=(Digi("Q1DIGI", 0, True), Digi("WIDE2", 1)))


def channel(path=PathCategory.DIRECT):
    return ActiveChannel(144_800_000, "FM", path, RADIO_PROFILES["uv5r-class-sim"])


class PacketSwlTests(unittest.TestCase):
    def setUp(self):
        self.lb = Logbook()
        self.cap = PacketCapture(self.lb, channel())

    def test_frame_becomes_swl_never_qso(self):
        eid = self.cap.capture(F_DIRECT, T0)
        e = self.lb.get(eid)
        self.assertEqual(e.kind, Kind.SWL)
        self.assertEqual((e.call, e.mode, e.rx_mhz, e.path.value), ("Q0TEST", "PKT", 144.8, "direct"))
        self.assertEqual((e.source, e.confidence), ("packet-decode-sim", 1.0))
        self.assertIsNone(e.operator_confirmed_by)
        self.assertEqual(e.extra["APP_BORG_AX25_SSID"], "9")
        self.assertEqual(e.extra["APP_BORG_AX25_PATH"], "WIDE1-1,WIDE2-1")
        self.assertEqual(self.lb.entries(Kind.QSO), [])
        self.assertEqual(self.lb.entries(Kind.QSO_CANDIDATE), [])

    def test_info_field_is_not_stored_anywhere(self):
        eid = self.cap.capture(F_DIRECT, T0)
        e = self.lb.get(eid)
        blob = repr(e) + repr(self.lb.history(eid))
        for part in (b"5000.00N", b"private position"):
            self.assertNotIn(part.decode(), blob)
        self.assertEqual(e.extra["APP_BORG_AX25_INFO_LEN"], str(len(SECRET_INFO)))
        self.assertIsNone(getattr(e, "locator", None))

    def test_digipeated_frame_uses_repeater_path(self):
        e = self.lb.get(self.cap.capture(F_DIGI, T0))
        self.assertEqual((e.path.value, e.repeater_id), ("repeater", "Q1DIGI"))
        self.assertEqual(e.extra["APP_BORG_AX25_PATH"], "Q1DIGI*,WIDE2-1")

    def test_digipeated_copy_within_window_logged_once(self):
        self.assertIsNotNone(self.cap.capture(F_DIRECT, T0))
        self.assertIsNone(self.cap.capture(F_DIGI, T0 + timedelta(seconds=2)))
        self.assertEqual(self.cap.stats.duplicates, 1)
        self.assertIsNotNone(self.cap.capture(F_DIRECT, T0 + timedelta(seconds=31)))
        self.assertEqual(len(self.lb.entries(Kind.SWL)), 2)

    def test_different_content_is_not_a_duplicate(self):
        other = Frame(src="Q0TEST", dest="APZBRG", src_ssid=9, info=b">status")
        self.cap.capture(F_DIRECT, T0)
        self.assertIsNotNone(self.cap.capture(other, T0 + timedelta(seconds=1)))

    def test_rerun_is_idempotent(self):
        self.cap.capture(F_DIRECT, T0)
        again = PacketCapture(self.lb, channel())
        self.assertIsNone(again.capture(F_DIRECT, T0))
        self.assertEqual(again.stats.already_logged, 1)
        self.assertEqual(len(self.lb.entries()), 1)

    def test_non_callsign_source_not_logged(self):
        for src in ("WX", "APRS", "BEACON"):
            self.assertIsNone(self.cap.capture(Frame(src=src, dest="APZBRG", info=b"x"), T0))
        self.assertEqual(self.cap.stats.non_callsign, 3)
        self.assertEqual(self.lb.entries(), [])

    def test_checks(self):
        with self.assertRaises(ValueError):
            self.cap.capture(F_DIRECT, datetime(2027, 4, 1, 12))
        with self.assertRaises(ValueError):
            PacketCapture(self.lb, channel(), window_s=0)
        self.assertEqual(self.cap.source, "packet-decode-sim")   # simulated radio profile

    def test_audio_to_logbook_end_to_end(self):
        bits = []
        for f in (F_DIRECT, F_DIGI):
            bits += ax25.hdlc_bits(ax25.frame_bytes(f), 30, 3) + [1] * 60
        frames = decode_samples(afsk1200(bits), 48000)
        self.assertEqual(frames, [F_DIRECT, F_DIGI])
        ids = [self.cap.capture(f, T0 + timedelta(seconds=i)) for i, f in enumerate(frames)]
        self.assertEqual(sum(i is not None for i in ids), 1)   # digi copy deduplicated

    def test_id_does_not_depend_on_info(self):
        # The stored id must not let anyone confirm a guessed info content.
        other = Frame(src="Q0TEST", dest="APZBRG", src_ssid=9, info=b">something else")
        self.assertEqual(self.cap.entry_for(F_DIRECT, T0).id, self.cap.entry_for(other, T0).id)
        self.assertNotEqual(self.cap.entry_for(F_DIRECT, T0).id,
                            self.cap.entry_for(F_DIRECT, T0 + timedelta(seconds=1)).id)

    def test_linked_channel_keeps_its_path(self):
        for cat, expected in ((PathCategory.INTERNET_LINKED, "network-linked"),
                              (PathCategory.REPEATER, "repeater")):
            with self.subTest(channel=cat):
                ch = ActiveChannel(438_000_000, "FM", cat, RADIO_PROFILES["uv5r-class-sim"],
                                   repeater_id="Q2RPT" if cat is PathCategory.REPEATER else None)
                e = PacketCapture(Logbook(), ch).entry_for(F_DIGI, T0)
                self.assertEqual(e.path.value, expected)
                self.assertEqual(e.repeater_id, ch.repeater_id)
                self.assertEqual(e.extra["APP_BORG_AX25_PATH"], "Q1DIGI*,WIDE2-1")

    def test_unreplaced_alias_is_not_a_repeater_id(self):
        for alias in (Digi("WIDE1", 0, True), Digi("WIDE2", 1, True), Digi("RELAY", 0, True),
                      Digi("TRACE3", 2, True)):
            with self.subTest(alias=alias.label()):
                f = Frame(src="Q0TEST", dest="APZBRG", info=b"x", path=(alias,))
                e = self.cap.entry_for(f, T0)
                self.assertEqual((e.path.value, e.repeater_id), ("repeater", None))

    def test_path_label_marks_only_last_repeated(self):
        f = Frame(src="Q0TEST", dest="APZBRG", info=b"x",
                  path=(Digi("Q1DIGI", 0, True), Digi("Q2DIGI", 0, True), Digi("WIDE2", 1)))
        e = self.cap.entry_for(f, T0)
        self.assertEqual(e.extra["APP_BORG_AX25_PATH"], "Q1DIGI,Q2DIGI*,WIDE2-1")
        self.assertEqual(e.extra["APP_BORG_AX25_PATH"], f.tnc2().split(">", 1)[1].split(":")[0]
                         .split(",", 1)[1])
        self.assertEqual(e.repeater_id, "Q2DIGI")

    def test_channel_path_given_as_string_is_normalised(self):
        # Review of #73: a plain "direct" must not bypass the DIRECT check.
        ch = ActiveChannel(144_800_000, "FM", "direct", RADIO_PROFILES["uv5r-class-sim"])
        self.assertIs(ch.path, PathCategory.DIRECT)
        e = PacketCapture(Logbook(), ch).entry_for(F_DIGI, T0)
        self.assertEqual((e.path.value, e.repeater_id), ("repeater", "Q1DIGI"))
        for bad in ("Direct RF", "simplex", None):
            with self.subTest(path=bad), self.assertRaises(ValueError):
                ActiveChannel(144_800_000, "FM", bad, RADIO_PROFILES["uv5r-class-sim"])
        for bad_hz in (0, -1, 144.8, True):
            with self.subTest(rx_hz=bad_hz), self.assertRaises(ValueError):
                ActiveChannel(bad_hz, "FM", "direct", RADIO_PROFILES["uv5r-class-sim"])
        with self.assertRaises(ValueError):
            ActiveChannel(144_800_000, "FM", "direct", "uv5r-class-sim")

    def test_adif_export_has_no_info_and_no_qso(self):
        e = self.lb.get(self.cap.capture(F_DIRECT, T0))
        adif = export_adif([e])
        self.assertNotIn("5000.00N", adif)
        self.assertIn("<CALL:6>Q0TEST", adif)
        self.assertIn("<MODE:3>PKT", adif)


if __name__ == "__main__":
    unittest.main()
