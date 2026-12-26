# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Contest engine (#18), shadow mode. Synthetic data only: Q-prefix callsigns
(Q1TEST...), no real stations. Expected distances are derived from the
spherical formula itself, not taken from external sources."""
import math
import pathlib
import sys
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
from borg import release_gates  # noqa: E402
from borg.contest import (LocatorError, Status, SubmissionRefused, distance_km, edi_filename,  # noqa: E402
                          evaluate, export_edi, get_profile, metrics, to_latlon, validate_locator)
from borg.contest.edi import SHADOW_MARK  # noqa: E402
from borg.logbook import Entry, Kind, Path, adif  # noqa: E402

T0 = datetime(2027, 9, 4, 14, 0, 0, tzinfo=timezone.utc)
OWN, OWN_LOC = "Q1TEST", "JO31AA"
IARU = get_profile("iaru-r1-vhf-2m")
RELAY = get_profile("repeater-fm")
R = IARU.earth_radius_km


def contact(n, call, loc, minutes=0, **kw):
    base = dict(kind=Kind.QSO_CANDIDATE, call_raw=call, own_call=OWN,
                start_utc=T0 + timedelta(minutes=minutes), tx_mhz=144.300, rx_mhz=144.300,
                mode="SSB", rst_sent="59", rst_rcvd="57", path=Path.DIRECT, source="manual",
                extra={"STX": str(n), "SRX": str(10 + n), "GRIDSQUARE": loc})
    extra = kw.pop("extra", None)
    base.update(kw)
    if extra is not None:
        base["extra"] = extra
    return Entry(**base)


def confirmed(e):
    return replace(e, kind=Kind.QSO, operator_confirmed_by="operator",
                   operator_confirmed_at=e.start_utc + timedelta(minutes=5))


def gate(open_):
    return lambda mode, purpose: release_gates.Decision(open_, "test double")


class LocatorTests(unittest.TestCase):
    def test_validation(self):
        self.assertEqual(validate_locator("jo31ab"), "JO31AB")
        self.assertEqual(validate_locator("JO31"), "JO31")
        for bad in ("", "JO3", "JO31A", "JO31ABC", "SA00", "JS00", "JO31AY", "J031",
                    " JO31", "JO31 ", None, 31, "JO31aa00"):
            with self.subTest(bad=bad), self.assertRaises(LocatorError):
                validate_locator(bad)

    def test_centre(self):
        # JO: lon -180+9*20=0, lat -90+14*10=50; square 31: +6 deg lon, +1 deg lat; centre +1/+0.5
        self.assertEqual(to_latlon("JO31"), (51.5, 7.0))
        lat, lon = to_latlon("JO31AA")
        self.assertAlmostEqual(lat, 51 + 1 / 48)
        self.assertAlmostEqual(lon, 6 + 1 / 24)
        self.assertEqual(to_latlon("AA00"), (-89.5, -179.0))
        self.assertEqual(to_latlon("RR99XX"), (90 - 1 / 48, 180 - 1 / 24))

    def test_known_distances(self):
        # Same meridian, 1 deg latitude apart: arc = R * pi/180.
        self.assertAlmostEqual(distance_km("JO31", "JO32", R), R * math.pi / 180, places=6)
        # Same parallel (51.5 deg), 2 deg apart: d = 2R asin(cos(lat) sin(1 deg)).
        exp = 2 * R * math.asin(math.cos(math.radians(51.5)) * math.sin(math.radians(1)))
        self.assertAlmostEqual(distance_km("JO31", "JO41", R), exp, places=6)
        self.assertTrue(138 < exp < 139)
        # Subsquares 1/24 deg latitude apart.
        self.assertAlmostEqual(distance_km("JO31AA", "JO31AB", R), R * math.pi / 180 / 24, places=6)
        # AA00 centre (-89.5, -179) and JR09 centre (89.5, 1) are antipodal: half circumference.
        self.assertAlmostEqual(distance_km("AA00", "JR09", R), math.pi * R, places=6)

    def test_symmetry_and_zero(self):
        for a, b in (("JO31AA", "JN58TD"), ("IO91", "KP20"), ("JO31", "JO31AA")):
            self.assertAlmostEqual(distance_km(a, b, R), distance_km(b, a, R), places=9)
        self.assertEqual(distance_km("JO31AA", "jo31aa", R), 0.0)
        with self.assertRaises(LocatorError):
            distance_km("JO31", "XX00")
        with self.assertRaises(ValueError):
            distance_km("JO31", "JO32", 0)

    def test_points_rounding(self):
        self.assertEqual(IARU.points_for(0.0), 1)       # floor + 1 (profile assumption)
        self.assertEqual(IARU.points_for(111.2), 112)
        self.assertEqual(RELAY.points_for(500.0), 0)


class SimulationTests(unittest.TestCase):
    def setUp(self):
        self.log = [
            contact(1, "Q1ALFA", "JO32AA", 0),                     # valid
            contact(2, "Q2BRAVO", "JO41AA", 3, mode="CW", rst_sent="599", rst_rcvd="579"),
            contact(3, "q1alfa", "JO32AA", 6),                     # dupe (same call, band)
            contact(4, "Q3CHARLY", "JO31AA", 9),                   # same locator: 0 km
            contact(5, "Q4DELTA", None, 12),                       # locator missing
            contact(6, "Q5ECHO", "JO33AA", 15, path=Path.REPEATER, repeater_id="RPT-SIM",
                    tx_mhz=145.6, rx_mhz=145.0, mode="FM"),
            contact(7, "Q6FOX", "JO30AA", 18, tx_mhz=432.2, rx_mhz=432.2),  # 70 cm
            Entry(kind=Kind.SWL, call_raw="Q7GOLF", start_utc=T0, rx_mhz=144.3),
        ]
        self.res = evaluate(self.log, IARU, own_locator=OWN_LOC)
        self.by = {c.entry.extra.get("STX"): c for c in self.res.contacts}

    def test_statuses(self):
        st = {k: c.status for k, c in self.by.items() if k}
        self.assertEqual(st, {"1": Status.VALID, "2": Status.VALID, "3": Status.DUPE,
                              "4": Status.VALID, "5": Status.INCOMPLETE, "6": Status.REPEATER,
                              "7": Status.OUT_OF_PROFILE})
        swl = [c for c in self.res.contacts if c.entry.kind is Kind.SWL]
        self.assertEqual(swl[0].status, Status.NOT_A_CONTACT)
        self.assertTrue(self.res.hypothetical)

    def test_points_and_totals(self):
        km1 = distance_km(OWN_LOC, "JO32AA", R)
        km2 = distance_km(OWN_LOC, "JO41AA", R)
        self.assertEqual(self.by["1"].points, math.floor(km1) + 1)
        self.assertEqual(self.by["2"].points, math.floor(km2) + 1)
        self.assertEqual(self.by["4"].points, 1)
        self.assertEqual(self.by["4"].distance_km, 0.0)
        self.assertEqual(self.res.total_points, math.floor(km1) + math.floor(km2) + 3)
        self.assertEqual(self.res.qso_count, 3)
        self.assertEqual(self.res.dupes, 1)
        self.assertEqual(self.res.odx.entry.call, "Q2BRAVO")

    def test_dupe_logged_zero_points(self):
        d = self.by["3"]
        self.assertEqual((d.status, d.points), (Status.DUPE, 0))
        self.assertIn(d, self.res.contacts)
        # same call on another band is not a dupe (but out of this 2 m profile)
        res = evaluate([contact(1, "Q1ALFA", "JO32AA"), contact(2, "Q1ALFA", "JO32AA", 1)], IARU, OWN_LOC)
        self.assertEqual([c.status for c in res.contacts], [Status.VALID, Status.DUPE])

    def test_dupe_follows_time_order(self):
        late, early = contact(1, "Q1ALFA", "JO32AA", 10), contact(2, "Q1ALFA", "JO32AA", 0)
        res = evaluate([late, early], IARU, OWN_LOC)
        self.assertEqual(res.contacts[0].entry.extra["STX"], "2")
        self.assertEqual(res.contacts[0].status, Status.VALID)
        self.assertEqual(res.contacts[1].status, Status.DUPE)

    def test_incomplete_never_counts_not_a_dupe_blocker(self):
        res = evaluate([contact(1, "Q1ALFA", "JO32AA", 0, rst_rcvd=None),
                        contact(2, "Q1ALFA", "JO32AA", 1)], IARU, OWN_LOC)
        self.assertEqual([c.status for c in res.contacts], [Status.INCOMPLETE, Status.VALID])

    def test_repeater_zero_points(self):
        self.assertEqual(self.by["6"].points, 0)
        for kw in ({"path": Path.NETWORK_LINKED}, {"repeater_id": "RPT-SIM"}):
            res = evaluate([contact(1, "Q1ALFA", "JO32AA", **kw)], IARU, OWN_LOC)
            self.assertEqual((res.contacts[0].status, res.total_points), (Status.REPEATER, 0))
        res = evaluate([contact(1, "Q1ALFA", "JO32AA", mode="FM")], RELAY, OWN_LOC)
        self.assertEqual((res.contacts[0].status, res.total_points), (Status.NOT_SCORED, 0))

    def test_field_validation(self):
        cases = {
            "own_call": dict(own_call=None),
            "rst_sent": dict(rst_sent=None),
            "rst_rcvd": dict(rst_rcvd="5"),
            "cw rst": dict(mode="CW"),                       # 59 is not a CW RST
            "stx": dict(extra={"SRX": "1", "GRIDSQUARE": "JO32AA"}),
            "srx": dict(extra={"STX": "1", "SRX": "0", "GRIDSQUARE": "JO32AA"}),
            "loc short": dict(extra={"STX": "1", "SRX": "2", "GRIDSQUARE": "JO32"}),
            "loc bad": dict(extra={"STX": "1", "SRX": "2", "GRIDSQUARE": "JO32ZZ"}),
        }
        for name, kw in cases.items():
            with self.subTest(name):
                res = evaluate([contact(1, "Q1ALFA", "JO32AA", **kw)], IARU, OWN_LOC)
                self.assertEqual(res.contacts[0].status, Status.INCOMPLETE)
                self.assertEqual(res.total_points, 0)
                self.assertTrue(res.contacts[0].problems)
        # no own locator anywhere: incomplete, never a default
        res = evaluate([contact(1, "Q1ALFA", "JO32AA")], IARU)
        self.assertEqual(res.contacts[0].status, Status.INCOMPLETE)
        with self.assertRaises(LocatorError):
            evaluate([], IARU, own_locator="JO3")
        with self.assertRaises(TypeError):
            evaluate([{"call": "Q1ALFA"}], IARU, OWN_LOC)
        bad = contact(1, "Q1ALFA", "JO32AA", end_utc=T0 - timedelta(minutes=1))
        self.assertEqual(evaluate([bad], IARU, OWN_LOC).contacts[0].status, Status.INVALID)

    def test_period(self):
        res = evaluate(self.log[:2], IARU, OWN_LOC, period=(T0 + timedelta(minutes=1), T0 + timedelta(hours=24)))
        self.assertEqual([c.status for c in res.contacts], [Status.OUT_OF_PROFILE, Status.VALID])

    def test_metrics_missing_data_none(self):
        m = metrics(evaluate([], IARU, OWN_LOC))
        for k in ("detection_rate", "mean_qso_duration_s", "reaction_time_s", "error_rate",
                  "odx_km", "mean_distance_km"):
            self.assertIsNone(m[k], k)
        m = metrics(self.res)
        self.assertIsNone(m["detection_rate"])
        self.assertIsNone(m["mean_qso_duration_s"])   # no end_utc logged
        self.assertIsNone(m["reaction_time_s"])
        self.assertAlmostEqual(m["error_rate"], 1 / 7)
        self.assertAlmostEqual(m["odx_km"], distance_km(OWN_LOC, "JO41AA", R))

    def test_metrics_from_data(self):
        log = [contact(1, "Q1ALFA", "JO32AA", end_utc=T0 + timedelta(seconds=90)),
               contact(2, "Q2BRAVO", "JO41AA", 5)]
        m = metrics(evaluate(log, IARU, OWN_LOC), reference_calls=["Q1ALFA", "Q2BRAVO", "Q9ZULU", "q1alfa"],
                    reaction_times_s=[1.0, 3.0])
        self.assertAlmostEqual(m["detection_rate"], 2 / 3)
        self.assertEqual((m["mean_qso_duration_s"], m["durations_known"]), (90.0, 1))
        self.assertEqual(m["reaction_time_s"], 2.0)
        self.assertEqual(m["error_rate"], 0.0)
        with self.assertRaises(ValueError):
            metrics(evaluate(log, IARU, OWN_LOC), reaction_times_s=[float("nan")])


class EdiTests(unittest.TestCase):
    def setUp(self):
        self.cands = [contact(1, "Q1ALFA", "JO32AA"), contact(2, "Q2BRAVO", "JO41AA", 3),
                      contact(3, "Q1ALFA", "JO32AA", 6)]
        self.hdr = {"PCall": OWN, "PSect": "SINGLE"}

    def test_shadow_marked(self):
        res = evaluate(self.cands, IARU, OWN_LOC)
        edi = export_edi(res, IARU, self.hdr)
        lines = edi.split("\r\n")
        self.assertEqual(lines[0], "[REG1TEST;1]")
        self.assertTrue(lines[1].startswith(f"TName={SHADOW_MARK}"))
        self.assertIn(SHADOW_MARK, edi[edi.index("[Remarks]"):])
        self.assertIn("PBand=144 MHz", lines)
        self.assertIn(f"PWWLo={OWN_LOC}", lines)
        self.assertIn("[QSORecords;3]", lines)
        recs = lines[lines.index("[QSORecords;3]") + 1:-1]
        self.assertEqual(recs[0].split(";")[:4], ["270904", "1400", "Q1ALFA", "1"])
        self.assertEqual(len(recs[0].split(";")), 15)
        self.assertEqual(recs[2].split(";")[-1], "D")
        self.assertEqual(recs[2].split(";")[10], "0")
        self.assertTrue(edi_filename(res).startswith(SHADOW_MARK))
        self.assertFalse(edi_filename(res, "submission").startswith(SHADOW_MARK))

    def test_submission_refused_with_default_register(self):
        res = evaluate([confirmed(e) for e in self.cands], IARU, OWN_LOC)
        for mode in release_gates.MODES:
            with self.subTest(mode=mode), self.assertRaises(SubmissionRefused):
                export_edi(res, IARU, self.hdr, mode="submission", operating_mode=mode)
        with self.assertRaises(SubmissionRefused):
            export_edi(res, IARU, self.hdr, mode="submission")  # no operating mode

    def test_submission_refused_for_candidates_even_with_open_gate(self):
        res = evaluate(self.cands, IARU, OWN_LOC)
        with self.assertRaisesRegex(SubmissionRefused, "not an operator-confirmed"):
            export_edi(res, IARU, self.hdr, mode="submission", operating_mode="manual-attended",
                       gate_check=gate(True))
        mixed = evaluate([confirmed(self.cands[0]), self.cands[1]], IARU, OWN_LOC)
        with self.assertRaises(SubmissionRefused):
            export_edi(mixed, IARU, self.hdr, mode="submission", operating_mode="manual-attended",
                       gate_check=gate(True))

    def test_submission_refused_for_simulated_or_incomplete(self):
        sim = confirmed(replace(self.cands[0], source="qso-engine-sim"))
        for res in (evaluate([sim], IARU, OWN_LOC),
                    evaluate([confirmed(contact(1, "Q1ALFA", None))], IARU, OWN_LOC),
                    evaluate([confirmed(self.cands[0])], RELAY, OWN_LOC)):
            with self.assertRaises(SubmissionRefused):
                export_edi(res, get_profile(res.profile_id), self.hdr, mode="submission",
                           operating_mode="manual-attended", gate_check=gate(True))

    def test_submission_gate_error_or_odd_decision_closed(self):
        res = evaluate([confirmed(e) for e in self.cands], IARU, OWN_LOC)

        def boom(m, p):
            raise RuntimeError("x")
        for g in (boom, lambda m, p: True, gate(False)):
            with self.assertRaises(SubmissionRefused):
                export_edi(res, IARU, self.hdr, mode="submission", operating_mode="manual-attended",
                           gate_check=g)

    def test_submission_with_open_gate_and_confirmed(self):
        seen = []

        def g(mode, purpose):
            seen.append((mode, purpose))
            return release_gates.Decision(True, "test double")
        res = evaluate([confirmed(e) for e in self.cands], IARU, OWN_LOC)
        edi = export_edi(res, IARU, self.hdr, mode="submission", operating_mode="manual-attended",
                         gate_check=g)
        self.assertEqual(seen, [("manual-attended", "contest-scoring")])
        self.assertNotIn(SHADOW_MARK, edi)
        self.assertNotIn("HYPOTHETICAL", edi)
        self.assertIn("[QSORecords;3]", edi)

    def test_field_injection_rejected(self):
        res = evaluate(self.cands, IARU, OWN_LOC)
        with self.assertRaises(ValueError):
            export_edi(res, IARU, {"PCall": "Q1TEST\r\n[QSORecords;0]"})
        with self.assertRaises(ValueError):
            export_edi(res, IARU, {"TName": "x"})
        with self.assertRaises(ValueError):
            export_edi(res, RELAY, self.hdr)


class AdifTests(unittest.TestCase):
    def test_existing_adif_exporter_carries_contest_fields(self):
        q = confirmed(contact(1, "Q1ALFA", "JO32AA", extra={"STX": "1", "SRX": "11", "GRIDSQUARE": "JO32AA",
                                                           "MY_GRIDSQUARE": OWN_LOC}))
        text = adif.export([q, contact(2, "Q2BRAVO", "JO41AA")])
        self.assertIn("<STX:1>1", text)
        self.assertIn("<SRX:2>11", text)
        self.assertIn("<GRIDSQUARE:6>JO32AA", text)
        self.assertNotIn("Q2BRAVO", text)   # candidates never leave the log


if __name__ == "__main__":
    unittest.main()
