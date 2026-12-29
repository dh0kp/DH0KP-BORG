# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Station guard profiles (#5)."""
import contextlib
import copy
import io
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg import guard_profile  # noqa: E402

EXAMPLE = ROOT / "contracts/station/guard-profile.k1-adapter.example.json"


class ProfileTests(unittest.TestCase):
    def setUp(self):
        self.doc = guard_profile.load(EXAMPLE)

    def test_example_is_consistent(self):
        self.assertEqual(guard_profile.check(self.doc), [])

    def test_tx_timeout_at_radio_tot_is_rejected(self):
        d = copy.deepcopy(self.doc)
        d["tx"]["tx_timeout_s"] = d["radio_tot_s"]
        self.assertTrue(any("radio TOT" in e for e in guard_profile.check(d)))

    def test_assumed_values_need_a_source(self):
        d = copy.deepcopy(self.doc)
        del d["sources"]["radio_tot_s"]
        self.assertTrue(any("needs an entry in sources" in e for e in guard_profile.check(d)))
        d = copy.deepcopy(self.doc)
        d["radio_tot_s"] = None
        self.assertTrue(any("radio_tot_s: required with tx" in e for e in guard_profile.check(d)))

    def test_shape_errors(self):
        for change, text in [
            (lambda d: d.update(format="x"), "format/version"),
            (lambda d: d.update(extra=1), "extra: unknown key"),
            (lambda d: d["tx"].update(tx_timeout_s="14"), "must be a finite number"),
            (lambda d: d["tx"].update(lockout_on_tx_timeout=1), "true or false"),
            (lambda d: d["tx"].update(tx_timeout_s=0), "must be > 0"),
            (lambda d: d["tx"].update(ptt=1), "tx.ptt: unknown key"),
            (lambda d: d.update(tick_s=True), "tick_s"),
            (lambda d: d.update(station="a b"), "station"),
            (lambda d: (d.pop("tx"), d.pop("radio_tot_s")), "needs tx or motor"),
        ]:
            d = copy.deepcopy(self.doc)
            change(d)
            with self.subTest(text):
                self.assertTrue(any(text in e for e in guard_profile.check(d)), guard_profile.check(d))

    def test_infinity_and_nan_are_refused(self):
        import json
        import tempfile
        for field, where in (("radio_tot_s", None), ("arm_timeout_s", "tx")):
            d = copy.deepcopy(self.doc)
            (d[where] if where else d)[field] = float("inf")
            with self.subTest(field):
                self.assertTrue(guard_profile.check(d), "inf must not pass")
        d = copy.deepcopy(self.doc)
        d["tx"]["tx_timeout_s"] = float("nan")
        self.assertTrue(guard_profile.check(d))
        with tempfile.TemporaryDirectory() as t:
            p = pathlib.Path(t) / "p.json"
            p.write_text(json.dumps(self.doc).replace('"radio_tot_s": 180', '"radio_tot_s": Infinity'))
            with self.assertRaises(ValueError):
                guard_profile.load(p)

    def test_huge_integer_is_an_error_not_a_crash(self):
        d = copy.deepcopy(self.doc)
        d["tick_s"] = 10 ** 400
        self.assertIn("tick_s: required number > 0", guard_profile.check(d))
        d = copy.deepcopy(self.doc)
        d["radio_tot_s"] = 10 ** 400
        self.assertTrue(any("radio_tot_s" in e for e in guard_profile.check(d)))

    def test_null_section_is_an_error(self):
        d = copy.deepcopy(self.doc)
        d["tx"] = None
        self.assertIn("tx: must be an object", guard_profile.check(d))

    def test_sources_keys_and_printable_names(self):
        d = copy.deepcopy(self.doc)
        d["sources"]["radio_tot"] = "typo"
        self.assertIn("sources.radio_tot: not a profile field", guard_profile.check(d))
        d = copy.deepcopy(self.doc)
        d["\x1b[31mx"] = 1
        self.assertTrue(any(e.startswith("'\\x1b") for e in guard_profile.check(d)), guard_profile.check(d))

    def test_motor_profile(self):
        d = {"format": "borg.guard-profile", "version": "0.1", "station": "rotor-sim",
             "tick_s": 0.5, "motor": {"motion_timeout_s": 90}, "motor_full_turn_s": 60,
             "sources": {"motor_full_turn_s": "assumed for the test"}}
        self.assertEqual(guard_profile.check(d), [])
        d["motor_full_turn_s"] = 50
        self.assertTrue(any("full-turn" in e for e in guard_profile.check(d)))

    def test_tool(self):
        sys.path.insert(0, str(ROOT / "tools"))
        self.addCleanup(sys.path.remove, str(ROOT / "tools"))
        import check_guard_profile
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(check_guard_profile.main([str(EXAMPLE)]), 0)
            self.assertEqual(check_guard_profile.main([str(EXAMPLE) + ".missing"]), 1)
            import tempfile
            with tempfile.TemporaryDirectory() as t:
                deep = pathlib.Path(t) / "deep.json"
                deep.write_text("[" * 100000 + "]" * 100000)
                self.assertEqual(check_guard_profile.main([str(deep)]), 1)
        self.assertIn("not a release", out.getvalue())


if __name__ == "__main__":
    unittest.main()
