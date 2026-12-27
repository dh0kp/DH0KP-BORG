# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""ADR-0016 Amateur radio experimentation first (#1, #17): the docs agree and release nothing."""
import json
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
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
        self.assertTrue(all(g.get("status") != "released" for g in gates))

    def test_contract_and_gate_doc_refer_to_it(self):
        self.assertIn("ADR-0016", (ROOT / "AGENTS.md").read_text())
        self.assertIn("ADR-0016", (ROOT / "docs/RELEASE_GATES.md").read_text())
        self.assertIn("## Kurzfassung (DE)", ADR)


if __name__ == "__main__":
    unittest.main()
