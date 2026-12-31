# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Node profiles (borg.node-profile v1, #276): schema, bus pin conflicts, topic rules,
discovery message and the example profile. Stage A: no firmware, no board."""
import copy
import json
import pathlib
import subprocess
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from borg import node_profile as npf  # noqa: E402
from borg.node.profiles import PROFILES  # noqa: E402

EXAMPLE_PATH = ROOT / "hardware" / "nodes" / "borg-01-s3-base.v1.json"
EXAMPLE = json.loads(EXAMPLE_PATH.read_text(encoding="utf-8"))
SCHEMA = json.loads((ROOT / "contracts" / "node-profile.v1.schema.json").read_text(encoding="utf-8"))
DISC_SCHEMA = json.loads((ROOT / "contracts" / "node-discovery.v1.schema.json").read_text(encoding="utf-8"))
FAKE_MAC = ":".join(["aa", "bb", "cc", "dd", "ee", "ff"])


def node(change=None):
    d = copy.deepcopy(EXAMPLE)
    if change:
        change(d)
    return d


def classic(buses, peripherals=()):
    """A profile on the classic ESP32 (it has input-only pins), without base pins."""
    def c(d):
        d["board_profile"] = "ESP32-CLASSIC-4M-UFL"
        del d["base_pins"]
        d["buses"] = buses
        d["peripherals"] = list(peripherals)
    return node(c)


def codes(doc):
    return " | ".join(npf.check(doc))


class Example(unittest.TestCase):
    def test_example_passes(self):
        self.assertEqual(npf.check(EXAMPLE), [])
        self.assertEqual(EXAMPLE["status"], "placeholder")
        self.assertEqual(EXAMPLE["stage"], "A")
        self.assertTrue(EXAMPLE["not_proven"])

    def test_example_is_publish_only(self):
        m = EXAMPLE["mqtt"]
        self.assertEqual(m["control"], "none")
        self.assertEqual(m["subscribe"], [])

    def test_example_has_no_private_identifiers(self):
        text = EXAMPLE_PATH.read_text(encoding="utf-8")
        for pattern in [p for p, _ in npf.hqf.FORBIDDEN] + [npf.IPV4, npf.DEVPATH]:
            self.assertIsNone(pattern.search(text))
        self.assertNotIn("ssid", text.lower())

    def test_example_bus_pins_do_not_collide_with_k1_lines(self):
        base = json.loads((ROOT / EXAMPLE["base_pins"]).read_text(encoding="utf-8"))
        used = {s["gpio"] for s in base["signals"]}
        bus = {s["gpio"] for s in npf.bus_signals(EXAMPLE)}
        self.assertFalse(used & bus)

    def test_cli(self):
        r = subprocess.run([sys.executable, "-B", "-I", str(ROOT / "tools" / "check_node_profile.py"),
                            str(EXAMPLE_PATH)], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("verified on hardware: no", r.stdout)


class Schema(unittest.TestCase):
    def test_schema_matches_validator(self):
        p = SCHEMA["properties"]
        self.assertEqual(set(p), npf.KEYS)
        self.assertEqual(set(SCHEMA["required"]), npf.REQUIRED)
        self.assertEqual(p["contract"]["const"], npf.CONTRACT)
        self.assertEqual(p["version"]["const"], npf.VERSION)
        self.assertEqual(tuple(p["status"]["enum"]), npf.STATUSES)
        self.assertEqual(tuple(p["stage"]["enum"]), npf.STAGES)
        self.assertEqual(set(p["profiles"]["items"]["enum"]), set(PROFILES))
        d = SCHEMA["$defs"]
        self.assertEqual(set(d["bus"]["properties"]), npf.BUS_KEYS)
        self.assertEqual(tuple(d["bus"]["properties"]["kind"]["enum"]), npf.BUS_KINDS)
        for rule in d["bus"]["allOf"]:
            kind = rule["if"]["properties"]["kind"]["const"]
            then = rule["then"]["properties"]
            self.assertEqual(tuple(then["port"]["enum"]), npf.PORTS[kind])
            self.assertEqual(set(then["pins"]["propertyNames"]["enum"]), set(npf.BUS_PINS[kind]))
            self.assertEqual(set(then["pins"]["required"]),
                             {k for k, (req, _) in npf.BUS_PINS[kind].items() if req})
        self.assertEqual(set(d["peripheral"]["properties"]), npf.PERIPHERAL_KEYS)
        self.assertEqual(tuple(d["peripheral"]["properties"]["status"]["enum"]), npf.PERIPHERAL_STATUSES)
        self.assertEqual(set(d["publish"]["properties"]), npf.PUBLISH_KEYS)
        m = p["mqtt"]
        self.assertEqual(set(m["properties"]), npf.MQTT_KEYS)
        self.assertEqual(m["properties"]["control"]["const"], "none")
        self.assertEqual(m["properties"]["subscribe"]["maxItems"], 0)
        self.assertEqual(set(m["properties"]["discovery"]["properties"]), npf.DISCOVERY_KEYS)
        self.assertTrue(d["topic"]["pattern"].startswith("^" + npf.TOPIC_PREFIX + "/"))
        self.assertEqual(d["topic"]["maxLength"], npf.MAX_TOPIC)
        for obj in (SCHEMA, d["bus"], d["peripheral"], d["publish"], m, m["properties"]["discovery"]):
            self.assertIs(obj["additionalProperties"], False)

    def test_discovery_schema_matches_validator(self):
        p = DISC_SCHEMA["properties"]
        self.assertEqual(tuple(DISC_SCHEMA["required"]), npf.DISCOVERY_MESSAGE_KEYS)
        self.assertEqual(set(p), set(npf.DISCOVERY_MESSAGE_KEYS))
        self.assertEqual(p["contract"]["const"], npf.DISCOVERY_CONTRACT)
        self.assertEqual(p["version"]["const"], npf.DISCOVERY_VERSION)
        self.assertEqual(p["control"]["const"], "none")
        self.assertEqual(tuple(p["topics"]["items"]["required"]), npf.DISCOVERY_TOPIC_KEYS)

    def test_structure_errors(self):
        cases = [
            (lambda d: d.update(version=2), "version"),
            (lambda d: d.update(version=True), "version"),
            (lambda d: d.update(contract="x"), "contract"),
            (lambda d: d.update(stage="D"), "stage"),
            (lambda d: d.update(status="accepted"), "status"),
            (lambda d: d.update(extra=1), "unknown field 'extra'"),
            (lambda d: d.pop("not_proven"), "missing field 'not_proven'"),
            (lambda d: d.update(not_proven=[]), "not_proven"),
            (lambda d: d.update(wifi="yes"), "wifi"),
            (lambda d: d.update(profiles=["teleport"]), "unknown node profile"),
            (lambda d: d.update(profiles=["telemetry", "telemetry"]), "distinct"),
            (lambda d: d["buses"][0].update(kind="uart"), "kind must be one of"),
            (lambda d: d["buses"][0].update(port=2), "port must be one of"),
            (lambda d: d["buses"][1].update(id="i2c0"), "duplicate-bus"),
            (lambda d: d["buses"][0]["pins"].pop("scl"), "pin 'scl' missing"),
            (lambda d: d["buses"][0]["pins"].update(sck=10), "unknown pin 'sck'"),
            (lambda d: d["buses"][0]["pins"].update(sda="8"), "must be a GPIO number"),
            (lambda d: d["buses"][0].update(role="slave"), "role must be one of"),
            (lambda d: d["buses"][1]["pins"].pop("dout") and d["buses"][1]["pins"].pop("din"),
             "needs dout or din"),
            (lambda d: d["peripherals"][0].update(bus="i2c9"), "is not a bus of this profile"),
            (lambda d: d["peripherals"][0].update(address=0x78), "7-bit address"),
            (lambda d: d["peripherals"][0].update(address=3), "7-bit address"),
            (lambda d: d["peripherals"][0].update(cs=10), "has no cs"),
            (lambda d: d["peripherals"][1].update(address=0x1a), "I2S device has no address"),
            (lambda d: d["peripherals"][0].update(status="accepted"), "status must be one of"),
            (lambda d: d["peripherals"][1].update(id="vfo-clock"), "duplicate-peripheral"),
            (lambda d: d["peripherals"].append(dict(d["peripherals"][0], id="vfo-2")),
             "already used on i2c0"),
        ]
        for change, needle in cases:
            with self.subTest(needle=needle):
                self.assertIn(needle, codes(node(change)))

    def test_never_raises(self):
        for doc in (None, [], "x", {"buses": "x"}, {"mqtt": []}, node(lambda d: d.update(buses=[1, None]))):
            self.assertIsInstance(npf.check(doc), list)
            self.assertTrue(npf.check(doc))


class PinConflicts(unittest.TestCase):
    def test_pin_used_twice_between_buses(self):
        self.assertIn("pin-duplicate-gpio", codes(node(lambda d: d["buses"][1]["pins"].update(din=8))))

    def test_bus_pin_on_k1_ptt_line(self):
        out = codes(node(lambda d: d["buses"][0]["pins"].update(sda=17)))
        self.assertIn("pin-duplicate-gpio", out)
        self.assertIn("ptt_uart_tx", out)

    def test_spi_cs_counts_as_a_pin(self):
        spi = {"id": "spi2", "kind": "spi", "port": 2, "role": "master",
               "pins": {"sclk": 15, "mosi": 16, "miso": 47}}
        dev = {"id": "adc-x", "kind": "spi-adc", "bus": "spi2", "cs": 10, "status": "placeholder"}
        ok = node(lambda d: (d["buses"].append(spi), d["peripherals"].append(dev)))
        self.assertEqual(npf.check(ok), [])
        clash = node(lambda d: (d["buses"].append(spi), d["peripherals"].append(dict(dev, cs=9))))
        self.assertIn("pin-duplicate-gpio", codes(clash))
        no_cs = node(lambda d: (d["buses"].append(spi), d["peripherals"].append({**dev, "cs": None})))
        self.assertIn("needs its cs GPIO", codes(no_cs))

    def test_s3_flash_and_psram_pins_are_forbidden(self):
        for g in (26, 32, 35):
            with self.subTest(gpio=g):
                self.assertIn("pin-reserved", codes(node(lambda d: d["buses"][0]["pins"].update(sda=g))))

    def test_s3_strapping_pins_are_forbidden(self):
        for g in (0, 3, 45, 46):
            with self.subTest(gpio=g):
                self.assertIn("pin-strapping", codes(node(lambda d: d["buses"][0]["pins"].update(scl=g))))

    def test_s3_console_and_usb_pins_are_forbidden(self):
        for g in (19, 20, 43, 44):
            with self.subTest(gpio=g):
                self.assertIn("pin-reserved", codes(node(lambda d: d["buses"][1]["pins"].update(ws=g))))

    def test_gpio_that_does_not_exist(self):
        self.assertIn("pin-no-such-gpio", codes(node(lambda d: d["buses"][0]["pins"].update(sda=22))))

    def test_i2s_output_on_input_only_pin(self):
        good = {"id": "i2s0", "kind": "i2s", "port": 0, "role": "master",
                "pins": {"bclk": 25, "ws": 26, "din": 34}}
        self.assertEqual(npf.check(classic([good])), [])
        for role in ("bclk", "ws", "dout"):
            with self.subTest(role=role):
                bus = copy.deepcopy(good)
                bus["pins"][role] = 35
                self.assertIn("pin-input-only", codes(classic([bus])))

    def test_i2s_slave_clocks_are_inputs(self):
        bus = {"id": "i2s0", "kind": "i2s", "port": 0, "role": "slave",
               "pins": {"bclk": 34, "ws": 35, "din": 36}}
        self.assertEqual(npf.check(classic([bus])), [])

    def test_i2c_on_input_only_pin(self):
        bus = {"id": "i2c0", "kind": "i2c", "port": 0, "role": "master", "pins": {"sda": 21, "scl": 39}}
        self.assertIn("pin-input-only", codes(classic([bus])))

    def test_classic_reserved_pins(self):
        for g in (6, 12, 16):
            with self.subTest(gpio=g):
                bus = {"id": "i2c0", "kind": "i2c", "port": 0, "role": "master", "pins": {"sda": 21, "scl": g}}
                self.assertIn("pin-reserved", codes(classic([bus])))

    def test_port_used_twice(self):
        bus = {"id": "i2c1", "kind": "i2c", "port": 0, "role": "master", "pins": {"sda": 10, "scl": 11}}
        self.assertIn("port 0 is used by another bus", codes(node(lambda d: d["buses"].append(bus))))

    def test_board_and_base_pins_must_fit(self):
        self.assertIn("board:", codes(node(lambda d: d.update(board_profile="NO-SUCH-BOARD"))))
        self.assertIn("base_pins: assignment is for",
                      codes(node(lambda d: d.update(board_profile="ESP32-CLASSIC-4M-UFL"))))
        self.assertIn("base_pins: must be a relative",
                      codes(node(lambda d: d.update(base_pins="../outside.json"))))
        self.assertIn("wifi differs", codes(node(lambda d: d.update(wifi=False))))


class Topics(unittest.TestCase):
    def topic(self, t):
        return codes(node(lambda d: d["mqtt"]["publish"][0].update(topic=t)))

    def test_wildcards_are_refused(self):
        for t in ("borg/v1/node/borg-01/+", "borg/v1/node/borg-01/#", "borg/v1/node/+/health"):
            with self.subTest(topic=t):
                self.assertIn("wildcard", self.topic(t))

    def test_fixed_prefix(self):
        for t in ("borg/v2/node/borg-01/health", "node/borg-01/health", "borg/v1/node/borg-02/health",
                  "/borg/v1/node/borg-01/health", "$SYS/borg/v1/node/borg-01/health"):
            with self.subTest(topic=t):
                self.assertIn("must start with 'borg/v1/node/borg-01/'", self.topic(t))
        self.assertIn("broker-reserved", self.topic("$SYS/x"))

    def test_level_format(self):
        for t in ("borg/v1/node/borg-01/", "borg/v1/node/borg-01//x", "borg/v1/node/borg-01/Health",
                  "borg/v1/node/borg-01/a b", "borg/v1/node/borg-01/" + "x" * 33):
            with self.subTest(topic=t):
                self.assertIn("level", self.topic(t))
        self.assertIn("longer than", self.topic("borg/v1/node/borg-01/" + "/".join(["abcdefgh"] * 13)))

    def test_no_station_location(self):
        for level in ("jo62", "jo62qm", "jo62qm12", "52_517", "-13", "qth", "home-gps", "lat", "locator"):
            with self.subTest(level=level):
                self.assertIn("topic:", self.topic(f"borg/v1/node/borg-01/{level}"))
        self.assertIn("node_id", codes(node(lambda d: d["mqtt"].update(node_id="jo62qm"))))

    def test_no_mac_or_serial_in_topics(self):
        self.assertIn("long hex", self.topic("borg/v1/node/borg-01/a1b2c3d4e5f6"))
        self.assertIn("long hex", codes(node(lambda d: d["mqtt"].update(node_id="esp-a1b2c3d4e5"))))

    def test_allowed_levels(self):
        for t in ("borg/v1/node/borg-01/health", "borg/v1/node/borg-01/telemetry/sensors",
                  "borg/v1/node/borg-01/rotor_az"):
            with self.subTest(topic=t):
                self.assertEqual(npf.topic_problems(t, "borg-01"), [])

    def test_topic_used_twice(self):
        out = codes(node(lambda d: d["mqtt"]["publish"][1].update(topic="borg/v1/node/borg-01/health")))
        self.assertIn("used twice", out)
        out = codes(node(lambda d: d["mqtt"]["publish"][0].update(topic="borg/v1/node/borg-01/discovery")))
        self.assertIn("used twice", out)

    def test_publish_only(self):
        sub = codes(node(lambda d: d["mqtt"].update(subscribe=["borg/v1/node/borg-01/ptt/set"])))
        self.assertIn("control: subscribe", sub)
        self.assertIn("control: control", codes(node(lambda d: d["mqtt"].update(control="ptt"))))

    def test_capability_must_belong_to_a_declared_profile(self):
        out = codes(node(lambda d: d["mqtt"]["publish"][0].update(capability="ptt")))
        self.assertIn("capability 'ptt' is not in the declared profiles", out)
        ok = node(lambda d: (d.update(profiles=["telemetry", "audio-ptt"]),
                             d["mqtt"]["publish"][0].update(capability="ptt")))
        self.assertEqual(npf.check(ok), [])

    def test_discovery_topic_rules(self):
        self.assertIn("discovery topic must be",
                      codes(node(lambda d: d["mqtt"]["discovery"].update(topic="borg/v1/node/borg-01/disc"))))
        self.assertIn("retained", codes(node(lambda d: d["mqtt"]["discovery"].update(retain=False))))
        self.assertIn("qos", codes(node(lambda d: d["mqtt"]["discovery"].update(qos=2))))
        self.assertIn("qos", codes(node(lambda d: d["mqtt"]["publish"][0].update(qos=True))))

    def test_private_strings_anywhere(self):
        # Built at run time so the public gate does not see them as real identifiers.
        for note in ("bench at " + ".".join(["192", "168", "1", "20"]), FAKE_MAC,
                     "/dev/serial/" + "by" + "-id/usb-x"):
            with self.subTest(note=note):
                self.assertIn("private:", codes(node(lambda d: d["peripherals"][0].update(note=note))))


class Discovery(unittest.TestCase):
    def test_payload_from_example(self):
        msg = npf.discovery_payload(EXAMPLE, "0.7.5")
        self.assertEqual(npf.validate_discovery(msg), [])
        self.assertEqual(tuple(msg), npf.DISCOVERY_MESSAGE_KEYS)
        self.assertEqual(msg["control"], "none")
        self.assertEqual(msg["node_id"], "borg-01")
        self.assertEqual([t["topic"] for t in msg["topics"]],
                         [t["topic"] for t in EXAMPLE["mqtt"]["publish"]])
        self.assertEqual({t["interface"] for t in msg["topics"]},
                         {"borg.node.health", "borg.telemetry.sensors"})
        json.dumps(msg)

    def test_payload_refuses_bad_input(self):
        with self.assertRaises(ValueError):
            npf.discovery_payload(node(lambda d: d["mqtt"].update(subscribe=["x"])), "0.7.5")
        with self.assertRaises(ValueError):
            npf.discovery_payload(EXAMPLE, "latest")

    def test_received_messages_are_checked(self):
        good = npf.discovery_payload(EXAMPLE, "0.7.5")
        cases = [
            (lambda m: m.update(control="ptt"), "control"),
            (lambda m: m.update(version=2), "version"),
            (lambda m: m.update(extra=1), "unknown field"),
            (lambda m: m.pop("topics"), "missing field 'topics'"),
            (lambda m: m["topics"][0].update(topic="borg/v1/node/borg-01/#"), "wildcard"),
            (lambda m: m["topics"][0].update(safety_class="maybe"), "safety_class"),
            (lambda m: m.update(board_profile=FAKE_MAC), "MAC"),
            (lambda m: m["peripherals"][0].update(kind="a1b2c3d4e5f6"), "MAC"),
            (lambda m: m.update(node_id="jo62"), "locator"),
        ]
        for change, needle in cases:
            with self.subTest(needle=needle):
                m = copy.deepcopy(good)
                change(m)
                self.assertIn(needle, " | ".join(npf.validate_discovery(m)))
        self.assertTrue(npf.validate_discovery(None))


if __name__ == "__main__":
    unittest.main()
