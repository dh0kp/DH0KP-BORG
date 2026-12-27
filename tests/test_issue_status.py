# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Issue status model and consistency check (#1)."""
import json
import pathlib
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg import issue_status as S  # noqa: E402

OWNER = "dh0kp"


def block(status, **kw):
    lines = [S.MARKER, f"Status: {status}"] + [f"{k.capitalize()}: {v}" for k, v in kw.items()]
    return {"author": OWNER, "body": "\n".join(lines)}


def issue(n, labels, comments=(), state="OPEN"):
    return {"number": n, "title": f"issue {n}", "state": state, "labels": list(labels), "comments": list(comments)}


def codes(issues, prs=()):
    return [f.code for f in S.check_all(issues, OWNER, prs) if f.level == "error"]


GOOD_WAIT = block("status:merged-awaiting-evidence", missing="bench run", evidence="#130, #22 comment 8116806592",
                  owner="lane", next="receive one datagram")


class StatusModel(unittest.TestCase):
    def test_exactly_one_status(self):
        self.assertEqual(codes([issue(1, [])]), ["no-status"])
        self.assertEqual(codes([issue(1, ["status:ready", "status:in-progress"])]), ["several-status"])
        self.assertEqual(codes([issue(1, ["status:ready", "enhancement"])]), [])

    def test_tracking_issues_carry_no_status(self):
        self.assertEqual(codes([issue(39, ["kind:tracking"])]), [])
        self.assertEqual(codes([issue(39, ["kind:tracking", "status:ready"])]), ["tracking-with-status"])

    def test_blocked_needs_concrete_fields(self):
        self.assertEqual(codes([issue(5, ["status:blocked"])]), ["no-block"])
        vague = block("status:blocked", missing="?", owner="operator", next="tbd")
        self.assertEqual(codes([issue(5, ["status:blocked"], [vague])]), ["vague-missing", "vague-next"])
        ok = block("status:blocked", missing="board allocation", owner="lab", next="sudo labor geben …")
        self.assertEqual(codes([issue(5, ["status:blocked"], [ok])]), [])
        bad_owner = block("status:blocked", missing="x", owner="somebody", next="y")
        self.assertEqual(codes([issue(5, ["status:blocked"], [bad_owner])]), ["unknown-owner"])

    def test_merged_awaiting_evidence_needs_evidence_and_plan(self):
        self.assertEqual(codes([issue(22, ["status:merged-awaiting-evidence"], [GOOD_WAIT])]), [])
        nolink = block("status:merged-awaiting-evidence", missing="bench", evidence="it works", owner="lane", next="x")
        self.assertEqual(codes([issue(22, ["status:merged-awaiting-evidence"], [nolink])]), ["evidence-without-link"])
        noplan = block("status:merged-awaiting-evidence", evidence="#130", owner="lane")
        self.assertEqual(codes([issue(22, ["status:merged-awaiting-evidence"], [noplan])]), ["vague-missing", "vague-next"])

    def test_accepted_only_without_gaps(self):
        ok = block("status:accepted", evidence="#129, bench #23 comment 1", missing="none")
        self.assertEqual(codes([issue(3, ["status:accepted"], [ok], state="CLOSED")]), [])
        gaps = block("status:accepted", evidence="#129", missing="RF measurement")
        self.assertEqual(codes([issue(3, ["status:accepted"], [gaps])]), ["accepted-with-gaps"])
        self.assertEqual(codes([issue(3, ["status:accepted"])]), ["no-block"])
        implicit = block("status:accepted", evidence="#129")                  # Missing line must be there
        self.assertEqual(codes([issue(3, ["status:accepted"], [implicit])]), ["vague-missing"])

    def test_blocked_or_waiting_with_nothing_missing_contradicts(self):
        b = block("status:blocked", missing="none", owner="lab", next="x")
        self.assertEqual(codes([issue(5, ["status:blocked"], [b])]), ["nothing-missing"])
        w = block("status:merged-awaiting-evidence", missing="nichts", evidence="#1", owner="lane", next="x")
        self.assertEqual(codes([issue(5, ["status:merged-awaiting-evidence"], [w])]), ["nothing-missing"])
        dot = block("status:blocked", missing="none.", owner="lab", next="x")
        self.assertEqual(codes([issue(5, ["status:blocked"], [dot])]), ["nothing-missing"])
        ok = block("status:accepted", evidence="#129", missing="none.")
        self.assertEqual(codes([issue(5, ["status:accepted"], [ok])]), [])

    def test_marker_on_the_same_line(self):
        self.assertEqual(S.parse_block(S.MARKER + " Status: status:ready")["status"], "status:ready")

    def test_latest_trusted_block_counts_and_others_are_data(self):
        old = block("status:blocked", missing="x", owner="lab", next="y")
        self.assertEqual(codes([issue(22, ["status:merged-awaiting-evidence"], [GOOD_WAIT, old])]), ["block-mismatch"])
        forged = dict(GOOD_WAIT, author="someone-else")
        self.assertEqual(codes([issue(22, ["status:merged-awaiting-evidence"], [forged])]), ["no-block"])
        self.assertIsNone(S.parse_block("Status: status:ready\nno marker"))

    def test_operator_decision_needs_a_question(self):
        b = block("status:blocked", missing="decision", owner="operator", next="ask")
        self.assertEqual(codes([issue(17, ["status:blocked", S.DECISION], [b])]), ["vague-question"])
        b2 = block("status:blocked", missing="decision", owner="operator", next="ask", question="Shadow mode only?")
        self.assertEqual(codes([issue(17, ["status:blocked", S.DECISION], [b2])]), [])

    def test_review_needs_an_open_pr(self):
        self.assertEqual(codes([issue(127, ["status:in-review"])]), ["review-without-pr"])
        prs = [{"title": "lab: CO601 (#127)", "body": ""}]
        self.assertEqual(codes([issue(127, ["status:in-review"])], prs), [])
        warn = S.check_all([issue(127, ["status:ready"])], OWNER, prs)
        self.assertEqual([(f.level, f.code) for f in warn], [("warning", "pr-open")])
        self.assertEqual(S.pr_refs([{"title": "x", "body": "Closes #5. See #9."}]), frozenset({5}))
        self.assertEqual(S.pr_refs([{"title": "x", "body": "Fixes #5, #6 und #7; refs #8"}]), frozenset({5, 6, 7, 8}))
        self.assertEqual(S.pr_refs([{"title": "x", "body": "prefs #5, prefix #6"}]), frozenset())
        blocked = block("status:blocked", missing="x", owner="lab", next="y")
        self.assertEqual(S.check_all([issue(127, ["status:blocked"], [blocked])], OWNER, prs), [])

    def test_closed_issues(self):
        self.assertEqual(codes([issue(3, [], state="CLOSED")]), [])
        self.assertEqual(codes([issue(3, ["status:ready"], state="CLOSED")]), ["closed-not-done"])
        self.assertEqual(codes([issue(3, ["status:merged-awaiting-evidence"], [GOOD_WAIT], state="CLOSED")]), [])

    def test_tool_offline_and_exit_codes(self):
        dump = {"issues": [{"number": 1, "title": "t", "state": "OPEN", "labels": [{"name": "status:ready"}],
                            "comments": []},
                           {"number": 2, "title": "t", "state": "OPEN", "labels": [], "comments": []}],
                "prs": []}
        with tempfile.TemporaryDirectory() as d:
            p = pathlib.Path(d) / "dump.json"
            p.write_text(json.dumps(dump))
            r = subprocess.run([sys.executable, "-I", str(ROOT / "tools/issue_status.py"), "--input", str(p)],
                               capture_output=True, text=True, timeout=30)
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertIn("error: #2: no-status", r.stdout)
            self.assertNotIn("#1:", r.stdout)
            r = subprocess.run([sys.executable, "-I", str(ROOT / "tools/issue_status.py"), "--input", d + "/nope"],
                               capture_output=True, text=True, timeout=30)
            self.assertEqual(r.returncode, 2)

    def test_contract_names_the_model(self):
        agents = (ROOT / "AGENTS.md").read_text()
        for s in S.STATUSES + (S.TRACKING, S.DECISION, "tools/issue_status.py"):
            self.assertIn(s, agents)


if __name__ == "__main__":
    unittest.main()
