# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""BORG RF METER power ratings (#191): design values only, no hardware."""
import copy
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from borg.rfmeter import ratings as R  # noqa: E402
EXAMPLE = ROOT / "hardware/rfmeter/vhf-module.rating.example.json"
SCHEMA = ROOT / "contracts/rf-rating.v1.schema.json"
F = 145.0e6


def doc():
    return {
        "format": "borg.rfmeter.rating", "version": "1", "module": "test", "status": "design",
        "entries": [{
            "f_min_hz": 144e6, "f_max_hz": 146e6, "modes": ["CW", "FM"], "max_w": 10,
            "max_pep_w": 12, "duty": {"max": 1, "period_s": 60},
            "temp_c": {"min": -10, "max": 50}}],
    }


def ask(d, **kw):
    args = {"freq_hz": F, "mode": "CW", "power_w": 5.0, "temp_c": 20.0}
    args.update(kw)
    return R.allowed(d, **args)


class CheckTests(unittest.TestCase):
    def test_example_passes_and_is_design(self):
        r = R.load(EXAMPLE)
        self.assertTrue(r.ok, r.problems)
        self.assertEqual(r.status, "design")
        self.assertIn("not measurements", json.loads(EXAMPLE.read_text())["note"])
        a = R.allowed(r, freq_hz=145e6, mode="FM", power_w=10, duty=0.5, temp_c=25)
        self.assertTrue(a["ok"], a)
        self.assertFalse(a["measured"])
        self.assertTrue(any("not measured" in x for x in a["reasons"]))

    def test_good_doc_has_no_problems(self):
        self.assertEqual(R.check(doc()), [])

    def test_structure_errors(self):
        self.assertEqual(R.check([]), ["rating: not an object"])
        d = doc(); d["extra"] = 1; del d["module"]
        p = R.check(d)
        self.assertIn("rating: unknown field 'extra'", p)
        self.assertIn("rating: missing module", p)
        d = doc(); d["format"] = "x"; d["version"] = 1; d["status"] = "guessed"
        self.assertEqual(len(R.check(d)), 3)
        d = doc(); d["entries"] = []
        self.assertIn("rating: entries must be a non-empty list", R.check(d))

    def test_measured_needs_evidence(self):
        d = doc(); d["status"] = "measured"
        self.assertTrue(any("needs evidence" in x for x in R.check(d)))
        d["evidence"] = "  "
        self.assertIn("rating: evidence must be text", R.check(d))
        d["evidence"] = "#191 bench log"
        self.assertEqual(R.check(d), [])

    def test_entry_value_errors(self):
        cases = [
            ("f_min_hz", 146e6, "f_min_hz must be below f_max_hz"),
            ("f_min_hz", float("nan"), "f_min_hz must be a positive number"),
            ("max_w", 0, "max_w must be a positive number"),
            ("max_w", True, "max_w must be a positive number"),
            ("max_pep_w", 9, "max_pep_w must not be below max_w"),
            ("modes", [], "modes must be a non-empty list"),
            ("modes", ["CW", "CW"], "modes must be unique"),
            ("modes", ["RTTY"], "unknown mode"),
            ("duty", {"max": 0, "period_s": 60}, "max must be a fraction"),
            ("duty", {"max": 1.01, "period_s": 60}, "max must be a fraction"),
            ("duty", {"max": 1, "period_s": 0}, "period_s must be a positive"),
            ("duty", {"max": 1}, "missing period_s"),
            ("temp_c", {"min": 50, "max": 50}, "min must be below max"),
            ("temp_c", {"min": float("-inf"), "max": 50}, "must be numbers"),
            ("derating", {"knee_c": 60, "w_per_c": 0.1}, "knee_c must lie within"),
            ("derating", {"knee_c": 50, "w_per_c": 0.1}, "knee_c must lie within"),
            ("derating", {"knee_c": 30, "w_per_c": 0}, "w_per_c must be a positive"),
            ("derating", {"knee_c": 30}, "missing w_per_c"),
        ]
        for key, value, msg in cases:
            with self.subTest(key=key, value=value):
                d = doc(); d["entries"][0][key] = value
                p = R.check(d)
                self.assertTrue(any(msg in x for x in p), p)
                self.assertFalse(R.parse(d).ok)
                self.assertFalse(R.allowed(d, freq_hz=F, mode="CW", power_w=1, temp_c=20)["ok"])

    def test_overlapping_entries_with_common_mode(self):
        d = doc()
        e = copy.deepcopy(d["entries"][0]); e["f_min_hz"] = 146e6; e["f_max_hz"] = 148e6
        d["entries"].append(e)                   # touches at 146 MHz: overlap
        self.assertIn("rating: entries 0 and 1 overlap in frequency and mode", R.check(d))
        e["modes"] = ["SSB"]                     # other mode: fine
        self.assertEqual(R.check(d), [])

    def test_schema_mirrors_check(self):
        sch = json.loads(SCHEMA.read_text())
        self.assertEqual(set(sch["properties"]), R._TOP)
        self.assertEqual(set(sch["required"]), R._REQUIRED)
        ent = sch["properties"]["entries"]["items"]
        self.assertEqual(set(ent["properties"]), R._ENTRY)
        self.assertEqual(set(ent["required"]), R._ENTRY_REQUIRED)
        self.assertEqual(ent["properties"]["modes"]["items"]["enum"], list(R.MODES))
        self.assertEqual(sch["properties"]["status"]["enum"], list(R.STATUSES))
        self.assertEqual(sch["properties"]["format"]["const"], R.FORMAT)


class AllowedTests(unittest.TestCase):
    def test_within_design_rating_ok_but_not_measured(self):
        a = ask(doc())
        self.assertEqual((a["ok"], a["limit_w"], a["status"], a["measured"]),
                         (True, 10.0, "design", False))
        self.assertTrue(any("not measured" in x for x in a["reasons"]))

    def test_measured_rating(self):
        d = doc(); d["status"] = "measured"; d["evidence"] = "#191 bench log"
        a = ask(d)
        self.assertEqual((a["ok"], a["measured"], a["reasons"]), (True, True, []))
        self.assertFalse(ask(d, power_w=11)["measured"])

    def test_boundaries(self):
        d = doc()
        self.assertTrue(ask(d, power_w=10)["ok"])
        self.assertFalse(ask(d, power_w=10.0001)["ok"])
        self.assertTrue(ask(d, freq_hz=144e6)["ok"])
        self.assertTrue(ask(d, freq_hz=146e6)["ok"])
        self.assertFalse(ask(d, freq_hz=143.999999e6)["ok"])
        self.assertFalse(ask(d, freq_hz=146.000001e6)["ok"])
        self.assertTrue(ask(d, temp_c=-10)["ok"])
        self.assertTrue(ask(d, temp_c=50)["ok"])
        self.assertFalse(ask(d, temp_c=50.1)["ok"])
        self.assertFalse(ask(d, temp_c=-10.1)["ok"])
        self.assertTrue(ask(d, pep_w=12)["ok"])
        self.assertFalse(ask(d, pep_w=12.1)["ok"])
        self.assertEqual(ask(d)["pep_limit_w"], 12.0)
        self.assertIsNone(ask(d, temp_c=None)["pep_limit_w"])

    def test_pep_without_pep_rating_uses_max_w(self):
        d = doc(); del d["entries"][0]["max_pep_w"]
        self.assertTrue(ask(d, pep_w=10)["ok"])
        self.assertFalse(ask(d, pep_w=11)["ok"])
        self.assertFalse(ask(d, power_w=5, pep_w=4)["ok"])    # PEP below average

    def test_derating(self):
        d = doc(); d["entries"][0]["derating"] = {"knee_c": 30, "w_per_c": 0.25}
        a = ask(d, temp_c=30)
        self.assertEqual((a["ok"], a["limit_w"]), (True, 10.0))
        a = ask(d, temp_c=40, power_w=7.5)
        self.assertEqual((a["ok"], a["limit_w"], a["pep_limit_w"]), (True, 7.5, 9.0))
        self.assertFalse(ask(d, temp_c=40, power_w=7.6)["ok"])
        self.assertTrue(ask(d, temp_c=40, power_w=5, pep_w=9)["ok"])    # 12 * 0.75
        self.assertFalse(ask(d, temp_c=40, power_w=5, pep_w=9.1)["ok"])
        a = ask(d, temp_c=None)
        self.assertFalse(a["ok"])
        self.assertIn("temperature required", a["reasons"][0])
        d["entries"][0]["derating"]["w_per_c"] = 1.0
        a = ask(d, temp_c=40, power_w=0)
        self.assertEqual((a["ok"], a["limit_w"]), (False, 0.0))

    def test_missing_temperature_is_denied(self):
        a = ask(doc(), temp_c=None)
        self.assertFalse(a["ok"])
        self.assertIn("temperature required", a["reasons"][0])

    def test_duty(self):
        d = doc(); d["entries"][0]["duty"] = {"max": 0.5, "period_s": 600}
        a = ask(d)
        self.assertFalse(a["ok"])
        self.assertTrue(any("duty cycle required" in x for x in a["reasons"]))
        self.assertTrue(ask(d, duty=0.5)["ok"])
        self.assertFalse(ask(d, duty=0.51)["ok"])
        self.assertTrue(ask(doc())["ok"])                       # max 1: duty not needed

    def test_deny_by_default(self):
        d = doc()
        bad = [
            {"freq_hz": 28e6}, {"freq_hz": float("nan")}, {"freq_hz": float("inf")},
            {"freq_hz": "145e6"}, {"freq_hz": True}, {"freq_hz": None}, {"freq_hz": 0},
            {"mode": "SSB"}, {"mode": "cw"}, {"mode": None},
            {"power_w": float("nan")}, {"power_w": float("inf")}, {"power_w": -1},
            {"power_w": "5"}, {"power_w": None}, {"power_w": 10 ** 400},
            {"pep_w": float("nan")}, {"duty": 0}, {"duty": 1.5}, {"duty": float("nan")},
            {"temp_c": float("nan")}, {"temp_c": float("inf")}, {"temp_c": "20"},
        ]
        for kw in bad:
            with self.subTest(**{k: repr(v) for k, v in kw.items()}):
                a = ask(d, **kw)
                self.assertFalse(a["ok"])
                self.assertFalse(a["measured"])
                self.assertTrue(a["reasons"])

    def test_no_rating_denies(self):
        for r in (None, {}, "x", R.Rating(), R.Rating(problems=("bad",)), R.load("")):
            with self.subTest(r=repr(r)):
                a = R.allowed(r, freq_hz=F, mode="CW", power_w=1, temp_c=20)
                self.assertEqual((a["ok"], a["limit_w"]), (False, None))
                self.assertIn("no valid rating", a["reasons"])


class LoadTests(unittest.TestCase):
    def test_bad_files_give_no_entries(self):
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            (t / "nan.json").write_text(json.dumps(doc()).replace("10,", "NaN,", 1))
            (t / "broken.json").write_text("{")
            (t / "bad.json").write_text(json.dumps({"format": "x"}))
            (t / "big.json").write_text(" " * (R.MAX_BYTES + 1))
            (t / "good.json").write_text(json.dumps(doc()))
            os.symlink(t / "good.json", t / "link.json")
            for name in ("nan.json", "broken.json", "bad.json", "big.json", "link.json",
                         "missing.json"):
                with self.subTest(name=name):
                    r = R.load(t / name)
                    self.assertFalse(r.ok)
                    self.assertEqual(r.entries, ())
                    self.assertTrue(r.problems)
            self.assertFalse(R.load(t).ok)                       # a directory
            self.assertTrue(R.load(t / "good.json").ok)


if __name__ == "__main__":
    unittest.main()
