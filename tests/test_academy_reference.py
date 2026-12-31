# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""BORG ACADEMY (#52): reference action sets borg.academy.reference v1, strict
validation, sha binding to the scenario file and full points for every shipped
scenario. Stage A: in memory only, synthetic callsigns, no rig, no RF."""
import copy
import hashlib
import json
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg.academy import reference as R, scenario as S  # noqa: E402

DIR = ROOT / "contracts" / "academy-scenarios"
REF = DIR / "reference"


def ref_doc(sid="stuck-ptt-drill"):
    return json.loads((REF / f"{sid}.actions.json").read_text(encoding="utf-8"))


class ShippedTests(unittest.TestCase):
    def test_every_shipped_scenario_has_a_current_reference_with_full_points(self):
        # Changing a scenario without updating its reference fails here (stale or < full).
        scenarios = S.load_all()
        refs = R.load_dir()
        self.assertEqual(sorted(refs), sorted(scenarios))  # no orphans, none missing
        for sid, sc in scenarios.items():
            with self.subTest(scenario=sid):
                ref = refs[sid]
                self.assertIsInstance(ref, R.Reference)
                data = (DIR / f"{sid}.v1.json").read_bytes()
                self.assertEqual(ref.scenario_sha256, hashlib.sha256(data).hexdigest(),
                                 "scenario changed: update scenario_sha256 and the actions")
                r = S.run(sc, R.demo_actions(ref, data))
                self.assertEqual((r["earned"], r["score"], r["passed"], r["faults"]),
                                 (r["total"], 1.0, True, []))
                self.assertEqual((r["simulated"], r["transmitted"], r["rig"]["ptt"]),
                                 (True, False, False))

    def test_default_directory_is_next_to_the_scenarios(self):
        self.assertEqual(R.REFERENCE_DIR, S.SCENARIO_DIR / "reference")
        self.assertEqual(sorted(p.name for p in REF.iterdir()),
                         sorted(f"{sid}{R.SUFFIX}" for sid in S.load_all()))

    def test_references_are_not_loaded_as_scenarios(self):
        self.assertEqual(set(S.load_all()), {"voice-simplex-log", "cw-log-dxcc", "stuck-ptt-drill"})


class FormatTests(unittest.TestCase):
    def test_invalid_documents_rejected(self):
        base = ref_doc()
        cases = [
            lambda d: d.update(version=2),
            lambda d: d.update(contract="borg.academy.scenario"),
            lambda d: d.update(extra=1),
            lambda d: d.pop("scenario_sha256"),
            lambda d: d.update(scenario_sha256="ABC"),
            lambda d: d.update(scenario_sha256=d["scenario_sha256"].upper()),
            lambda d: d.update(scenario="Not An Id"),
            lambda d: d.update(actions=[]),
            lambda d: d.update(actions="tune"),
            lambda d: d.update(actions=[{"action": "dance"}] * 1),
            lambda d: d["actions"].append({"action": "tune", "freq_hz": "145.5"}),
            lambda d: d["actions"].append({"action": "say", "text": "x", "volume": 3}),
            lambda d: d["actions"].append({"action": "log", "call": "Q1TEST"}),
            lambda d: d["actions"].append({"action": "say", "text": "CQ DE DL1ABC K"}),
            lambda d: d["actions"].append({"action": "say", "text": "Q1TEST DE W1AW/P K"}),
        ]
        for i, mutate in enumerate(cases):
            d = copy.deepcopy(base)
            mutate(d)
            with self.subTest(case=i):
                self.assertNotEqual(R.validate(d), [])
                with self.assertRaises(S.ScenarioError):
                    R.check(d)
        self.assertEqual(R.validate(base), [])
        self.assertEqual(R.validate([]), ["$: must be an object"])

    def test_synthetic_callsigns_accepted(self):
        d = ref_doc("cw-log-dxcc")
        self.assertEqual(R.validate(d), [])
        d["actions"][2]["text"] = "N0CALL DE Q0TEST/T UR 5NN 599 73 K"
        self.assertEqual(R.validate(d), [])

    def test_real_hardware_refused(self):
        for mutate in (lambda d: d["actions"][0].update(target="rig"),
                       lambda d: d["actions"].append({"action": "tx"}),
                       lambda d: d["actions"][0].update(device="/dev/ttyUSB0"),
                       lambda d: d["actions"].append({"action": "say", "text": "rigctld on"}),
                       lambda d: d.update(port="COM3")):
            d = ref_doc()
            mutate(d)
            with self.assertRaises(S.ScenarioRefused):
                R.check(d)

    def test_strict_json_and_file_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = pathlib.Path(tmp)
            good = (REF / "stuck-ptt-drill.actions.json").read_text(encoding="utf-8")
            (t / "other.actions.json").write_text(good, encoding="utf-8")
            with self.assertRaisesRegex(S.ScenarioError, "file name"):
                R.load(t / "other.actions.json")
            p = t / "stuck-ptt-drill.actions.json"
            for text in ('{"version": 1, "version": 1}', '{"version": NaN}', "{not json"):
                p.write_text(text, encoding="utf-8")
                with self.assertRaises(S.ScenarioError):
                    R.load(p)
            p.write_bytes(b" " * (S.MAX_FILE + 1))
            with self.assertRaisesRegex(S.ScenarioError, "larger"):
                R.load(p)
            p.write_text(good, encoding="utf-8")
            (t / "link.actions.json").symlink_to(p)
            got = R.load_dir(t)
            self.assertIsInstance(got["stuck-ptt-drill"], R.Reference)
            self.assertIsInstance(got["other"], R.Invalid)
            self.assertIsInstance(got["link"], R.Invalid)
            self.assertNotIn(tmp, json.dumps({k: str(v) for k, v in got.items()
                                              if isinstance(v, R.Invalid)}))
            self.assertEqual(R.load_dir(t / "missing"), {})

    def test_stale_when_scenario_bytes_differ(self):
        ref = R.load(REF / "stuck-ptt-drill.actions.json")
        data = (DIR / "stuck-ptt-drill.v1.json").read_bytes()
        self.assertEqual(R.demo_actions(ref, data), list(ref.actions))
        for other in (data + b"\n", data.replace(b'"points": 3', b'"points": 4')):
            with self.assertRaises(R.Stale):
                R.demo_actions(ref, other)


if __name__ == "__main__":
    unittest.main()
