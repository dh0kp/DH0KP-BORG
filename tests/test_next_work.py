# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Choice of the next work package (#1): filter and order, offline CLI. Read only."""
import json
import pathlib
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from borg import next_work as nw  # noqa: E402


def issue(n, title, *labels, state="OPEN"):
    return {"number": n, "title": title, "state": state, "labels": list(labels), "comments": []}


ISSUES = [
    issue(10, "[P2] M7 — TRX", "status:ready"),
    issue(31, "[P0] BORG LOGBOOK", "status:ready"),
    issue(49, "[P0 Integration / P1 Ausbau] DECK", "status:ready"),
    issue(51, "[P1] IDENTITY", "status:ready"),
    issue(5, "[P0] Guard", "status:merged-awaiting-evidence"),
    issue(8, "[P1] Rotor", "status:blocked"),
    issue(252, "[P0] RADIO WATCH", "status:in-progress"),
    issue(40, "[P0] Collection", "kind:tracking", "status:ready"),
    issue(41, "[P1] Decision", "status:ready", "needs:operator-decision"),
    issue(42, "[P0] Closed", "status:ready", state="CLOSED"),
    issue(60, "no priority", "status:ready"),
    issue(275, "[P1] DECK workspaces", "status:ready"),
]
PRS = [{"number": 321, "title": "[#275] Test fix", "body": ""}]


class Choice(unittest.TestCase):
    def test_order_and_filter(self):
        got = [c.number for c in nw.candidates(ISSUES, PRS)]
        self.assertEqual(got, [31, 49, 51, 10, 60])

    def test_priority(self):
        self.assertEqual(nw.priority("[P0 Integration / P1 Ausbau] x"), 0)
        self.assertEqual(nw.priority("[P3] M9"), 3)
        self.assertEqual(nw.priority("MP3 player"), nw.NO_PRIORITY)
        self.assertEqual(nw.priority(None), nw.NO_PRIORITY)

    def test_pr_body_reference_takes_the_issue(self):
        prs = [{"number": 400, "title": "x", "body": "Teil von #31."}]
        self.assertNotIn(31, [c.number for c in nw.candidates(ISSUES, prs)])

    def test_none_ready(self):
        self.assertEqual(nw.candidates([issue(5, "[P0] Guard", "status:blocked")]), [])


class Cli(unittest.TestCase):
    def run_cli(self, data, *args):
        with tempfile.TemporaryDirectory() as d:
            p = pathlib.Path(d) / "dump.json"
            p.write_text(json.dumps(data), encoding="utf-8")
            return subprocess.run([sys.executable, str(ROOT / "tools" / "next_work.py"), "--input", str(p), *args],
                                  capture_output=True, text=True, timeout=60)

    def test_first(self):
        r = self.run_cli({"issues": ISSUES, "prs": PRS}, "--first")
        self.assertEqual((r.returncode, r.stdout), (0, "31\n"))

    def test_list_and_empty(self):
        r = self.run_cli({"issues": ISSUES, "prs": PRS})
        self.assertEqual(r.returncode, 0)
        self.assertTrue(r.stdout.startswith("#31\tP0\t"))
        self.assertIn("#60\tP?\t", r.stdout)
        self.assertTrue(r.stdout.endswith("5 ready\n"))
        r = self.run_cli({"issues": [], "prs": []}, "--first")
        self.assertEqual((r.returncode, r.stdout), (1, ""))

    def test_bad_input(self):
        r = self.run_cli({"nothing": 1})
        self.assertEqual(r.returncode, 2)


if __name__ == "__main__":
    unittest.main()
