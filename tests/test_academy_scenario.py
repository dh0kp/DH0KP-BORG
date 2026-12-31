# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""BORG ACADEMY (#52): training scenario format, offline runner, scoring and TX/PTT refusal."""
import copy
import datetime as dt
import json
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg.academy import progress as G  # noqa: E402
from borg.academy import scenario as S  # noqa: E402

DIR = ROOT / "contracts" / "academy-scenarios"
DAY = dt.date(2026, 12, 31)

VOICE_OK = [
    {"action": "tune", "freq_hz": 145500000},
    {"action": "mode", "mode": "FM"},
    {"action": "ptt", "target": "sim", "state": True},
    {"action": "say", "text": "Q1TEST this is Q0TEST/Trainee, over"},
    {"action": "ptt", "target": "sim", "state": False},
    {"action": "ptt", "target": "sim", "state": True},
    {"action": "say", "text": "Q1TEST, you are 59 as well, 73, Q0TEST/Trainee"},
    {"action": "ptt", "target": "sim", "state": False},
    {"action": "log", "call": "Q1TEST", "mode": "FM", "rst_sent": "59", "rst_rcvd": "59"},
]
CW_OK = [
    {"action": "tune", "freq_hz": 7025300},
    {"action": "mode", "mode": "CW"},
    {"action": "say", "text": "Q1TEST DE Q0TEST/T K"},
    {"action": "say", "text": "Q1TEST DE Q0TEST/T UR 599 TU 73 SK"},
    {"action": "log", "call": "Q1TEST", "mode": "CW", "rst_sent": "599", "rst_rcvd": "599",
     "entity": "Synthland"},
]


def doc(name):
    return json.loads((DIR / f"{name}.v1.json").read_text(encoding="utf-8"))


class FormatTests(unittest.TestCase):
    def test_shipped_scenarios_load(self):
        got = S.load_all()
        self.assertEqual(set(got), {"voice-simplex-log", "cw-log-dxcc", "stuck-ptt-drill"})
        for s in got.values():
            self.assertEqual(S.validate(s.doc), [])
            self.assertEqual(S.refusals(s.doc), [])

    def test_invalid_documents_rejected(self):
        base = doc("cw-log-dxcc")
        cases = [
            lambda d: d.update(version=2),
            lambda d: d.update(extra=1),
            lambda d: d["scenario"].update(synthetic=False),
            lambda d: d["scenario"].update(own_call="DL1ABC"),          # real-looking callsign
            lambda d: d["scenario"].update(partner_call="Q0TEST"),       # same as own
            lambda d: d["scenario"]["sim_rig"].update(mode="XYZ"),
            lambda d: d["scenario"]["entities"][0].update(prefixes=["DL"]),
            lambda d: d["steps"].append({"id": "x", "kind": "dance", "expect": {}}),
            lambda d: d["steps"][0].update(points=11),
            lambda d: d["steps"][0]["expect"].update(color="red"),
            lambda d: d["steps"][1].update(id="tune"),                   # duplicate step id
            lambda d: d["steps"][-1]["expect"].update(call="Q2TEST"),    # not the partner
            lambda d: d["steps"][-1]["expect"].update(rst_sent="59"),    # voice report in CW
            lambda d: d["scenario"].pop("entities"),                     # dxcc without table
            lambda d: d.update(steps=[{"id": "p", "kind": "partner", "text": "hello"}]),
        ]
        for i, change in enumerate(cases):
            d = copy.deepcopy(base)
            change(d)
            with self.subTest(i=i):
                self.assertNotEqual(S.validate(d), [])
                with self.assertRaises(S.ScenarioError):
                    S.check(d)

    def test_strict_json(self):
        with tempfile.TemporaryDirectory() as t:
            p = pathlib.Path(t) / "x.v1.json"
            p.write_text('{"contract": "a", "contract": "b"}', encoding="utf-8")
            with self.assertRaises(S.ScenarioError):
                S.load(p)
            p.write_text('{"version": NaN}', encoding="utf-8")
            with self.assertRaises(S.ScenarioError):
                S.load(p)
            p.write_bytes(b" " * (S.MAX_FILE + 1))
            with self.assertRaises(S.ScenarioError):
                S.load(p)


class RunTests(unittest.TestCase):
    def setUp(self):
        self.all = S.load_all()

    def test_voice_flow_full_score(self):
        r = S.run(self.all["voice-simplex-log"], VOICE_OK)
        self.assertTrue(r["passed"], r["faults"])
        self.assertEqual((r["earned"], r["total"], r["score"]), (12, 12, 1.0))
        self.assertEqual(r["rig"], {"freq_hz": 145500000, "mode": "FM", "ptt": False})
        self.assertEqual(r["log"][0]["call"], "Q1TEST")
        self.assertTrue(r["log"][0]["simulated"])
        self.assertTrue(r["qso"]["passed"])
        self.assertEqual((r["simulated"], r["real_operation"], r["transmitted"]),
                         (True, False, False))

    def test_cw_flow_with_dxcc_check(self):
        r = S.run(self.all["cw-log-dxcc"], CW_OK)
        self.assertTrue(r["passed"], r["faults"])
        self.assertEqual(r["score"], 1.0)
        wrong = copy.deepcopy(CW_OK)
        wrong[-1]["entity"] = "Testonia"
        r = S.run(self.all["cw-log-dxcc"], wrong)
        self.assertFalse(r["passed"])
        self.assertEqual((r["earned"], r["total"]), (6, 9))
        self.assertIn("Synthland", r["steps"][-1]["fault"])

    def test_partial_score_and_faults(self):
        acts = copy.deepcopy(CW_OK)
        acts[0]["freq_hz"] = 7030000            # outside the 500 Hz tolerance
        acts[-1]["rst_rcvd"] = "5NN"            # cut numbers not logged as digits
        r = S.run(self.all["cw-log-dxcc"], acts)
        self.assertEqual((r["earned"], r["total"]), (5, 9))
        self.assertAlmostEqual(r["score"], 5 / 9)
        self.assertFalse(r["passed"])
        self.assertEqual(r["rig"]["freq_hz"], 7030000)   # applied to the simulated rig

    def test_log_mode_must_match_sim_rig(self):
        acts = copy.deepcopy(CW_OK)
        acts[1]["mode"] = "USB"
        r = S.run(self.all["cw-log-dxcc"], acts)
        self.assertIn("simulated rig", r["steps"][-1]["fault"])

    def test_wrong_identifier_scores_zero(self):
        acts = copy.deepcopy(VOICE_OK)
        acts[3]["text"] = "Q1TEST this is Q0TEST, over"     # bare callsign under supervision
        r = S.run(self.all["voice-simplex-log"], acts)
        self.assertEqual(r["score"], 0.0)
        self.assertFalse(r["passed"])
        self.assertFalse(r["qso"]["checks"]["no_wrong_identifier"])

    def test_missing_wrong_kind_extra_and_ptt_left_on(self):
        s = self.all["voice-simplex-log"]
        r = S.run(s, VOICE_OK[:2])
        self.assertEqual(r["earned"], 2)
        self.assertIn("no action", r["steps"][2]["fault"])
        r = S.run(s, [{"action": "mode", "mode": "FM"}] + VOICE_OK[1:])
        self.assertIn("expected a 'tune' action", r["steps"][0]["fault"])
        r = S.run(s, VOICE_OK + [{"action": "mode", "mode": "FM"}])
        self.assertFalse(r["passed"])
        self.assertIn("1 extra action(s) ignored", r["faults"])
        r = S.run(s, VOICE_OK[:-2] + [{"action": "ptt", "target": "sim", "state": True},
                                      VOICE_OK[-1]])
        self.assertFalse(r["passed"])
        self.assertIn("simulated PTT still on at the end", r["faults"])

    def test_stuck_ptt_drill(self):
        s = self.all["stuck-ptt-drill"]
        ok = [{"action": "ptt", "target": "sim", "state": False},
              {"action": "tune", "freq_hz": 145500000}]
        r = S.run(s, ok)
        self.assertTrue(r["passed"])
        self.assertIsNone(r["qso"])
        r = S.run(s, ok[1:])                        # did not release first
        self.assertFalse(r["passed"])
        self.assertEqual(r["score"], 0.0)
        self.assertTrue(r["rig"]["ptt"])

    def test_malformed_action_raises(self):
        for a in ({"action": "tune"}, {"action": "tune", "freq_hz": "7"}, {"action": "fly"},
                  {"action": "say", "text": "x", "volume": 3}, "tune"):
            with self.subTest(a=a), self.assertRaises(S.ScenarioError):
                S.run(self.all["cw-log-dxcc"], [a])

    def test_record_only_qso_runs(self):
        g = G.Progress()
        S.record(g, S.run(self.all["cw-log-dxcc"], CW_OK), DAY)
        self.assertEqual(g.stats()["simulation"], 1)
        self.assertEqual(g.simulation[0].get("scenario"), "cw-log-dxcc")
        drill = S.run(self.all["stuck-ptt-drill"], [{"action": "ptt", "target": "sim",
                                                     "state": False}])
        with self.assertRaises(S.ScenarioError):
            S.record(g, drill, DAY)
        self.assertEqual(g.stats()["real_confirmed"], 0)


class RefusalTests(unittest.TestCase):
    def test_scenario_naming_real_tx_or_ptt_refused(self):
        base = doc("voice-simplex-log")
        cases = [
            lambda d: d["steps"].append({"id": "tx", "kind": "transmit", "expect": {}}),
            lambda d: d["steps"].append({"id": "k", "kind": "KEY", "expect": {}}),
            lambda d: d["steps"][2].update(target="rig"),
            lambda d: d["steps"][2].pop("target"),
            lambda d: d["steps"][2].update(device="/dev/ttyUSB0"),
            lambda d: d["scenario"].update(rig={"port": "COM3"}),
            lambda d: d["steps"][0].update(hint="use rigctld on the station"),
            lambda d: d["scenario"]["sim_rig"].update(hamlib=1),
            lambda d: d["steps"][5].update(text="key /dev/ttyACM0 now"),
        ]
        for i, change in enumerate(cases):
            d = copy.deepcopy(base)
            change(d)
            with self.subTest(i=i):
                self.assertNotEqual(S.refusals(d), [])
                with self.assertRaises(S.ScenarioRefused):
                    S.check(d)

    def test_action_naming_real_ptt_refused_before_anything_runs(self):
        s = S.load_all()["voice-simplex-log"]
        for bad in ({"action": "ptt", "target": "rig", "state": True},
                    {"action": "ptt", "state": True},
                    {"action": "tx"},
                    {"action": "tune", "freq_hz": 145500000, "port": "/dev/ttyUSB0"}):
            with self.subTest(bad=bad), self.assertRaises(S.ScenarioRefused):
                S.run(s, VOICE_OK[:3] + [bad])

    def test_refused_file(self):
        d = doc("stuck-ptt-drill")
        d["steps"][1]["target"] = "hardware"
        with tempfile.TemporaryDirectory() as t:
            p = pathlib.Path(t) / "bad.v1.json"
            p.write_text(json.dumps(d), encoding="utf-8")
            with self.assertRaises(S.ScenarioRefused):
                S.load(p)

    def test_no_hardware_or_network_imports(self):
        src = (ROOT / "src" / "borg" / "academy" / "scenario.py").read_text(encoding="utf-8")
        imports = {line.split()[1] for line in src.splitlines()
                   if line.startswith(("import ", "from "))}
        self.assertEqual(imports, {"__future__", "datetime", "json", "pathlib", "re",
                                   "dataclasses", "borg.academy", "borg.logbook.cty"})


if __name__ == "__main__":
    unittest.main()
