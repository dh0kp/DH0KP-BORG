# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""HQF report contract borg.hqf-report v1 (#22). No firmware, no device."""
import copy
import json
import pathlib
import subprocess
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from borg import hqf  # noqa: E402

EXAMPLE = ROOT / "contracts" / "hqf-examples" / "esp32-classic-sim.json"
# Fabricated fixture values for tests only, not measurements.
BENCH = {
    "contract": "borg.hqf-report", "version": 1, "board_profile": "ESP32-CLASSIC-4M-UFL",
    "module": "BORG-01",
    "firmware": {"version": "0.1.0", "build_hash": "a" * 64},
    "context": {"kind": "bench", "date": "2026-12-26", "ref": "issue #23",
                "hardware_revision": "FIXTURE rev", "test_setup": "FIXTURE setup",
                "log_ref": "FIXTURE log"},
    "tests": [{"id": "chip.detect", "result": "PASS", "measurements": ["FIXTURE: not real"]}],
    "calibration": {"adc_vref_mv": 1121},
}


def sim():
    return json.loads(EXAMPLE.read_text())


def problems(doc):
    return " | ".join(hqf.validate(doc))


class HqfTests(unittest.TestCase):
    def test_example_and_bench_fixture_are_valid(self):
        self.assertEqual(hqf.validate(sim()), [])
        self.assertEqual(hqf.validate(BENCH), [])
        self.assertIn("ESP32-CLASSIC-4M-UFL", hqf.profile_ids())

    def test_summary_is_never_an_acceptance(self):
        s = hqf.summary(sim())
        self.assertEqual(s["counts"], {"FAIL": 0, "PASS": 2, "SKIP": 1, "UNKNOWN": 1})
        self.assertFalse(s["all_pass"])
        self.assertFalse(s["bench_evidence"])
        self.assertFalse(s["acceptance"])
        b = hqf.summary(BENCH)
        self.assertTrue(b["all_pass"] and b["bench_evidence"])
        self.assertFalse(b["acceptance"])

    def test_synthetic_and_real_kept_apart(self):
        d = sim()
        d["context"]["hardware_revision"] = "rev A"
        self.assertIn("bench reports only", problems(d))
        d = sim()
        d["calibration"] = {"adc_vref_mv": 1121}
        self.assertIn("calibration belongs to bench reports only", problems(d))
        for k in ("hardware_revision", "test_setup", "log_ref"):
            d = copy.deepcopy(BENCH)
            del d["context"][k]
            with self.subTest(missing=k):
                self.assertIn(f"context.{k} is required", problems(d))
        d = copy.deepcopy(BENCH)
        del d["tests"][0]["measurements"]
        self.assertIn("a bench PASS needs measurements", problems(d))
        d["tests"][0]["result"] = "FAIL"
        self.assertIn("a bench FAIL needs measurements", problems(d))

    def test_forbidden_content(self):
        for text, what in (("mac 48:af:f3:00:11:22", "MAC address"), ("ab-cd-ef-01-23-45", "MAC"),
                           ("MAC_CRC 0x14", "MAC CRC"), ("/dev/ttyUSB0", "device path"),
                           ("on COM3", "device path"),
                           ("usb-Silicon_Labs_CP2102_0001-if00", "USB serial"),
                           ("serial: 12345", "USB serial"), ("ab" * 40, "raw dump"),
                           ("QUJD" * 25, "raw dump"),
                           # review of #92
                           ("mac 48aff3001122", "MAC address"), ("48af.f300.1122", "MAC address"),
                           ("serial number: 12", "USB serial"), ("Serial-No = 9", "USB serial"),
                           ("chunk " + "ab" * 17, "raw dump"), ("QUJD" * 11, "raw dump"),
                           # review of #93
                           ("usb-Silicon_Labs_CP2102_0001", "USB serial"),
                           ("48 af f3 00 11 22", "MAC address"),
                           ("de ad be ef 00 11 22 33", "raw dump"),
                           ("de-ad-be-ef-00-11-22-33", "raw dump")):
            d = sim()
            d["tests"][0]["detail"] = text[:200]
            with self.subTest(text=text[:30]):
                self.assertIn(what, problems(d))
        d = sim()
        d["tests"][0]["dump"] = "x"
        self.assertIn("unknown field 'dump'", problems(d))
        d = sim()
        d["tests"][0]["detail"] = "x" * 201
        self.assertIn("short non-empty text", problems(d))
        self.assertEqual(hqf.validate(dict(copy.deepcopy(BENCH),
                                           firmware={"version": "1.0.0", "build_hash": "f" * 64})),
                         [])   # a SHA-256 build hash is not a raw dump
        for harmless in ("usb-c cable used", "VBUS 5.02 V, 48 mA", "see #23, run 2026-12-26"):
            d = sim()
            d["tests"][0]["detail"] = harmless
            with self.subTest(harmless=harmless):
                self.assertEqual(hqf.validate(d), [])
        b = copy.deepcopy(BENCH)
        b["tests"][0]["measurements"] = ["m %d" % i for i in range(33)]
        self.assertIn("at most 32", problems(b))
        b["tests"][0]["measurements"] = ["m %d" % i for i in range(32)]
        self.assertEqual(hqf.validate(b), [])

    def test_structure(self):
        cases = [
            (lambda d: d.update(contract="x"), "contract must be"),
            (lambda d: d.update(version=True), "contract must be"),
            (lambda d: d.update(version=1.0), "contract must be"),
            (lambda d: d.update(board_profile="HELTEC-V3"), "board_profile must be"),
            (lambda d: d.update(module="borg-01"), "module must be"),
            (lambda d: d["firmware"].update(version="1.0"), "semantic version"),
            (lambda d: d["firmware"].update(build_hash="ABC"), "build_hash"),
            (lambda d: d["context"].update(kind="lab"), "context.kind"),
            (lambda d: d["context"].update(date="2026-02-30"), "context.date"),
            (lambda d: d["context"].update(ref=""), "context.ref"),
            (lambda d: d.update(tests=[]), "tests must be a list"),
            (lambda d: d["tests"].append(dict(d["tests"][0])), "appears twice"),
            (lambda d: d["tests"][0].update(id="Chip Detect"), "id must look like"),
            (lambda d: d["tests"][0].update(result="OK"), "result must be"),
            (lambda d: d["tests"][2].pop("reason"), "a UNKNOWN needs a reason"),
            (lambda d: d["tests"][3].pop("reason"), "a SKIP needs a reason"),
            (lambda d: d["tests"][0].update(measurements="5 V"), "measurements must be"),
        ]
        for change, expect in cases:
            d = sim()
            change(d)
            with self.subTest(expect=expect):
                self.assertIn(expect, problems(d))
        b = copy.deepcopy(BENCH)
        b["calibration"]["adc_vref_mv"] = 5000
        self.assertIn("adc_vref_mv", problems(b))
        b["calibration"] = {"mac": "x"}
        self.assertIn("unknown field 'mac'", problems(b))

    def test_never_raises(self):
        for bad in (None, [], "x", 5, {"tests": [None, 5]}, {"context": [], "firmware": 3},
                    {"tests": [{"id": ["x"], "result": {"a": 1}}]}, {"board_profile": []},
                    {"board_profile": {}, "context": {"kind": []}}):
            with self.subTest(bad=repr(bad)[:30]):
                self.assertTrue(hqf.validate(bad))

    def test_internal_error_is_reported_not_raised(self):
        from unittest import mock
        with mock.patch.object(hqf, "_validate", side_effect=RuntimeError("boom")):
            self.assertEqual(hqf.validate(sim()), ["report could not be checked: RuntimeError"])

    def test_cli(self):
        run = lambda *a: subprocess.run([sys.executable, "-I", str(ROOT / "tools" / "validate_hqf.py"),
                                         *a], capture_output=True, text=True, timeout=60)
        r = run(str(EXAMPLE))
        self.assertEqual(r.returncode, 0)
        self.assertIn("acceptance: no", r.stdout)
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            bad = pathlib.Path(d) / "bad.json"
            doc = sim()
            doc["tests"][0]["detail"] = "/dev/ttyUSB0"
            bad.write_text(json.dumps(doc))
            self.assertEqual(run(str(bad)).returncode, 1)
            self.assertEqual(run().returncode, 2)
            self.assertEqual(run(str(pathlib.Path(d) / "missing.json")).returncode, 2)


if __name__ == "__main__":
    unittest.main()
