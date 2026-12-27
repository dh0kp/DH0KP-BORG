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
        self.assertEqual(sorted(c["by"] for c in esp["claims"]),
                         ["dh0kp/DH0KP-BORG#23", "dh0kp/JAR-JAR#15"])
        for x in POOL["lots"]:
            if x["source"].startswith("#144 B"):       # ordered only: nothing usable, nothing allocated
                self.assertEqual(set(x["states"]), {"ordered"}, x["id"])
                self.assertNotIn("claims", x, x["id"])

    def test_tool_never_reports_free_units_of_unknown_stock(self):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(check_pool.main([str(ROOT / "hardware/pool.json")]), 0)
        line = next(x for x in out.getvalue().splitlines() if x.startswith("HELTEC-S3-V3V4"))
        self.assertIn("free=?", line)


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
        self.assertTrue(self.broken(lambda d: lot(d, "ESP32-CLASSIC-4M-UFL")["claims"][0]
                                    .update(by="BORG 23")))

    def test_no_private_identifiers(self):
        for text in ("MAC 24:6f:28:aa:bb:cc", "at 192.168.1.20", "on /dev/ttyUSB0",
                     "Serial number: 12345", "S/N: X1"):
            with self.subTest(text):
                self.assertTrue(self.broken(lambda d: lot(d, "LAB-GRAB").update(notes=text)))


if __name__ == "__main__":
    unittest.main()
