# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Upstream registry (#46): shipped data valid, reuse gates enforced."""
import copy
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg import upstream as up  # noqa: E402

APPROVED = {
    "id": "example-lib", "name": "example", "area": "sdr-dsp", "issues": [11],
    "status": "approved-for-simulation", "canonical_url": "https://example.invalid/lib",
    "license": {"spdx_detected": "MIT", "source": "upstream LICENSE", "verified": True,
                "gpl3_compatible": "compatible"},
    "pinned_version": "v1.2.3", "integration": "package",
    "evidence": [{"kind": "licence", "ref": "LICENSE at v1.2.3"},
                 {"kind": "simulation", "ref": "tests/test_example.py"}],
}


class UpstreamRegistryTests(unittest.TestCase):
    def test_shipped_registry_valid_and_only_checked_entries_integrable(self):
        reg = up.load()
        self.assertEqual(up.validate(reg), [])
        self.assertGreaterEqual(len(reg["entries"]), 25)
        for e in reg["entries"]:
            with self.subTest(e["id"]):
                if e["id"] in ("espressif-esp-idf", "espressif-esp-usb-uac"):   # #124, #23: licence checked
                    self.assertEqual(e["status"], "approved-for-simulation")
                    self.assertTrue(up.may_integrate(e))
                    self.assertEqual(e["license"]["spdx_detected"], "Apache-2.0")
                    continue
                if e["id"] == "kk7ds-chirp":     # #207: optional library, licence checked, no CI
                    self.assertEqual(e["status"], "approved-for-simulation")
                    self.assertTrue(up.may_integrate(e))
                    self.assertNotIn("ci", {x["kind"] for x in e["evidence"]})
                    continue
                if e["id"] in ("hamlib-hamlib", "wb2osz-direwolf"):   # #46: licence checked, CI unpinned
                    self.assertEqual(e["status"], "evaluated")
                    self.assertFalse(up.may_integrate(e))           # no pinned version: not a reuse release
                    self.assertIs(e["license"]["verified"], True)
                    self.assertEqual(e["integration"], "api-cli")
                    continue
                self.assertEqual(e["status"], "discovered")
                self.assertFalse(up.may_integrate(e))
                self.assertIs(e["license"]["verified"], False)
        self.assertTrue(up.by_issue(reg, 31))

    def test_complete_approved_entry_passes_gate(self):
        self.assertEqual(up.validate_entry(APPROVED), [])
        self.assertTrue(up.may_integrate(APPROVED))

    def test_missing_evidence_blocks_gate(self):
        cases = {
            "unverified licence": lambda e: e["license"].update(verified=False),
            "NOASSERTION": lambda e: e["license"].update(spdx_detected="NOASSERTION"),
            "no compat decision": lambda e: e["license"].update(gpl3_compatible="unassessed"),
            "incompatible": lambda e: e["license"].update(gpl3_compatible="incompatible"),
            "no pin": lambda e: e.update(pinned_version=None),
            "no simulation evidence": lambda e: e.update(evidence=e["evidence"][:1]),
            "no licence evidence": lambda e: e.update(evidence=e["evidence"][1:]),
            "no integration path": lambda e: e.update(integration="unassessed"),
            "no issue": lambda e: e.update(issues=[]),
            "blank evidence ref": lambda e: e["evidence"].append({"kind": "ci", "ref": " "}),
        }
        for name, change in cases.items():
            with self.subTest(name):
                e = copy.deepcopy(APPROVED)
                change(e)
                self.assertTrue(up.validate_entry(e))
                self.assertFalse(up.may_integrate(e))

    def test_higher_statuses_need_ci_and_bench(self):
        e = copy.deepcopy(APPROVED)
        e["status"] = "integrated"
        self.assertTrue(up.validate_entry(e))
        e["evidence"].append({"kind": "ci", "ref": "CI run"})
        self.assertEqual(up.validate_entry(e), [])
        e["status"] = "bench-verified"
        self.assertIn("bench-verified needs bench evidence (simulation never counts)", up.validate_entry(e))
        e["evidence"].append({"kind": "bench", "ref": "bench log"})
        self.assertEqual(up.validate_entry(e), [])

    def test_rejected_needs_reason_and_never_integrates(self):
        e = copy.deepcopy(APPROVED)
        e["status"] = "rejected"
        self.assertTrue(up.validate_entry(e))
        e["notes"] = "licence incompatible"
        self.assertEqual(up.validate_entry(e), [])
        self.assertFalse(up.may_integrate(e))

    def test_fork_needs_update_plan(self):
        e = copy.deepcopy(APPROVED)
        e["integration"] = "fork"
        self.assertTrue(up.validate_entry(e))
        e["notes"] = "fork justified; update plan: rebase monthly on upstream releases"
        self.assertEqual(up.validate_entry(e), [])

    def test_registry_level_errors(self):
        reg = up.load()
        self.assertTrue(up.validate({}))
        dup = copy.deepcopy(reg)
        dup["entries"].append(dup["entries"][0])
        self.assertTrue(any("duplicate" in m for m in up.validate(dup)))
        bad = copy.deepcopy(reg)
        bad["entries"][0]["status"] = "approved"
        self.assertTrue(up.validate(bad))
        self.assertFalse(up.may_integrate(bad["entries"][0]))


if __name__ == "__main__":
    unittest.main()
