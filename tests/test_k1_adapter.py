# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""BORG K1 Adapter V1.1 wiring (#6): consistency of the documented design only.
Passing says nothing about the physical adapter."""
import json
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg.board import check, errors, load_profile  # noqa: E402

WIRING = json.loads((ROOT / "hardware/boards/examples/borg-k1-adapter-v1.1.wiring.json").read_text())
DOC = (ROOT / "hardware/adapters/borg-k1-adapter-v1.1.md").read_text()
PINS = json.loads((ROOT / WIRING["controller"]["pins"]).read_text())
PROFILE = load_profile(ROOT / "hardware/boards/esp32-classic-4m-ufl.v1.json")
PLAN = {"GELB", "GRUEN", "BLAU", "ROT", "BRAUN", "WEISS/GRUEN", "WEISS/GELB", "WEISS/BRAUN"}


class K1AdapterTests(unittest.TestCase):
    def test_pins_pass_the_board_check(self):
        self.assertEqual(errors(check(PROFILE, PINS)), [])

    def test_every_plan_wire_is_defined_once(self):
        colours = [w["colour"] for w in WIRING["wires"]]
        self.assertEqual(sorted(colours), sorted(PLAN))

    def test_wire_ends(self):
        by = {w["colour"]: w for w in WIRING["wires"]}
        self.assertFalse(by["GELB"]["connect"])
        self.assertNotIn("gpio", by["GELB"])
        self.assertEqual((by["BLAU"]["gpio"], by["BRAUN"]["gpio"]), (27, 35))
        for c in ("WEISS/GRUEN", "WEISS/GELB", "WEISS/BRAUN"):
            self.assertEqual((by[c]["contact"], by[c]["signal"]), ("2.5 mm sleeve", "GND"))
        self.assertNotIn("GND", by["BLAU"]["end"])        # 3.5 mm sleeve never on ground

    def test_gpios_match_the_pin_assignment(self):
        by_name = {s["name"]: s["gpio"] for s in PINS["signals"]}
        for w in WIRING["wires"]:
            if "gpio" in w:
                self.assertEqual(by_name[w["pin_signal"]], w["gpio"], w["colour"])
        self.assertEqual(len(PINS["signals"]), 2)          # audio is not on the ESP32

    def test_ptt_rules(self):
        ptt = next(s for s in PINS["signals"] if s["name"] == "ptt_uart_tx")
        self.assertEqual((ptt["safety_class"], ptt["inactive_level"]), ("tx", "high"))
        rx = next(s for s in PINS["signals"] if s["name"] == "radio_txd")
        self.assertIn(rx["gpio"], [34, 35, 36, 37, 38, 39])  # input only: cannot drive
        p = WIRING["ptt"]
        # Promise only what the hardware holds (review of #123).
        hw = " ".join(p["inactive_by_hardware"])
        for word in ("crash", "network", "host"):
            self.assertNotIn(word, hw)
        self.assertTrue(any("watchdog" in s for s in p["inactive_requires_firmware"]))
        # A host failure removes the ESP32's power: no firmware can hold PTT off (review of #123).
        fw = " ".join(p["inactive_requires_firmware"])
        self.assertNotIn("host", fw)
        self.assertTrue(any("host failure" in s for s in p["not_inactive"]))
        self.assertTrue(p["operating_rule"].startswith("VOX OFF and TOT at most 180 s"))   # ADR-0013 amendment, #23
        self.assertIn("never unattended", p["operating_rule"])
        self.assertIn("deliberate keying needs a dummy load", p["operating_rule"])

        # The risk is accepted only by the operator's ADR, and everyone reading the data sees it.
        self.assertIn("ADR-0013", WIRING["status"])
        adr = (ROOT / p["accepted_exception"].split(" ")[0]).read_text()
        self.assertIn("accepted by the operator", adr)
        self.assertIn("not fail-safe", (ROOT / "hardware/README.md").read_text().lower().replace("**", ""))
        self.assertIn("TOT", p["limit_in_v1_1"])
        self.assertTrue(any("without power" in s for s in p["not_inactive"]))
        self.assertIn("radio on last", p["operating_rule"])
        self.assertIn("VOX OFF", p["operating_rule"])
        self.assertTrue(any("VOX" in s for s in p["not_inactive"]))
        self.assertIn("operator GO", p["uart_tx"])

    def test_antenna_rule_is_one_rule(self):
        """ADR-0013, adapter doc and wiring data state the same antenna rule and the transmit frequency."""
        adr = (ROOT / "docs/adr/0013-k1-adapter-direct-ptt-exception.md").read_text(encoding="utf-8")
        doc = (ROOT / "hardware/adapters/borg-k1-adapter-v1.1.md").read_text(encoding="utf-8")
        rule = json.loads((ROOT / "hardware/boards/examples/borg-k1-adapter-v1.1.wiring.json").read_text(encoding="utf-8"))["ptt"]["operating_rule"]
        for text in (adr, doc, rule):
            self.assertIn("transmit", text)
            self.assertIn("repeater", text)
        self.assertNotIn("until #30 allows otherwise", doc)
        self.assertNotIn("receive frequency.", adr)
        self.assertIn("renewed the confirmation", adr)

    def test_checklist_does_not_key(self):
        checklist = DOC[DOC.index("## Checklist before the first test"):DOC.index("## Needs a separate")]
        self.assertIn("No step of this checklist keys the radio", checklist)
        self.assertNotIn("ammeter between", checklist)
        self.assertIn("At most 3.3 V", checklist)
        self.assertIn("0. **VOX off and TOT at most 180 s.**", checklist)         # review of #123: VOX keys without PTT
        self.assertIn("**GRÜN:** DC", checklist)
        self.assertIn("plug-in power", checklist)
        self.assertIn("dummy load on the antenna socket", checklist)
        self.assertIn("Never", DOC[DOC.index("## Needs a separate"):])
        self.assertNotIn("antenna off", DOC)
        self.assertNotIn("antenna removed or", DOC)
        self.assertIn("SPDX-License-Identifier: CC-BY-SA-4.0", DOC.splitlines()[1])  # LICENSING.md as decided in #3

    def test_status_is_not_an_acceptance(self):
        self.assertIn("not measured", WIRING["status"])
        self.assertIn("not measured", PINS["status"])


if __name__ == "__main__":
    unittest.main()
