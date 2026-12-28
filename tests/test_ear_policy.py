# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""RX policy gates (#20): deny by default."""
import ast
import copy
import json
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from borg.ear import policy as P  # noqa: E402

NOW = 1798459200.0            # 2026-12-28T12:00:00Z
DOC = {"format": "borg.rx-policy", "version": "1", "decided_by": "operator",
       "decided_on": "2026-12-28",
       "gates": {"live_processing": {"allow": True, "until": "2026-12-29T00:00:00Z"},
                 "persistent_audio": {"allow": False}}}


class PolicyTests(unittest.TestCase):
    def test_open_gate_until_its_end(self):
        p = P.Policy(copy.deepcopy(DOC))
        self.assertTrue(p.allows("live_processing", NOW))
        self.assertFalse(p.allows("live_processing", NOW + 13 * 3600))
        self.assertIn("ended", p.why_not("live_processing", NOW + 13 * 3600))

    def test_every_other_gate_is_closed(self):
        p = P.Policy(copy.deepcopy(DOC))
        for g in P.GATES:
            if g != "live_processing":
                self.assertFalse(p.allows(g, NOW), g)
        self.assertIn("not opened", p.why_not("transcripts", NOW))

    def test_example_file_closes_everything(self):
        p = P.load(ROOT / "contracts/rx-policy.v1.example.json")
        self.assertEqual(p.problems, [])
        self.assertFalse(any(p.allows(g, NOW) for g in P.GATES))
        doc = json.loads((ROOT / "contracts/rx-policy.v1.example.json").read_text())
        self.assertEqual(sorted(doc["gates"]), sorted(P.GATES))

    def test_any_defect_denies_everything(self):
        bad = []
        for change in (lambda d: d.update(format="x"),
                       lambda d: d.update(version=1),
                       lambda d: d.pop("decided_by"),
                       lambda d: d.update(decided_on="28.12.2026"),
                       lambda d: d.update(extra=1),
                       lambda d: d["gates"].update(publish_everything={"allow": True, "until": "2099-01-01T00:00:00Z"}),
                       lambda d: d["gates"]["live_processing"].pop("until"),
                       lambda d: d["gates"]["live_processing"].update(until="2026-12-29"),
                       lambda d: d["gates"]["live_processing"].update(allow="yes"),
                       lambda d: d["gates"]["live_processing"].update(scope="all"),
                       lambda d: d.update(gates=[])):
            d = copy.deepcopy(DOC)
            change(d)
            p = P.Policy(d)
            self.assertTrue(p.problems, d)
            self.assertFalse(p.allows("live_processing", NOW), d)
            bad.append(p.why_not("live_processing", NOW))
        self.assertTrue(all(w.startswith("policy denied") for w in bad))

    def test_impossible_dates_deny_cleanly(self):
        for change in (lambda d: d["gates"]["live_processing"].update(until="2026-13-45T99:99:99Z"),
                       lambda d: d["gates"]["live_processing"].update(until="2026-12-29T00:00:00Z\n"),
                       lambda d: d.update(decided_on="2026-12-28\n"),
                       lambda d: d.update(decided_on="2026-02-30")):
            d = copy.deepcopy(DOC)
            change(d)
            p = P.Policy(d)                       # no exception: a clean denial
            self.assertTrue(p.problems, d)
            self.assertFalse(p.allows("live_processing", NOW))
        with tempfile.TemporaryDirectory() as td:
            f = pathlib.Path(td) / "p.json"
            d = copy.deepcopy(DOC)
            d["gates"]["live_processing"]["until"] = "2026-13-45T99:99:99Z"
            f.write_text(json.dumps(d))
            self.assertIn("until", P.load(f).why_not("live_processing", NOW))

    def test_schema_matches_the_gates(self):
        sch = json.loads((ROOT / "contracts/rx-policy.v1.schema.json").read_text())
        self.assertEqual(sorted(sch["properties"]["gates"]["properties"]), sorted(P.GATES))
        self.assertEqual(sorted(sch["properties"]), sorted(P._TOP))
        self.assertEqual(sorted(sch["$defs"]["gate"]["properties"]), sorted(P._GATE))
        self.assertEqual(sch["properties"]["format"]["const"], P.FORMAT)
        self.assertEqual(sch["properties"]["version"]["const"], P.VERSION)

    def test_missing_or_broken_file_denies(self):
        self.assertFalse(P.load(None).allows("live_processing", NOW))
        with tempfile.TemporaryDirectory() as d:
            self.assertFalse(P.load(pathlib.Path(d) / "none.json").allows("live_processing", NOW))
            f = pathlib.Path(d) / "p.json"
            f.write_text("{not json")
            self.assertFalse(P.load(f).allows("live_processing", NOW))
            f.write_text(json.dumps(DOC))
            self.assertTrue(P.load(f).allows("live_processing", NOW))

    def test_unknown_gate_question_is_an_error(self):
        with self.assertRaises(ValueError):
            P.Policy(copy.deepcopy(DOC)).allows("everything", NOW)

    def test_read_only_and_stdlib(self):
        src = (ROOT / "src/borg/ear/policy.py").read_text()
        tree = ast.parse(src)
        mods = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
        mods |= {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        self.assertEqual(mods, {"__future__", "json", "re", "datetime"})
        self.assertNotIn("dump(", src)
        opens = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
                 and getattr(n.func, "id", None) == "open"]
        self.assertEqual(len(opens), 1)                        # only load() opens a file
        self.assertEqual([k.value.value for k in opens[0].keywords if k.arg == "encoding"], ["utf-8"])
        self.assertEqual(len(opens[0].args), 1)                # no mode argument: read only


if __name__ == "__main__":
    unittest.main()
