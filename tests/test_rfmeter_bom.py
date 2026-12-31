# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""BORG RF METER design BOM and band matrix (#191, stage A): data checks only."""
import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from borg.logbook.model import _BANDS  # noqa: E402

BOM = json.loads((ROOT / "hardware/rfmeter/bom.json").read_text())
POOL = json.loads((ROOT / "hardware/pool.json").read_text())
LOTS = {x["id"]: x for x in POOL["lots"]}
DESIGN = ROOT / "docs/RF_METER_DESIGN.md"
STATUSES = {"in-stock", "ordered", "missing"}
PHYSICAL = ("arrived-unverified", "qualified", "reserved", "in-use")
MODULES = {"hf", "vhf", "uhf", "common", "lab"}
ISSUE = "dh0kp/DH0KP-BORG#191"
# The 14 bands named in #191, 160 m to 70 cm.
BANDS_191 = ["160m", "80m", "60m", "40m", "30m", "20m", "17m", "15m", "12m", "10m",
             "6m", "4m", "2m", "70cm"]


def _strings(obj):
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for k, v in obj.items():
            yield k
            yield from _strings(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _strings(v)


class BomTests(unittest.TestCase):
    def test_header(self):
        self.assertEqual((BOM["format"], BOM["version"], BOM["status"]), ("borg.rfmeter.bom", "1", "design"))
        self.assertEqual(BOM["issue"], ISSUE)

    def test_items_are_well_formed(self):
        ids = [it["id"] for it in BOM["items"]]
        self.assertEqual(len(ids), len(set(ids)))
        for it in BOM["items"]:
            with self.subTest(it["id"]):
                self.assertIn(it["status"], STATUSES)
                self.assertTrue(it["role"].strip())
                self.assertIsInstance(it["quantity"], int)
                self.assertNotIsInstance(it["quantity"], bool)
                self.assertGreater(it["quantity"], 0)
                self.assertTrue(it["unit"].strip())
                self.assertTrue(it["modules"])
                self.assertLessEqual(set(it["modules"]), MODULES)

    def test_stock_status_matches_pool(self):
        for it in BOM["items"]:
            with self.subTest(it["id"]):
                if it["status"] == "missing":
                    self.assertNotIn("lot", it)            # missing means: not in the pool
                    self.assertNotIn("claimed_for_191", it)
                    continue
                lot = LOTS.get(it.get("lot"))
                self.assertIsNotNone(lot, f"lot {it.get('lot')!r} not in hardware/pool.json")
                states = lot["states"]
                if it["status"] == "in-stock":
                    self.assertTrue(any(states.get(s, 0) > 0 for s in PHYSICAL), states)
                    claimed = any(c["by"] == ISSUE for c in lot.get("claims", []))
                    self.assertIs(it["claimed_for_191"], claimed)
                    if isinstance(lot["quantity"], int):
                        self.assertLessEqual(it["quantity"], lot["quantity"])
                else:  # ordered
                    self.assertNotIn("claimed_for_191", it)
                    if states:
                        self.assertGreater(states.get("ordered", 0), 0, states)
                    else:  # pool convention: piece count pending receipt, booked as ordered in notes
                        self.assertEqual(lot["quantity"], "unknown")
                        self.assertIn("ordered", lot["notes"])

    def test_first_hardware_is_listed(self):
        by_lot = {it.get("lot"): it for it in BOM["items"]}
        self.assertEqual(by_lot["ADC-AD7606"]["status"], "in-stock")   # #144 reservation for #191
        self.assertTrue(by_lot["ADC-AD7606"]["claimed_for_191"])
        roles = {it["id"] for it in BOM["items"]}
        self.assertLessEqual({"coupler-hf", "coupler-vhf", "coupler-uhf"}, roles)

    def test_no_prices_or_links(self):
        bad = re.compile(r"https?://|www\.|€|\$|\bEUR\b|\bUSD\b|\bprice\b|\bcost\b", re.I)
        for s in _strings(BOM):
            self.assertIsNone(bad.search(s), s)


class DesignDocTests(unittest.TestCase):
    TEXT = DESIGN.read_text()

    def test_not_a_site_page(self):
        manifest = json.loads((ROOT / "site/manifest.json").read_text())
        self.assertNotIn("docs/RF_METER_DESIGN.md", {p["source"] for p in manifest["pages"]})

    def band_rows(self):
        rows = {}
        for line in self.TEXT.splitlines():
            m = re.match(r"\|\s*(\d+)\s*(m|cm)\s*\|\s*([\d.]+)–([\d.]+)\s*\|", line)
            if m:
                rows[m.group(1) + m.group(2)] = (float(m.group(3)), float(m.group(4)))
        return rows

    def test_band_matrix_uses_repo_limits(self):
        rows = self.band_rows()
        self.assertEqual(list(rows), BANDS_191)
        adif = {b: (lo, hi) for b, lo, hi in _BANDS}
        for band, limits in rows.items():
            with self.subTest(band):
                self.assertEqual(limits, adif[band])

    def test_module_split_follows_191(self):
        for line in self.TEXT.splitlines():
            m = re.match(r"\|\s*\d+\s*c?m\s*\|\s*([\d.]+)–([\d.]+)\s*\|\s*(HF|VHF|UHF) /", line)
            if not m:
                continue
            lo, hi, mod = float(m.group(1)), float(m.group(2)), m.group(3)
            want = "HF" if hi <= 30 else "VHF" if lo >= 30 and hi <= 200 else "UHF"
            self.assertEqual(mod, want, line)
            if mod == "UHF":
                self.assertTrue(200 <= lo and hi <= 500, line)

    def test_meter_is_a_flag_only(self):
        self.assertIn("never keys, unkeys, inhibits or interlocks", self.TEXT)
        self.assertIn("no PTT line", self.TEXT)


if __name__ == "__main__":
    unittest.main()
