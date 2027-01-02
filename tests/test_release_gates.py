# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Release gates (#17) are closed by default and open only with full evidence."""
import copy
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg import release_gates as rg  # noqa: E402


def released(reg, mode, purpose, **over):
    reg = copy.deepcopy(reg)
    for g in reg["gates"]:
        if (g["mode"], g["purpose"]) == (mode, purpose):
            g.update({"status": "released", "decided_by": "operator", "decided_on": "2027-01-15",
                      "evidence": ["authority answer ref A-1"]}, **over)
    return reg


class ReleaseGateTests(unittest.TestCase):
    def setUp(self):
        self.reg = rg.load()

    def test_shipped_register_valid_and_only_two_tx_gates_released(self):
        # operator decisions in #17: remote/hf-tx (2026-12-29), assisted-attended/hf-tx (2027-01-02);
        # every other gate closed
        opened = [("assisted-attended", "hf-tx"), ("remote", "hf-tx")]
        self.assertEqual(rg.validate(self.reg), [])
        for m in rg.MODES:
            for p in rg.PURPOSES:
                with self.subTest(mode=m, purpose=p):
                    self.assertEqual(rg.check(m, p).open, (m, p) in opened)
        self.assertEqual([(g["mode"], g["purpose"]) for g in self.reg["gates"] if g["status"] != "closed"],
                         opened)

    def test_complete_release_opens_only_that_gate(self):
        reg = released(self.reg, "manual-attended", "hf-tx")
        self.assertTrue(rg.check("manual-attended", "hf-tx", reg).open)
        self.assertFalse(rg.check("manual-attended", "contest-scoring", reg).open)
        self.assertFalse(rg.check("autonomous-ai", "hf-tx", reg).open)

    def test_incomplete_release_closes_everything(self):
        cases = {"no operator": {"decided_by": ""}, "bad date": {"decided_on": "soon"},
                 "no evidence": {"evidence": []}, "blank evidence": {"evidence": [" "]},
                 "simulation": {"simulation": True}}
        for name, over in cases.items():
            with self.subTest(name):
                reg = released(self.reg, "manual-attended", "hf-tx", **over)
                self.assertTrue(rg.validate(reg))
                self.assertFalse(rg.check("manual-attended", "hf-tx", reg).open)
                self.assertFalse(rg.check("remote", "hf-tx", reg).open)

    def test_malformed_or_missing_register_fails_closed(self):
        reg = released(self.reg, "manual-attended", "hf-tx")
        bad = [None, {}, {"contract": "borg.release-gates", "version": 2, "gates": []},
               dict(reg, gates=reg["gates"][:-1]),                     # missing gate
               dict(reg, gates=reg["gates"] + [reg["gates"][0]]),      # duplicate
               dict(reg, gates=reg["gates"] + [{"mode": "x", "purpose": "hf-tx", "status": "closed"}]),
               dict(reg, gates=[dict(g, status="maybe") if i == 3 else g for i, g in enumerate(reg["gates"])])]
        for i, r in enumerate(bad):
            with self.subTest(i=i):
                self.assertFalse(rg.check("manual-attended", "hf-tx", r if r is not None else {}).open)
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(rg.load(pathlib.Path(d) / "missing.json"))
            p = pathlib.Path(d) / "broken.json"
            p.write_text("{not json")
            self.assertIsNone(rg.load(p))

    def test_unknown_mode_or_purpose_closed(self):
        reg = released(self.reg, "manual-attended", "hf-tx")
        self.assertFalse(rg.check("manual", "hf-tx", reg).open)
        self.assertFalse(rg.check("manual-attended", "tx", reg).open)


if __name__ == "__main__":
    unittest.main()
