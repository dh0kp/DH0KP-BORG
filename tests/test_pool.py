# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Hardware pool register (#144)."""
import copy
import io
import json
import pathlib
import sys
import unittest
from contextlib import redirect_stdout

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tools"))
from borg.pool import validate  # noqa: E402
import check_pool  # noqa: E402

POOL = json.loads((ROOT / "hardware/pool.json").read_text())


def lot(doc, lid):
    return next(x for x in doc["lots"] if x["id"] == lid)


class RegisterTests(unittest.TestCase):
    def test_repo_register_is_valid(self):
        self.assertEqual(validate(POOL), [])

    def test_existing_claims_are_kept(self):
        esp = lot(POOL, "ESP32-CLASSIC-4M-UFL")
        self.assertEqual(sorted(c["by"] for c in esp["claims"]),          # #23 returned it, CE #779 got it
                         ["dh0kp/JAR-JAR#15", "dh0kp/churchedge#779"])
        for x in POOL["lots"]:
            if x["source"].startswith("#144 B"):       # ordered only: nothing usable, no firm claim
                if x["quantity"] == "unknown":           # piece count pending receipt: no counts at all
                    self.assertEqual(x["states"], {}, x["id"])
                    self.assertIn("ordered", x["notes"], x["id"])
                else:                                    # nothing qualified or usable yet
                    self.assertLessEqual(set(x["states"]), {"ordered", "arrived-unverified"}, x["id"])
                self.assertTrue(all(c["provisional"] for c in x.get("claims", [])), x["id"])
        # Binding operator reservation 2026-12-28 (#144): one board ChurchEdge, one BORG #191;
        # both provisional until electrical QA, no free unit.
        self.assertEqual([(c["by"], c["quantity"], c["provisional"]) for c in lot(POOL, "ADC-AD7606")["claims"]],
                         [("dh0kp/churchedge#13", 1, True), ("dh0kp/DH0KP-BORG#191", 1, True)])
        # Receipt 2026-12-28 (#144): two boards arrived unverified; a possible third is only a note.
        adc = lot(POOL, "ADC-AD7606")
        self.assertEqual((adc["quantity"], adc["states"]), (2, {"arrived-unverified": 2}))
        self.assertIn("recount", adc["notes"])
        self.assertTrue(adc["claims"][0]["provisional"])
        # Operator order 2026-12-28 (#144): one S3 + one DAC as kit CE775-KIT-1, provisional;
        # the ADC claim of CE #13 is shared, not doubled; second S3 and ADC unclaimed.
        for lid in ("MCU-S3-N16R8", "DAC-PCM5102"):
            cl = lot(POOL, lid)["claims"]
            self.assertEqual((cl[0]["by"], cl[0]["quantity"], cl[0]["provisional"], cl[0]["until"]),
                             ("dh0kp/churchedge#775", 1, True, "2027-01-22"), lid)
            self.assertIn("CE775-KIT-1", cl[0]["notes"])
        self.assertEqual(len(lot(POOL, "DAC-PCM5102")["claims"]), 1)
        # Receipt 2026-12-28 (#144): both S3 arrived unverified; one in the ChurchEdge lab prototype.
        s3 = lot(POOL, "MCU-S3-N16R8")
        self.assertEqual((s3["quantity"], s3["states"]), (2, {"arrived-unverified": 2}))
        self.assertIn("lab prototype", s3["claims"][0]["notes"])
        # Cutover 2026-12-28 (#23): the second S3 is BORG-01, provisional.
        self.assertEqual([(c["by"], c["quantity"], c["provisional"]) for c in s3["claims"]],
                         [("dh0kp/churchedge#775", 1, True), ("dh0kp/DH0KP-BORG#23", 1, True)])
        self.assertEqual(s3["assets"], ["BORG-01"])
        # 2026-12-28 (#144): the former BORG-01 classic board went back to the pool, then to
        # ChurchEdge #779 with its breakout; no #23 claim and no rollback reservation remain.
        classic = lot(POOL, "ESP32-CLASSIC-4M-UFL")
        self.assertEqual([c["by"] for c in classic["claims"]], ["dh0kp/JAR-JAR#15", "dh0kp/churchedge#779"])
        self.assertEqual(classic["states"], {"in-use": 2})
        self.assertNotIn("assets", classic)
        self.assertEqual([c["by"] for c in lot(POOL, "BREAKOUT-CLASSIC")["claims"]], ["dh0kp/churchedge#779"])
        # Delivery 2026-12-28 (#144): nRF52840 unclaimed (reservation released), one CC1101 for #779.
        nrf, cc = lot(POOL, "MCU-NRF52840-PROMICRO"), lot(POOL, "RF-CC1101-E07")
        self.assertEqual((nrf["quantity"], nrf["states"], nrf.get("claims", [])), (3, {"arrived-unverified": 3}, []))
        self.assertEqual((cc["quantity"], cc["states"]), (3, {"in-use": 1, "arrived-unverified": 2}))
        self.assertEqual([(c["by"], c["quantity"]) for c in cc["claims"]], [("dh0kp/churchedge#779", 1)])
        self.assertFalse(any("#23" in c["by"] for x in POOL["lots"] for c in x.get("claims", [])
                             if x["id"] in ("ESP32-CLASSIC-4M-UFL", "BREAKOUT-CLASSIC")))

    def test_tool_never_reports_free_units_of_unknown_stock(self):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(check_pool.main([str(ROOT / "hardware/pool.json")]), 0)
        line = next(x for x in out.getvalue().splitlines() if x.startswith("HELTEC-S3-V3V4"))
        self.assertIn("free=?", line)
        scope = next(x for x in out.getvalue().splitlines() if x.startswith("LAB-SCOPE-CO601"))
        self.assertIn("free=0", scope)                 # arrived but not qualified (#127)
        self.assertIn("arrived-unverified=1", scope)


    def test_arrived_adapter_set_is_not_yet_available(self):
        # Operator statement 2026-12-29 (#144): announced; arrival confirmed 2027-01-02 ("alles da"),
        # not counted or checked yet, so it is still not free.
        ids = [x["id"] for x in POOL["lots"]]
        self.assertEqual(ids.count("RF-ADAPTER-SET-SMA-20"), 1)
        s = lot(POOL, "RF-ADAPTER-SET-SMA-20")
        self.assertEqual((s["quantity"], s["states"]), (1, {"arrived-unverified": 1}))
        self.assertEqual(s.get("claims", []), [])     # no automatic reservation
        out = io.StringIO()
        with redirect_stdout(out):
            check_pool.main([str(ROOT / "hardware/pool.json")])
        line = next(x for x in out.getvalue().splitlines() if x.startswith("RF-ADAPTER-SET-SMA-20"))
        self.assertIn("free=0", line)
        self.assertIn("F adapters", s["notes"])
        self.assertIn("75 ohm", s["notes"])
        self.assertIn("never treat them as 50 ohm measurement adapters", s["notes"])
        self.assertIn("unverified", s["notes"])


class RuleTests(unittest.TestCase):
    def broken(self, change):
        d = copy.deepcopy(POOL)
        change(d)
        return validate(d)

    def test_counts_must_add_up(self):
        self.assertTrue(self.broken(lambda d: lot(d, "ADC-AD7606")["states"].update(ordered=1)))
        self.assertTrue(self.broken(lambda d: lot(d, "ADC-AD7606")["states"].update(stolen=1)))
        self.assertTrue(self.broken(lambda d: lot(d, "ADC-AD7606").update(quantity=-1)))

    def test_claims(self):
        def overclaim(d):
            lot(d, "ESP32-CLASSIC-4M-UFL")["claims"].append(
                {"by": "dh0kp/ChurchEdge#13", "quantity": 1, "provisional": False})
        self.assertTrue(self.broken(overclaim))          # both boards already held

        def firm_on_ordered(d):
            lot(d, "MCU-S3-N16R8")["claims"] = [{"by": "dh0kp/ChurchEdge#13", "quantity": 1,
                                                 "provisional": False}]
        self.assertTrue(self.broken(firm_on_ordered))

        def provisional_on_ordered(d):
            lot(d, "MCU-S3-N16R8")["claims"] = [{"by": "dh0kp/ChurchEdge#13", "quantity": 1,
                                                 "provisional": True}]
        self.assertEqual(self.broken(provisional_on_ordered), [])

        def overbook_ordered(d):                         # two S3, three candidates (#144 D)
            lot(d, "MCU-S3-N16R8")["claims"] = [
                {"by": f"dh0kp/{r}", "quantity": 1, "provisional": True}
                for r in ("churchedge#13", "DH0KP-BORG#22", "JAR-JAR#2")]
        self.assertTrue(self.broken(overbook_ordered))

        def partly_arrived(d):                           # 1 arrived, 1 still ordered
            x = lot(d, "MCU-S3-N16R8")
            x["states"] = {"arrived-unverified": 1, "ordered": 1}
            x["claims"] = [{"by": "dh0kp/churchedge#13", "quantity": 1, "provisional": True}]
        self.assertEqual(self.broken(partly_arrived), [])

        def arrived_keeps_provisional(d):                # delivery before QA (#146)
            lot(d, "ADC-AD7606")["states"] = {"arrived-unverified": 2}
        self.assertEqual(self.broken(arrived_keeps_provisional), [])

        def qualified_but_provisional(d):                # after QA the claim must become firm
            lot(d, "ADC-AD7606")["states"] = {"qualified": 2}
        self.assertTrue(self.broken(qualified_but_provisional))

        def held_without_holder(d):
            lot(d, "LAB-SCOPE-CO601")["states"] = {"in-use": 1}
        self.assertTrue(self.broken(held_without_holder))
        self.assertTrue(self.broken(lambda d: lot(d, "ESP32-CLASSIC-4M-UFL")["claims"][0]
                                    .update(by="BORG 23")))

    def test_no_private_identifiers(self):
        for text in ("MAC 24:6f:28:aa:bb:cc", "at 192.168.1.20", "on /dev/ttyUSB0",
                     "Serial number: 12345", "S/N: X1", "10.0.0.1"):
            with self.subTest(text):
                self.assertTrue(self.broken(lambda d: lot(d, "LAB-GRAB").update(notes=text)))
        self.assertEqual(self.broken(lambda d: lot(d, "LAB-GRAB").update(notes="firmware v1.2.3.4")), [])
        self.assertEqual(self.broken(lambda d: lot(d, "LAB-GRAB").update(notes="TELECOM2 cable")), [])

    def test_shape(self):
        self.assertTrue(self.broken(lambda d: d.update(owner="x")))
        self.assertTrue(self.broken(lambda d: d.update(updated="27.12.2026")))
        self.assertTrue(self.broken(lambda d: lot(d, "LAB-SCOPE-CO601").update(assets=["lab scope"])))
        self.assertTrue(self.broken(lambda d: lot(d, "ADC-AD7606")["claims"][0].update(until="soon")))

    def test_register_has_a_data_licence(self):
        self.assertIn("`hardware/pool.json`", (ROOT / "LICENSING.md").read_text())


if __name__ == "__main__":
    unittest.main()
