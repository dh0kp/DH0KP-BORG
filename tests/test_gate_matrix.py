# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Gate matrix (#278): one row per register gate, states only as the register records them."""
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg import release_gates as rg  # noqa: E402

DOC = (ROOT / "docs/RELEASE_GATES.md").read_text(encoding="utf-8")
COLUMNS = ["Gate", "Stage", "Legal requirement", "Operator contract", "Voluntary quality standard",
           "Evidence needed", "Owner", "Current state"]


def matrix_rows(doc):
    """Cells of each table row in the '## Gate matrix' section, header and separator excluded."""
    section = doc.split("\n## Gate matrix\n", 1)[1].split("\n## ", 1)[0].split("\n### ", 1)[0]
    rows = [[c.strip() for c in line.strip().strip("|").split("|")]
            for line in section.splitlines() if line.startswith("|")]
    return rows[0], rows[2:]


def gate_id(cell):
    return cell.strip("`")


class GateMatrixTests(unittest.TestCase):
    def setUp(self):
        self.reg = rg.load()
        self.assertEqual(rg.validate(self.reg), [])
        self.status = {f"{g['mode']}/{g['purpose']}": g["status"] for g in self.reg["gates"]}
        self.header, self.rows = matrix_rows(DOC)

    def test_columns(self):
        self.assertEqual(self.header, COLUMNS)
        for r in self.rows:
            self.assertEqual(len(r), len(COLUMNS), r[0])

    def test_one_row_per_register_gate(self):
        ids = [gate_id(r[0]) for r in self.rows]
        self.assertEqual(len(ids), len(set(ids)), "duplicate rows")
        self.assertEqual(set(ids), set(self.status), "missing or unknown rows")

    def test_state_matches_register(self):
        # the state cell starts with the register status; nothing released unless the register says so
        for r in self.rows:
            gid, state = gate_id(r[0]), r[-1]
            with self.subTest(gate=gid):
                word = state.split(":", 1)[0]
                self.assertIn(word, ("closed", "released"))
                self.assertEqual(word, self.status[gid])
                self.assertIn("https://github.com/dh0kp/DH0KP-BORG/issues/", state)
                if word == "released":
                    g = next(g for g in self.reg["gates"] if f"{g['mode']}/{g['purpose']}" == gid)
                    self.assertTrue(any(e in state for e in g["evidence"]))

    def test_stage_follows_adr_0016(self):
        for r in self.rows:
            gid = gate_id(r[0])
            d = gid in ("manual-attended/hf-tx", "assisted-attended/hf-tx")
            self.assertEqual(r[1], "D" if d else "E", gid)

    def test_assumptions_marked_and_rx_decision_recorded(self):
        for r in self.rows:
            if "none known" in r[2]:
                self.assertIn("assumption", r[2], r[0])
        rx = DOC.split("### RX processing decision points", 1)[1]
        self.assertIn("receive only", rx)
        self.assertIn("issues/20#issuecomment-8248109167", rx)


if __name__ == "__main__":
    unittest.main()
