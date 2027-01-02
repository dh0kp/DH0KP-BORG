# SPDX-FileCopyrightText: 2027 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Country catalog for the mission count (#31)."""
import copy
import json
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from borg.logbook import countries  # noqa: E402

ISO = pathlib.Path("/usr/share/iso-codes/json/iso_3166-1.json")


class Catalog(unittest.TestCase):
    def setUp(self):
        self.cat = countries.load()

    def test_shipped_catalog_is_195(self):
        by = {}
        for c in self.cat["countries"]:
            by.setdefault(c["status"], []).append(c["code"])
        self.assertEqual((len(by["un_member"]), sorted(by["un_observer"])), (193, ["PS", "VA"]))
        self.assertEqual(self.cat["denominator"], 195)
        self.assertEqual(countries.check(self.cat), [])

    def test_edge_cases_are_not_counted(self):
        edge = {e["code"] for e in self.cat["not_counted"]}
        self.assertEqual(edge, {"XK", "TW", "EH", "CK", "NU"})
        self.assertFalse(edge & {c["code"] for c in self.cat["countries"]})

    def test_separate_from_dxcc(self):
        self.assertIn("separate from DXCC", self.cat["note"])
        self.assertNotIn("dxcc", json.dumps(self.cat["countries"]).lower())

    @unittest.skipUnless(ISO.exists(), "iso-codes not installed")
    def test_codes_are_iso_3166_1(self):
        iso = {c["alpha_2"] for c in json.loads(ISO.read_text())["3166-1"]}
        self.assertEqual([c["code"] for c in self.cat["countries"] if c["code"] not in iso], [])

    def test_check_finds_problems(self):
        cases = {
            "duplicate": lambda d: d["countries"].append(dict(d["countries"][0])),
            "denominator": lambda d: d.update(denominator=194),
            "bad code": lambda d: d["countries"][0].update(code="deu"),
            "status": lambda d: d["countries"][0].update(status="dxcc"),
            "both counted": lambda d: d["not_counted"].append({"code": "DE", "reason": "x"}),
            "reason": lambda d: d["not_counted"][0].pop("reason"),
            "version": lambda d: d.update(version=2),
            "not_counted list": lambda d: d.update(not_counted={"XK": "x"}),
            "not_counted code": lambda d: d["not_counted"][0].update(code="kosovo"),
        }
        for name, change in cases.items():
            d = copy.deepcopy(self.cat)
            change(d)
            with self.subTest(name=name):
                self.assertTrue(countries.check(d))

    def test_coverage(self):
        r = countries.coverage(["de", "DE", "fr ", "XK", "ZZ"], self.cat)
        self.assertEqual((r["counted"], r["countries"]), (2, ["DE", "FR"]))
        self.assertEqual((r["not_counted_seen"], r["unknown_codes"]), (["XK"], ["ZZ"]))
        self.assertEqual(r["denominator"], 195)


if __name__ == "__main__":
    unittest.main()
