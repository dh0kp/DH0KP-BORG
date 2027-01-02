# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""ADR-0016 Amateur radio experimentation first (#1, #17): the docs agree and release nothing."""
import json
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg import release_gates  # noqa: E402
ADR = (ROOT / "docs/adr/0016-amateur-radio-experimentation-first.md").read_text()


class ExperimentationFirst(unittest.TestCase):
    def test_five_stages_and_three_kinds(self):
        for stage in ("| A |", "| B |", "| C |", "| D |", "| E |"):
            self.assertIn(stage, ADR)
        for kind in ("Legal requirement", "Operator contract", "Voluntary quality standard"):
            self.assertIn(kind, ADR)

    def test_releases_nothing(self):
        self.assertIn("Nothing is released by this ADR", ADR)
        self.assertIn("single-GO principle of #30 is unchanged", ADR)
        gates = json.loads((ROOT / "contracts/release-gates.v1.json").read_text())["gates"]
        self.assertTrue(gates)
        # the ADR releases nothing; the released gates are the operator's decisions in #17
        opened = [("assisted-attended", "hf-tx"), ("remote", "hf-tx")]
        released = [g for g in gates if g.get("status") == "released"]
        self.assertEqual([(g["mode"], g["purpose"]) for g in released], opened)
        self.assertTrue(all("issues/17#" in e for g in released for e in g["evidence"]))
        for mode in release_gates.MODES:
            for purpose in release_gates.PURPOSES:
                self.assertEqual(release_gates.check(mode, purpose).open, (mode, purpose) in opened,
                                 (mode, purpose))

    def test_operator_orders_are_not_voluntary(self):
        op = ADR.split("**Operator contract:**", 1)[1].split("**Voluntary quality standard:**", 1)
        self.assertIn("status model of #1", op[0])
        self.assertIn("independent review before each merge", op[0])
        self.assertNotIn("status label", op[1])
        self.assertNotIn("independent review,", op[1])

    def test_contract_and_gate_doc_refer_to_it(self):
        self.assertIn("ADR-0016", (ROOT / "AGENTS.md").read_text())
        self.assertIn("ADR-0016", (ROOT / "docs/RELEASE_GATES.md").read_text())
        self.assertIn("## Kurzfassung (DE)", ADR)


if __name__ == "__main__":
    unittest.main()
