# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""BORG K1 Adapter V1.0 wiring (#6): consistency of the documented design only.
Passing says nothing about the physical adapter."""
import json
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg.board import check, errors, load_profile  # noqa: E402

WIRING = json.loads((ROOT / "hardware/adapters/borg-k1-adapter-v1.0.json").read_text())
PINS = json.loads((ROOT / WIRING["controller"]["pins"]).read_text())
PROFILE = load_profile(ROOT / "hardware/boards/esp32-classic-4m-ufl.v1.json")
HANDOVER = {"GELB", "GRUEN", "WEISS/GELB", "ROT", "BRAUN", "BLAU", "WEISS/GRUEN", "WEISS/BRAUN"}


class K1AdapterTests(unittest.TestCase):
    def test_pins_pass_the_board_check(self):
        self.assertEqual(errors(check(PROFILE, PINS)), [])

    def test_every_handover_wire_is_defined_once(self):
        colours = [w["colour"] for w in WIRING["wires"]]
        self.assertEqual(len(colours), len(set(colours)))
        self.assertTrue(HANDOVER <= set(colours))
        self.assertTrue(any(c.startswith("SCHIRM") for c in colours))

    def test_not_connected_wires(self):
        off = {w["colour"] for w in WIRING["wires"] if not w["connect"]}
        self.assertTrue({"WEISS/GRUEN", "WEISS/BRAUN"} <= off)
        self.assertNotIn("GELB", off)          # operator correction 2026-12-26: connected
        for w in WIRING["wires"]:
            if not w["connect"]:
                self.assertNotIn("gpio", w)

    def test_gpios_match_the_pin_assignment(self):
        by_name = {s["name"]: s["gpio"] for s in PINS["signals"]}
        for w in WIRING["wires"]:
            if "gpio" in w:
                self.assertEqual(by_name[w["stage"]], w["gpio"], w["colour"])

    def test_ptt_wire_has_no_gpio(self):
        # WEISS/GELB is switched by the optocoupler; no ESP32 pin may touch it.
        w = next(w for w in WIRING["wires"] if w["colour"] == "WEISS/GELB")
        self.assertNotIn("gpio", w)
        self.assertIsNone(w["terminal"])
        self.assertEqual((w["via_stage"], w["driven_by_gpio"]), ("ptt", 27))

    def test_checklist_does_not_key(self):
        doc = (ROOT / "hardware/adapters/borg-k1-adapter-v1.0.md").read_text()
        checklist = doc[doc.index("## Checklist before commissioning"):doc.index("## Needs a separate")]
        self.assertIn("No step of this checklist keys the radio", checklist)
        self.assertNotIn("keys the radio**", checklist)
        self.assertNotIn("ammeter between", checklist)
        self.assertIn("Never", doc[doc.index("## Needs a separate"):])
        # Nowhere may a missing antenna stand in for a load (review of #123).
        self.assertNotIn("antenna off", doc)
        self.assertNotIn("antenna removed or", doc)
        self.assertIn("SPDX-License-Identifier: CERN-OHL-S-2.0", doc.splitlines()[1])

    def test_ptt_rules(self):
        ptt = next(s for s in PINS["signals"] if s["name"] == "ptt")
        self.assertEqual((ptt["safety_class"], ptt["inactive_level"]), ("tx", "low"))
        for state in ("boot", "reset", "USB/power loss", "host or network loss"):
            self.assertIn(state, WIRING["ptt"]["inactive_at"])
        self.assertIn("not in V1.0", WIRING["ptt"]["programming_over_ptt_line"])
        # Only the PTT stage is a tx output; every other signal is audio or an input.
        tx = [s["name"] for s in PINS["signals"] if s.get("safety_class") == "tx"]
        self.assertEqual(tx, ["ptt"])
        for name in ("radio_txd", "radio_vout"):              # input-only: cannot drive
            sig = next(s for s in PINS["signals"] if s["name"] == name)
            self.assertIn(sig["gpio"], [34, 35, 36, 37, 38, 39], name)

    def test_status_is_not_an_acceptance(self):
        self.assertIn("not measured", WIRING["status"])
        self.assertIn("not measured", PINS["status"])


if __name__ == "__main__":
    unittest.main()
