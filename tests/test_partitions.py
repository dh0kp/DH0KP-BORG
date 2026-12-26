# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Partition table check against the board profile (#22). Text only, no device."""
import json
import pathlib
import subprocess
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from borg import partitions as pt  # noqa: E402

PROFILE_PATH = ROOT / "hardware" / "boards" / "esp32-classic-4m-ufl.v1.json"
TABLE_PATH = ROOT / "hardware" / "boards" / "examples" / "esp32-classic-4m-ota.partitions.csv"
PROFILE = json.loads(PROFILE_PATH.read_text())
TABLE = TABLE_PATH.read_text()


def problems(text, **kw):
    return " | ".join(pt.check(text, PROFILE, **kw))


def edit(old, new):
    assert TABLE.count(old) == 1, old
    return TABLE.replace(old, new)


class PartitionTests(unittest.TestCase):
    def test_example_passes_and_is_not_hardware_verified(self):
        self.assertEqual(pt.check(TABLE, PROFILE), [])
        s = pt.summary(TABLE)
        self.assertEqual(s["app_slots"], {"ota_0": 0x1E0000, "ota_1": 0x1E0000})
        self.assertTrue(s["ota"])
        self.assertFalse(s["verified_on_hardware"])

    def test_sizes(self):
        self.assertEqual(pt.parse_size("0x1000"), 4096)
        self.assertEqual(pt.parse_size("24K"), 24 * 1024)
        self.assertEqual(pt.parse_size("1M"), 1 << 20)
        self.assertEqual(pt.parse_size("4096"), 4096)
        for bad in ("", "1G", "0x", "-1", "1.5M", None):
            self.assertIsNone(pt.parse_size(bad))

    def test_layout_rules(self):
        cases = [
            (edit("coredump, 0x3D0000, 0x10000,", "coredump, 0x3F0000, 0x20000,"), "beyond the 4 MiB"),
            (edit("nvs,      0x9000,", "nvs,      0x8000,"), "starts below 0x9000"),
            (edit("ota_1,    0x1F0000,", "ota_1,    0x1E8000,"), "not aligned to 0x10000"),
            (edit("phy,      0xf000,", "phy,      0xf800,"), "not aligned to 0x1000"),
            (edit("nvs,      0x9000,   0x4000,", "nvs,      0x9000,   0x4800,"), "overlap"),
            (edit("nvs,      0x9000,   0x4000,", "nvs,      0x9000,   0x3800,"), "not a multiple"),
            (edit("nvs,      0x9000,", "nvs,      ,"), "offset must be given"),
            (edit("0x4000,", "0,"), "size must be a positive"),
            (edit("phy_init,   data, phy,", "nvs,   data, phy,"), "name appears twice"),
            (edit("data, coredump,", "data, littlefs2,"), "unknown data subtype"),
            (edit("app,  ota_1,", "app,  ota_16,"), "unknown app subtype"),
            (edit("data, nvs,", "blob, nvs,"), "type must be app or data"),
            (edit("0x10000,\n", "0x10000, secret\n"), "unknown flags"),
            (edit("nvs,        data", "nvs_with_a_long_name, data"), "name must be"),
            (edit("nvs,        data", "nvs_ääääääää, data"), "16 bytes"),   # 12 chars, 20 bytes
            (TABLE + "x,y\n", "expected 5 or 6 columns"),
            ("# nothing\n", "no entries"),
        ]
        for text, expect in cases:
            with self.subTest(expect=expect):
                self.assertIn(expect, problems(text))

    def test_ota_rules(self):
        one_slot = "\n".join(ln for ln in TABLE.splitlines() if not ln.startswith("ota_1"))
        self.assertIn("needs ota_0 and ota_1", problems(one_slot))
        self.assertIn("differ in size", problems(
            edit("ota_1,    0x1F0000, 0x1E0000,", "ota_1,    0x1F0000, 0x1D0000,")))
        self.assertIn("otadata must be 0x2000", problems(
            edit("ota,      0xd000,   0x2000,", "ota,      0xd000,   0x1000,")))
        no_otadata = "\n".join(ln for ln in TABLE.splitlines() if not ln.startswith("otadata"))
        self.assertIn("exactly one otadata", problems(no_otadata))
        self.assertIn("appears twice", problems(edit("app,  ota_1,", "app,  ota_0,")))
        factory = ("nvs, data, nvs, 0x9000, 0x6000,\nphy_init, data, phy, 0xf000, 0x1000,\n"
                   "factory, app, factory, 0x10000, 1M,\n")
        self.assertEqual(pt.check(factory, PROFILE), [])
        self.assertIn("otadata without OTA", problems(factory + "otadata, data, ota, 0x110000, 0x2000,\n"))
        self.assertIn("no app partition", problems("nvs, data, nvs, 0x9000, 0x6000,\n"))

    def test_app_budget(self):
        self.assertEqual(pt.check(TABLE, PROFILE, app_size=0x1B0000), [])   # 1.65 MiB + 10 % fits
        self.assertIn("plus 10 % reserve", problems(TABLE, app_size=0x1C0000))
        self.assertEqual(pt.check(TABLE, PROFILE, app_size=0x1C0000, reserve=0.05), [])
        self.assertIn("app_size must be", problems(TABLE, app_size=-1))
        self.assertIn("app_size must be", problems(TABLE, app_size=True))
        self.assertIn("reserve must be", problems(TABLE, reserve=1.5))
        self.assertIn("reserve must be", problems(TABLE, reserve=True))
        self.assertIn("reserve must be", problems(TABLE, reserve=False))   # would mean 0 %
        self.assertEqual(pt.check(edit("data, coredump,", "data, esphttpd,"), PROFILE), [])

    def test_profile_flash_size_used(self):
        small = dict(PROFILE, flash=dict(PROFILE["flash"], size_mib=2))
        self.assertIn("beyond the 2 MiB", " | ".join(pt.check(TABLE, small)))
        self.assertEqual(pt.check(TABLE, {"flash": {}}), ["profile has no flash.size_mib"])
        for bad in (True, -4, 0, 4.0):
            with self.subTest(size_mib=bad):
                self.assertEqual(pt.check(TABLE, {"flash": {"size_mib": bad}}),
                                 ["profile has no flash.size_mib"])

    def test_never_raises(self):
        for text, prof in ((None, PROFILE), (TABLE, None), ("a,b,c,d,e,f,g\n", PROFILE),
                           ("x" * 70000, PROFILE), ('"\n', PROFILE), (TABLE, {"flash": []})):
            with self.subTest(text=repr(text)[:20]):
                self.assertTrue(pt.check(text, prof))
        from unittest import mock
        with mock.patch.object(pt, "_check", side_effect=RuntimeError):
            self.assertEqual(pt.check(TABLE, PROFILE), ["table could not be checked: RuntimeError"])

    def test_cli(self):
        run = lambda *a: subprocess.run([sys.executable, "-I", str(ROOT / "tools" / "check_partitions.py"),
                                         *map(str, a)], capture_output=True, text=True, timeout=60)
        r = run(PROFILE_PATH, TABLE_PATH)
        self.assertEqual(r.returncode, 0)
        self.assertIn("verified on hardware: no", r.stdout)
        self.assertEqual(run(PROFILE_PATH, TABLE_PATH, "0x1C0000").returncode, 1)
        self.assertEqual(run(PROFILE_PATH).returncode, 2)
        self.assertEqual(run(PROFILE_PATH, TABLE_PATH, "zwei").returncode, 2)
        self.assertEqual(run(PROFILE_PATH, TABLE_PATH, "0").returncode, 2)
        self.assertEqual(run(PROFILE_PATH, TABLE_PATH, "-1").returncode, 2)
        self.assertEqual(run(PROFILE_PATH, ROOT / "missing.csv").returncode, 2)

    def test_no_device_access(self):
        src = (ROOT / "src" / "borg" / "partitions.py").read_text()
        for word in ("serial", "esptool", "/dev/", "subprocess", "socket", "open("):
            self.assertNotIn(word, src)


if __name__ == "__main__":
    unittest.main()
