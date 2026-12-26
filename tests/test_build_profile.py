# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Build profile against board profile and partition table (#22). No build, no device."""
import json
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from borg import build_profile as bp  # noqa: E402

BUILDS = sorted((ROOT / "hardware" / "builds").glob("*.json"))
EXAMPLE = ROOT / "hardware" / "builds" / "borg-node-esp32-classic-ota.json"


def build(**changes):
    d = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    d.update(changes)
    return d


def problems(doc, root=None):
    return " | ".join(bp.check(doc, root))


class BuildProfileTests(unittest.TestCase):
    def test_every_committed_build_passes(self):
        self.assertTrue(BUILDS)
        for f in BUILDS:
            with self.subTest(build=f.name):
                self.assertEqual(bp.check(json.loads(f.read_text(encoding="utf-8"))), [])

    def test_summary_budget_unknown_until_built(self):
        s = bp.summary(build())
        self.assertEqual(s, {"smallest_app_slot": 0x1E0000, "budget": "unknown",
                             "verified_on_hardware": False})
        self.assertEqual(bp.summary(build(app_image_bytes=0x100000))["budget"], "fits")

    def test_psram_is_never_assumed(self):
        self.assertIn("only 'present' counts", problems(build(psram="required")))
        self.assertEqual(bp.check(build(psram="optional")), [])
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d)
            shutil.copytree(ROOT / "hardware", root / "hardware")
            f = root / "hardware" / "boards" / "esp32-classic-4m-ufl.v1.json"
            doc = json.loads(f.read_text(encoding="utf-8"))
            doc["psram"] = "present"
            f.write_text(json.dumps(doc), encoding="utf-8")
            self.assertEqual(bp.check(build(psram="required"), root), [])
            doc["psram"] = "Present"
            f.write_text(json.dumps(doc), encoding="utf-8")
            self.assertIn("only 'present' counts", problems(build(psram="required"), root))

    def test_wrong_board_or_target(self):
        self.assertIn("does not match the board chip", problems(build(target="esp32s3")))
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d)
            shutil.copytree(ROOT / "hardware", root / "hardware")
            f = root / "hardware" / "boards" / "esp32-classic-4m-ufl.v1.json"
            doc = json.loads(f.read_text(encoding="utf-8"))
            doc["chip"]["model"] = "ESP32-H2"
            f.write_text(json.dumps(doc), encoding="utf-8")
            self.assertIn("does not match the board chip", problems(build(), root))
        self.assertIn("must name a profile", problems(build(board_profile="HELTEC-V3")))
        self.assertIn("must name a profile", problems(build(board_profile=["x"])))
        self.assertIn("target must be", problems(build(target="esp8266")))
        for model, target in (("ESP32-D0WD-V3", "esp32"), ("ESP32-S3", "esp32s3"),
                              ("esp32-c3", "esp32c3"), ("ESP32-S2FH4", "esp32s2"),
                              ("ESP8266", None), (None, None),
                              # review of #101: unknown variants never fall back to esp32
                              ("ESP32-H2", None), ("ESP32-C2", None), ("ESP32-C5", None),
                              ("ESP32-P4", None), ("ESP32-", None), ("ESP32-PICO-V3-02", "esp32"),
                              ("ESP32-U4WDH", "esp32"), ("ESP32-D0WDQ6", "esp32"),
                              # second review of #101: a digit after the prefix is another chip
                              ("ESP32-C61", None), ("ESP32-S31", None), ("ESP32-C3FH4", "esp32c3"),
                              ("ESP32-S3R8", "esp32s3"), ("ESP32-D0WDR2-V3", "esp32")):
            self.assertEqual(bp.chip_target(model), target)

    def test_app_budget_uses_partition_check(self):
        self.assertEqual(bp.check(build(app_image_bytes=0x1B0000)), [])
        self.assertIn("plus 10 % reserve", problems(build(app_image_bytes=0x1C0000)))
        for bad in (0, -1, True, "1M", 1.5):
            with self.subTest(app_image_bytes=bad):
                self.assertIn("app_image_bytes must be", problems(build(app_image_bytes=bad)))

    def test_partition_table_path(self):
        for bad in ("/etc/passwd.csv", "../outside.csv", "hardware/../../x.csv", "a\\b.csv",
                    "hardware/boards/examples/esp32-classic-4m-ota.partitions.txt", 5,
                    "x" * 197 + ".csv"):
            with self.subTest(path=str(bad)[:30]):
                self.assertIn("relative .csv path", problems(build(partition_table=bad)))
        self.assertIn("cannot be read", problems(build(partition_table="hardware/missing.csv")))
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d)
            shutil.copytree(ROOT / "hardware", root / "hardware")
            t = root / "hardware" / "boards" / "examples" / "esp32-classic-4m-ota.partitions.csv"
            t.write_text(t.read_text(encoding="utf-8").replace("0x3D0000, 0x10000", "0x3F0000, 0x20000"))
            self.assertIn("partition_table: coredump: ends at", problems(build(), root))

    def test_structure(self):
        cases = [
            (build(schema="x"), "schema must be"),
            (build(version=1.0), "schema must be"),
            (build(id="Borg Node"), "id must be"),
            (build(status="accepted"), "status must be"),
            (build(psram="yes"), "psram must be"),
            (build(extra=1), "unknown field 'extra'"),
        ]
        for doc, expect in cases:
            with self.subTest(expect=expect):
                self.assertIn(expect, problems(doc))
        d = build()
        del d["psram"]
        self.assertIn("missing field 'psram'", problems(d))

    def test_wrong_types_get_their_own_message(self):
        msg = problems(build(psram=["required"], status={}, target=["esp32"]))
        for expect in ("psram must be", "status must be", "target must be"):
            self.assertIn(expect, msg)
        self.assertNotIn("could not be checked", msg)
        self.assertNotIn("could not be checked", problems(build(partition_table=["a.csv"])))

    def test_symlink_out_of_repository_refused(self):
        with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as outside:
            root = pathlib.Path(d)
            shutil.copytree(ROOT / "hardware", root / "hardware")
            target = pathlib.Path(outside) / "t.csv"
            target.write_text((ROOT / "hardware" / "boards" / "examples" /
                               "esp32-classic-4m-ota.partitions.csv").read_text(encoding="utf-8"),
                              encoding="utf-8")
            (root / "hardware" / "link.csv").symlink_to(target)
            self.assertIn("relative .csv path", problems(build(partition_table="hardware/link.csv"), root))
            self.assertEqual(bp.check(build(), root), [])

    def test_board_profile_validated_and_unique(self):
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d)
            shutil.copytree(ROOT / "hardware", root / "hardware")
            boards = root / "hardware" / "boards"
            f = boards / "esp32-classic-4m-ufl.v1.json"
            good = f.read_text(encoding="utf-8")
            (boards / "copy.v1.json").write_text(good, encoding="utf-8")
            self.assertEqual(bp.check(build(), root),
                             ["board_profile ESP32-CLASSIC-4M-UFL is defined in 2 files: "
                              "copy.v1.json, esp32-classic-4m-ufl.v1.json"])
            (boards / "copy.v1.json").write_text("{ broken", encoding="utf-8")
            self.assertEqual(bp.check(build(), root),
                             ["board profile file copy.v1.json cannot be read or parsed"])
            (boards / "copy.v1.json").unlink()
            doc = json.loads(good)
            del doc["evidence"]
            f.write_text(json.dumps(doc), encoding="utf-8")
            self.assertIn("board profile esp32-classic-4m-ufl.v1.json is invalid", problems(build(), root))

    def test_summary_refuses_unchecked_input(self):
        with self.assertRaises(ValueError):
            bp.summary(build(app_image_bytes=0x1C0000))
        with self.assertRaises(ValueError):
            bp.summary(build(psram="required"))

    def test_never_raises(self):
        for bad in (None, [], "x", {"board_profile": {}}, {"psram": []}, {"target": {}}):
            with self.subTest(bad=repr(bad)[:20]):
                self.assertTrue(bp.check(bad))
        with mock.patch.object(bp, "_check", side_effect=RuntimeError):
            self.assertEqual(bp.check(build()), ["build could not be checked: RuntimeError"])

    def test_cli(self):
        run = lambda *a: subprocess.run([sys.executable, "-I", str(ROOT / "tools" / "check_build.py"),
                                         *map(str, a)], capture_output=True, text=True, timeout=60)
        r = run(*BUILDS)
        self.assertEqual(r.returncode, 0)
        self.assertIn("verified on hardware: no", r.stdout)
        with tempfile.TemporaryDirectory() as d:
            f = pathlib.Path(d) / "b.json"
            f.write_text(json.dumps(build(psram="required")), encoding="utf-8")
            self.assertEqual(run(f).returncode, 1)
            self.assertEqual(run(pathlib.Path(d) / "missing.json").returncode, 2)
        self.assertEqual(run().returncode, 2)


if __name__ == "__main__":
    unittest.main()
