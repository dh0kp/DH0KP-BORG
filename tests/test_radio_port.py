# SPDX-License-Identifier: GPL-3.0-or-later
"""Radio port descriptors (#7): a signal is verified only with a measurement behind it.
Passing says nothing about the radio itself."""
import json
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
PORTS = sorted((ROOT / "hardware/radios").glob("*.port.json"))
STATUS = {"unverified", "reported", "verified"}
MEAS = {"pin", "quantity", "value", "condition", "instrument", "date", "by"}


class RadioPortTests(unittest.TestCase):
    def test_there_is_a_descriptor(self):
        self.assertTrue(PORTS)

    def test_descriptors(self):
        for f in PORTS:
            with self.subTest(f.name):
                d = json.loads(f.read_text())
                self.assertEqual(d["schema"], "borg.radio-port.v1")
                self.assertIn(d["connector"]["status"], STATUS)
                meas = d["measurements"]
                for m in meas:
                    self.assertEqual(set(m), MEAS)
                measured = {m["pin"] for m in meas}
                for s in d["signals"]:
                    self.assertIn(s["status"], STATUS)
                    self.assertNotIn("connect", s)                # descriptors never wire anything
                    if s["status"] == "verified":
                        self.assertIsNotNone(s["pin"])
                        self.assertIn(s["pin"], measured)

    def test_ts700g_plan_is_unmeasured(self):
        d = json.loads((ROOT / "hardware/radios/borg-002-ts700g-vox.port.json").read_text())
        self.assertEqual(d["measurements"], [])
        self.assertNotIn("verified", {s["status"] for s in d["signals"]})
        doc = (ROOT / "docs/radio/ts700g-vox-plan.md").read_text()
        self.assertIn("borg-002-ts700g-vox.port.json", doc)


if __name__ == "__main__":
    unittest.main()
