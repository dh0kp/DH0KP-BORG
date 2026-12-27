# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Locators in the logbook and distance/azimuth only from recorded locators (#31).
Synthetic locators only; none is a station location."""
import io
import json
import pathlib
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
from borg.logbook import Entry, Kind, Logbook, Path, adif  # noqa: E402
from borg.logbook import aggregate  # noqa: E402
from borg.logbook.__main__ import main  # noqa: E402
from borg.logbook.geometry import azimuth_deg, entry_geometry, half_diagonal_km  # noqa: E402

T0 = datetime(2026, 12, 27, 18, 30, 0, tzinfo=timezone.utc)


def swl(**kw):
    base = dict(kind=Kind.SWL, call_raw="Q0TEST", start_utc=T0, rx_mhz=145.5, mode="FM",
                path=Path.DIRECT)
    base.update(kw)
    return Entry(**base)


class ModelTests(unittest.TestCase):
    def test_locators_are_validated_and_normalized(self):
        e = swl(locator="jj01ab", own_locator="JJ00").validated()
        self.assertEqual((e.locator, e.own_locator), ("JJ01AB", "JJ00"))
        for bad in ("JJ0", "JJ00A", "ZZ00", "JJ00aa ", "JJ001122"):
            with self.subTest(bad), self.assertRaises(ValueError):
                swl(locator=bad).validated()

    def test_rx_event_has_no_station_locator(self):
        with self.assertRaises(ValueError):
            Entry(kind=Kind.RX_EVENT, start_utc=T0, rx_mhz=145.5, locator="JJ00").validated()
        Entry(kind=Kind.RX_EVENT, start_utc=T0, rx_mhz=145.5, own_locator="JJ00").validated()


class GeometryTests(unittest.TestCase):
    def test_only_from_both_locators(self):
        self.assertIsNone(entry_geometry(swl().validated()))
        self.assertIsNone(entry_geometry(swl(own_locator="JJ00").validated()))
        self.assertIsNone(entry_geometry(swl(locator="JJ01").validated()))

    def test_distance_azimuth_and_uncertainty(self):
        g = entry_geometry(swl(own_locator="JJ00", locator="JJ01").validated())
        self.assertAlmostEqual(g["distance_km"], 111.2, delta=0.2)     # 1 degree of latitude
        self.assertAlmostEqual(g["azimuth_deg"], 0.0, delta=0.1)       # due north
        self.assertAlmostEqual(g["uncertainty_km"], 2 * half_diagonal_km("JJ00"), delta=0.2)
        self.assertGreater(g["uncertainty_km"], 200)                   # 4-character squares are coarse
        fine = entry_geometry(swl(own_locator="JJ00AA", locator="JJ01AA").validated())
        self.assertLess(fine["uncertainty_km"], 15)                    # 6 characters: about 5 km per square
        self.assertAlmostEqual(azimuth_deg("JJ00", "KJ00"), 90.0, delta=0.5)
        self.assertEqual(g["azimuth_uncertainty_deg"], 180.0)           # neighbours: direction undetermined
        self.assertLess(fine["azimuth_uncertainty_deg"], 6)
        far = entry_geometry(swl(own_locator="JJ00", locator="JJ05").validated())   # d > u
        import math
        self.assertAlmostEqual(far["azimuth_uncertainty_deg"],
                               math.degrees(math.asin(far["uncertainty_km"] / far["distance_km"])), delta=0.2)

    def test_same_square_has_no_azimuth(self):
        g = entry_geometry(swl(own_locator="JJ00", locator="JJ00").validated())
        self.assertEqual(g["distance_km"], 0.0)
        self.assertIsNone(g["azimuth_deg"])
        self.assertIsNone(g["azimuth_uncertainty_deg"])


class AdifTests(unittest.TestCase):
    def test_roundtrip_and_other_lengths_stay_in_extra(self):
        text = adif.export([swl(locator="JJ01AB", own_locator="JJ00").validated()])
        self.assertIn("<GRIDSQUARE:6>JJ01AB", text)
        self.assertIn("<MY_GRIDSQUARE:4>JJ00", text)
        (r,) = adif.parse(text)
        e = adif.record_to_entry(r)
        self.assertEqual((e.locator, e.own_locator), ("JJ01AB", "JJ00"))
        self.assertNotIn("GRIDSQUARE", e.extra)
        (r,) = adif.parse("<CALL:6>Q0TEST <QSO_DATE:8>20261227 <TIME_ON:4>1830 <FREQ:7>145.500 "
                          "<MODE:2>FM <SWL:1>Y <GRIDSQUARE:8>JJ01AB12 <EOR>")
        e = adif.record_to_entry(r)
        self.assertIsNone(e.locator)
        self.assertEqual(e.extra["GRIDSQUARE"], "JJ01AB12")
        self.assertEqual(adif.export([e]).count("<GRIDSQUARE:8>JJ01AB12"), 1)
        for bad in ("SS00", "AB1C", "JJ0 "):                 # malformed: kept, record not rejected
            (r,) = adif.parse(f"<CALL:6>Q0TEST <QSO_DATE:8>20261227 <TIME_ON:4>1830 <FREQ:7>145.500 "
                              f"<MODE:2>FM <SWL:1>Y <GRIDSQUARE:{len(bad)}>{bad} <EOR>")
            e = adif.record_to_entry(r)
            self.assertIsNone(e.locator)
            self.assertEqual(e.extra["GRIDSQUARE"], bad)


class StoreAndPrivacyTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.db = str(pathlib.Path(d.name) / "log.sqlite")

    def test_cli_add_persists_and_aggregate_leaves_locators_out(self):
        with redirect_stdout(io.StringIO()):
            rc = main(["--db", self.db, "add-swl", "--utc", "2026-12-27T18:30:00Z",
                       "--freq-mhz", "145.5", "--mode", "FM", "--call", "Q0TEST",
                       "--locator", "JJ01ab", "--own-locator", "JJ00"])
        self.assertEqual(rc, 0)
        lb = Logbook(self.db)
        self.addCleanup(lb.close)
        (e,) = lb.entries()
        self.assertEqual((e.locator, e.own_locator), ("JJ01AB", "JJ00"))
        dump = json.dumps(aggregate.build(lb.entries(), generated_utc=T0, min_cell=1))
        self.assertNotIn("JJ0", dump)

    def test_bad_locator_is_refused_by_the_cli(self):
        with redirect_stdout(io.StringIO()):
            rc = main(["--db", self.db, "add-swl", "--utc", "2026-12-27T18:30:00Z",
                       "--freq-mhz", "145.5", "--mode", "FM", "--call", "Q0TEST", "--locator", "XYZ"])
        self.assertNotEqual(rc, 0)


if __name__ == "__main__":
    unittest.main()
