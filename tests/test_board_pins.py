# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Board profile ESP32-CLASSIC-4M-UFL and pin-assignment checks (#22, #23). No hardware."""
import copy
import json
import pathlib
import subprocess
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from borg import board  # noqa: E402

PROFILE = ROOT / "hardware" / "boards" / "esp32-classic-4m-ufl.v1.json"
EXAMPLE = ROOT / "hardware" / "boards" / "examples" / "borg-01-k1-proposal.pins.json"


def assign(*signals, wifi=True):
    return {"profile": "ESP32-CLASSIC-4M-UFL", "wifi": wifi, "signals": list(signals)}


def codes(profile, a):
    return sorted({(x.code, x.gpio) for x in board.errors(board.check(profile, a))},
                  key=lambda t: (t[0], -1 if t[1] is None else t[1]))


PTT = {"name": "ptt", "direction": "out", "safety_class": "tx", "inactive_level": "low"}


class ProfileTests(unittest.TestCase):
    def setUp(self):
        self.p = board.load_profile(PROFILE)

    def test_profile_matches_read_only_evidence_of_23(self):
        self.assertEqual(self.p["chip"]["model"], "ESP32-D0WD-V3")
        self.assertEqual(self.p["chip"]["crystal_mhz"], 40)
        self.assertEqual(self.p["flash"], {"jedec_manufacturer": "0xC4", "jedec_device": "0x6016",
                                           "size_mib": 4})
        self.assertEqual(self.p["psram"], "unknown")
        text = PROFILE.read_text()
        self.assertNotRegex(text, r"(?i)([0-9a-f]{2}:){5}[0-9a-f]{2}")   # no MAC
        self.assertNotIn("/dev/", text)                                  # no local path
        self.assertNotIn(20, self.p["gpios"])
        self.assertEqual(len(self.p["gpios"]), 34)

    def test_reserved_pins_from_23(self):
        cls = {n: set(c["pins"]) for n, c in self.p["pin_classes"].items()}
        self.assertEqual(cls["flash"], set(range(6, 12)))
        self.assertEqual(cls["vdd_sdio_strap"], {12})
        self.assertEqual(cls["psram_unknown"], {16, 17})
        self.assertEqual(cls["strapping"], {0, 2, 5, 15})
        self.assertEqual(cls["input_only"], set(range(34, 40)))
        self.assertEqual(cls["uart0"], {1, 3})

    def test_profile_validation(self):
        bad = copy.deepcopy(self.p)
        bad["pin_classes"]["flash"]["rule"] = "maybe"
        bad["pin_classes"]["x"] = {"rule": "forbidden", "pins": [20], "reason": "r"}
        bad["pin_classes"]["y"] = {"rule": "forbidden", "pins": [4], "reason": ""}
        problems = board.validate_profile(bad)
        self.assertEqual(len(problems), 3, problems)
        self.assertTrue(board.validate_profile({"schema": "x"}))
        for key in ("id", "chip", "flash", "evidence"):
            broken = copy.deepcopy(self.p)
            del broken[key]
            with self.subTest(missing=key):
                self.assertEqual(board.validate_profile(broken), [f"{key} missing"])
        broken = copy.deepcopy(self.p)
        del broken["evidence"]["not_proven"]
        msg = ["evidence needs kind and a non-empty not_proven list"]
        self.assertEqual(board.validate_profile(broken), msg)
        for change in ({"not_proven": []}, {"not_proven": [""]}, {"not_proven": [" "]},
                       {"kind": ""}, {"kind": " "}, {"kind": 1}):
            broken = copy.deepcopy(self.p)
            broken["evidence"].update(change)
            with self.subTest(change=change):
                self.assertEqual(board.validate_profile(broken), msg)
        broken = copy.deepcopy(self.p)
        del broken["evidence"]["kind"]
        self.assertEqual(board.validate_profile(broken), msg)
        # check() itself refuses a broken profile instead of raising KeyError
        broken = copy.deepcopy(self.p)
        del broken["id"]
        found = board.check(broken, {"profile": "x", "wifi": True, "signals": []})
        self.assertEqual([(x.level, x.code) for x in found], [("error", "profile-invalid")])
        blank = copy.deepcopy(self.p)
        blank["pin_classes"]["flash"]["reason"] = "  "
        self.assertEqual(len(board.validate_profile(blank)), 1)
        v2 = dict(copy.deepcopy(self.p), version=2)
        self.assertEqual(board.validate_profile(v2),
                         ["schema must be borg.board-profile version 1"])


class CheckTests(unittest.TestCase):
    def setUp(self):
        self.p = board.load_profile(PROFILE)

    def test_proposal_from_23_passes(self):
        a = json.loads(EXAMPLE.read_text())
        self.assertEqual(board.errors(board.check(self.p, a)), [])

    def test_every_output_states_its_safety_class(self):
        # review of #88: a PTT output without safety_class skipped the safety rule
        s = {"name": "ptt", "gpio": 0, "direction": "out", "strap_checked": True}
        self.assertEqual(codes(self.p, assign(s)), [("safety", 0)])
        self.assertEqual(codes(self.p, assign(dict(s, gpio=21, direction="bidir"))),
                         [("safety", 21)])
        self.assertEqual(codes(self.p, assign(dict(s, gpio=21, safety_class="none"))), [])
        self.assertEqual(codes(self.p, assign({"name": "in", "gpio": 21, "direction": "in"})),
                         [])

    def test_reserve_gpio16_of_the_proposal_is_refused(self):
        a = assign({"name": "radio_data", "gpio": 16, "direction": "in"})
        self.assertEqual(codes(self.p, a), [("reserved", 16)])

    def test_reserved_and_missing_pins(self):
        for g, code in ((6, "reserved"), (11, "reserved"), (12, "reserved"), (1, "reserved"),
                        (3, "reserved"), (17, "reserved"), (20, "no-such-gpio"),
                        (40, "no-such-gpio"), (True, "no-such-gpio")):
            with self.subTest(gpio=g):
                a = assign({"name": "s", "gpio": g, "direction": "in"})
                self.assertIn(code, [c for c, _ in codes(self.p, a)])

    def test_ptt_never_on_strapping_or_boot_pins(self):
        for g in (0, 2, 5, 14, 15):
            for safety in ("tx", "actuator"):
                with self.subTest(gpio=g, safety=safety):
                    s = dict(PTT, gpio=g, safety_class=safety, strap_checked=True)
                    self.assertIn(("safety", g), codes(self.p, assign(s)))
        self.assertEqual(codes(self.p, assign(dict(PTT, gpio=27))), [])
        self.assertEqual(codes(self.p, assign(dict(PTT, gpio=4))), [])

    def test_ptt_must_be_output_with_inactive_level(self):
        self.assertIn(("safety", 27), codes(self.p, assign(dict(PTT, gpio=27, direction="in"))))
        s = dict(PTT, gpio=27)
        del s["inactive_level"]
        self.assertIn(("safety", 27), codes(self.p, assign(s)))
        self.assertIn(("input-only", 34), codes(self.p, assign(dict(PTT, gpio=34))))

    def test_strapping_pin_needs_explicit_check(self):
        s = {"name": "led", "gpio": 2, "direction": "out", "safety_class": "none"}
        self.assertEqual(codes(self.p, assign(s)), [("strapping", 2)])
        self.assertEqual(codes(self.p, assign(dict(s, strap_checked=True))), [])
        self.assertEqual(codes(self.p, assign(dict(s, strap_checked="yes"))), [("strapping", 2)])

    def test_input_only_adc_dac_and_wifi(self):
        self.assertEqual(codes(self.p, assign({"name": "x", "gpio": 35, "direction": "out",
                                               "safety_class": "none"})),
                         [("input-only", 35)])
        self.assertEqual(codes(self.p, assign({"name": "x", "gpio": 35, "direction": "in",
                                               "pull": "up"})), [("input-only", 35)])
        adc2 = {"name": "x", "gpio": 26, "direction": "in", "function": "adc"}
        self.assertEqual(codes(self.p, assign(adc2)), [("adc2-wifi", 26)])
        self.assertEqual(codes(self.p, assign(adc2, wifi=False)), [])
        no_wifi_flag = {"profile": "ESP32-CLASSIC-4M-UFL", "signals": [adc2]}
        self.assertIn(("adc2-wifi", 26), codes(self.p, no_wifi_flag))   # unknown = Wi-Fi on
        self.assertEqual(codes(self.p, assign({"name": "x", "gpio": 23, "direction": "in",
                                               "function": "adc"})), [("adc", 23)])
        self.assertEqual(codes(self.p, assign({"name": "x", "gpio": 27, "direction": "out",
                                               "function": "dac", "safety_class": "none"})), [("dac", 27)])
        self.assertEqual(codes(self.p, assign({"name": "x", "gpio": 26, "direction": "in",
                                               "function": "dac"})), [("dac", 26)])

    def test_duplicates_and_format(self):
        a = assign({"name": "a", "gpio": 21, "direction": "in"},
                   {"name": "b", "gpio": 21, "direction": "in"},
                   {"name": "a", "gpio": 22, "direction": "sideways"})
        self.assertEqual(codes(self.p, a),
                         [("duplicate-gpio", 21), ("duplicate-name", 22), ("format", 22)])
        self.assertIn(("profile", None), codes(self.p, dict(assign(), profile="HELTEC-V3")))
        self.assertIn(("format", None), codes(self.p, {"profile": "ESP32-CLASSIC-4M-UFL",
                                                       "signals": []}))   # wifi missing
        self.assertTrue(board.errors(board.check(self.p, "nope")))
        self.assertTrue(board.errors(board.check(self.p, assign({"gpio": 4}))))


class CliTests(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run([sys.executable, "-I", str(ROOT / "tools" / "check_pins.py"), *args],
                              capture_output=True, text=True, timeout=60)

    def test_cli(self):
        self.assertEqual(self.run_cli(str(PROFILE), str(EXAMPLE)).returncode, 0)
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            bad = pathlib.Path(d) / "bad.json"
            bad.write_text(json.dumps(assign(dict(PTT, gpio=0))))
            r = self.run_cli(str(PROFILE), str(bad))
            self.assertEqual(r.returncode, 1)
            self.assertIn("error: safety: ptt GPIO 0", r.stdout)
            self.assertEqual(self.run_cli(str(PROFILE)).returncode, 2)
            self.assertEqual(self.run_cli(str(PROFILE), str(pathlib.Path(d) / "x")).returncode, 2)
            no_id = pathlib.Path(d) / "p.json"
            prof = json.loads(PROFILE.read_text())
            del prof["id"]
            no_id.write_text(json.dumps(prof))
            r = self.run_cli(str(no_id), str(EXAMPLE))
            self.assertEqual(r.returncode, 2)
            self.assertNotIn("Traceback", r.stderr)


if __name__ == "__main__":
    unittest.main()
