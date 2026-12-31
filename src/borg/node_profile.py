# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Node profiles (contract borg.node-profile v1, #276): buses, peripherals and the
MQTT topic namespace of one ESP32 node, checked without hardware.

A node profile names a board profile (hardware/boards/, borg.board-profile v1),
optionally a base pin assignment (e.g. the K1 PTT/RXD lines), the I2C, SPI and I2S
buses with their GPIOs, the peripherals on them and the topics the node publishes.
`check(profile, root=None)` never raises and returns problems as "code: message";
empty means:
- the structure matches contracts/node-profile.v1.schema.json (`validate`);
- every bus pin, every SPI chip select and every base signal together pass
  `borg.board.check` for the board: no GPIO twice, no flash/PSRAM/console/USB pin,
  no strapping or check-first pin (a bus has no strap_checked override), no output
  on an input-only pin (I2C SDA/SCL, SPI SCLK/MOSI/CS and the I2S clock and data
  outputs of a master are outputs; I2S DIN and SPI MISO are inputs);
- bus ports exist and are used once per kind, peripherals name a bus of the right
  kind, I2C addresses are 7-bit, not reserved and unique on their bus;
- topics: publish only (`subscribe` empty, `control` "none": nothing is controlled
  over the network, ADR-0015), every topic is `borg/v1/node/<node_id>/<level>...`
  with lowercase levels, no wildcard (+ #), no `$`, no empty level, at most 128
  characters, unique, and no level that looks like a station location (Maidenhead
  locator, a number, words such as qth or gps) or like a MAC or serial (long hex);
- no string anywhere in the profile looks like a MAC address, a raw dump, a USB
  serial, an IPv4 address or a device path (the scan of borg.hqf plus IPv4).
`discovery_payload()` builds the retained discovery message (borg.node-discovery v1,
contracts/node-discovery.v1.schema.json) from a passing profile.

No firmware speaks MQTT yet. Passing is a stage A check of a document, never a
wiring or hardware acceptance (AGENTS.md).
"""
from __future__ import annotations

import re
from pathlib import Path

from borg import board as board_mod
from borg import build_profile, hqf
from borg.node.profiles import PROFILES

CONTRACT, VERSION = "borg.node-profile", 1
DISCOVERY_CONTRACT, DISCOVERY_VERSION = "borg.node-discovery", 1
TOPIC_PREFIX = "borg/v1/node"
DISCOVERY_LEVEL = "discovery"
MAX_TOPIC = 128

KEYS = {"contract", "version", "id", "status", "stage", "board_profile", "base_pins", "wifi",
        "profiles", "buses", "peripherals", "mqtt", "not_proven"}
REQUIRED = KEYS - {"base_pins"}
STATUSES = ("proposal", "placeholder")
STAGES = ("A",)
BUS_KINDS = ("i2c", "spi", "i2s")
BUS_KEYS = {"id", "kind", "port", "role", "pins"}
# Ports a node may use: I2C0/1, I2S0/1 and the general SPI hosts SPI2/SPI3 on both the
# classic ESP32 and the ESP32-S3 (SPI0/1 belong to the flash).
PORTS = {"i2c": (0, 1), "spi": (2, 3), "i2s": (0, 1)}
ROLES = {"i2c": ("master",), "spi": ("master",), "i2s": ("master", "slave")}
# pin role -> (required, direction by bus role)
BUS_PINS = {
    "i2c": {"sda": (True, "bidir"), "scl": (True, "bidir")},
    "spi": {"sclk": (True, "out"), "mosi": (False, "out"), "miso": (False, "in")},
    "i2s": {"bclk": (True, None), "ws": (True, None), "dout": (False, "out"),
            "din": (False, "in")},
}
PERIPHERAL_KEYS = {"id", "kind", "bus", "address", "cs", "status", "issue", "note"}
PERIPHERAL_STATUSES = ("placeholder", "proposal")
MQTT_KEYS = {"node_id", "control", "publish", "subscribe", "discovery"}
PUBLISH_KEYS = {"topic", "capability", "qos", "retain"}
DISCOVERY_KEYS = {"topic", "qos", "retain"}

ID = re.compile(r"^[a-z][a-z0-9-]{1,47}$")
NODE_ID = re.compile(r"^[a-z][a-z0-9-]{2,31}$")
LEVEL = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
LOCATOR = re.compile(r"^[a-r]{2}[0-9]{2}(?:[a-x]{2}(?:[0-9]{2})?)?$")
NUMBERISH = re.compile(r"^[-_0-9]+$")
LONG_HEX = re.compile(r"(?=[0-9a-f]*[0-9])(?=[0-9a-f]*[a-f])[0-9a-f]{8,}")
LOCATION_WORDS = {"qth", "locator", "grid", "gridsquare", "location", "gps", "lat", "lon",
                  "lng", "latitude", "longitude", "geo", "address", "street", "city"}
IPV4 = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
DEVPATH = re.compile(r"/dev/|by-id|by-path")


def _int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _text(v) -> bool:
    return isinstance(v, str) and bool(v.strip())


def topic_problems(topic, node_id) -> list[str]:
    """Problems of one topic of node `node_id`; empty means it may be published."""
    if not isinstance(topic, str):
        return ["topic must be a string"]
    out = []
    if len(topic) > MAX_TOPIC:
        out.append(f"topic is longer than {MAX_TOPIC} characters")
    if "+" in topic or "#" in topic:
        out.append(f"topic {topic!r} has a wildcard; publish topics never do")
    if topic.startswith("$"):
        out.append(f"topic {topic!r} starts with $ (broker-reserved)")
    head = f"{TOPIC_PREFIX}/{node_id}/"
    if not topic.startswith(head):
        out.append(f"topic {topic!r} must start with {head!r}")
        return out
    levels = topic[len(head):].split("/")
    for lvl in levels:
        if not LEVEL.fullmatch(lvl):
            out.append(f"topic {topic!r}: level {lvl!r} must be 1..32 lowercase letters, "
                       f"digits, _ or -")
            continue
        out += [f"topic {topic!r}: {p}" for p in level_problems(lvl)]
    return out


def level_problems(level) -> list[str]:
    """A topic level or node id that could reveal a station location or a device identity."""
    out = []
    if LOCATOR.fullmatch(level):
        out.append(f"{level!r} looks like a Maidenhead locator (station location)")
    if NUMBERISH.fullmatch(level):
        out.append(f"{level!r} is a number (could be a coordinate); name the level")
    words = set(re.split(r"[-_]", level))
    if words & LOCATION_WORDS:
        out.append(f"{level!r} names a station location ({', '.join(sorted(words & LOCATION_WORDS))})")
    if LONG_HEX.search(level):
        out.append(f"{level!r} contains a long hex string (MAC or serial?)")
    return out


def validate(p) -> list[str]:
    """Structure of a node profile (the schema plus cross references); no files read."""
    if not isinstance(p, dict):
        return ["format: node profile must be an object"]
    out = [f"format: unknown field {k!r}" for k in sorted(set(p) - KEYS, key=str)]
    out += [f"format: missing field {k!r}" for k in sorted(REQUIRED - set(p))]
    if p.get("contract") != CONTRACT or not _int(p.get("version")) or p["version"] != VERSION:
        out.append(f"format: contract must be {CONTRACT} version {VERSION}")
    if not (isinstance(p.get("id"), str) and ID.fullmatch(p["id"])):
        out.append("format: id must be 2..48 lowercase letters, digits or hyphens")
    if p.get("status") not in STATUSES:
        out.append(f"format: status must be one of {list(STATUSES)}")
    if p.get("stage") not in STAGES:
        out.append(f"format: stage must be one of {list(STAGES)}")
    if not _text(p.get("board_profile")):
        out.append("format: board_profile must name a board profile id")
    if "base_pins" in p and not (isinstance(p["base_pins"], str) and p["base_pins"].endswith(".json")):
        out.append("format: base_pins must be a relative .json path")
    if not isinstance(p.get("wifi"), bool):
        out.append("format: wifi must be true or false")
    np = p.get("not_proven")
    if not (isinstance(np, list) and np and all(_text(x) for x in np)):
        out.append("format: not_proven must be a non-empty list of texts")
    profiles = p.get("profiles")
    if not (isinstance(profiles, list) and profiles and all(isinstance(x, str) for x in profiles)
            and len(set(profiles)) == len(profiles)):
        out.append("format: profiles must be a non-empty list of distinct names")
        profiles = []
    out += [f"profile: unknown node profile {x!r} (known: {sorted(PROFILES)})"
            for x in profiles if x not in PROFILES]
    buses = _buses(p.get("buses"), out)
    _peripherals(p.get("peripherals"), buses, out)
    _mqtt(p.get("mqtt"), [x for x in profiles if x in PROFILES], out)
    _scan_strings(p, out)
    return out


def _buses(buses, out) -> dict:
    if not isinstance(buses, list):
        out.append("format: buses must be a list")
        return {}
    seen, ports = {}, set()
    for b in buses:
        if not isinstance(b, dict) or not (isinstance(b.get("id"), str) and ID.fullmatch(b["id"])):
            out.append("format: every bus needs an id of lowercase letters, digits or hyphens")
            continue
        bid, kind = b["id"], b.get("kind")
        out += [f"format: bus {bid}: unknown field {k!r}" for k in sorted(set(b) - BUS_KEYS, key=str)]
        if bid in seen:
            out.append(f"duplicate-bus: bus id {bid} is used twice")
            continue
        if kind not in BUS_KINDS:
            out.append(f"format: bus {bid}: kind must be one of {list(BUS_KINDS)}")
            continue
        seen[bid] = b
        port = b.get("port")
        if not _int(port) or port not in PORTS[kind]:
            out.append(f"port: bus {bid}: {kind} port must be one of {list(PORTS[kind])}")
        elif (kind, port) in ports:
            out.append(f"port: bus {bid}: {kind} port {port} is used by another bus")
        else:
            ports.add((kind, port))
        if b.get("role") not in ROLES[kind]:
            out.append(f"format: bus {bid}: role must be one of {list(ROLES[kind])}")
        pins = b.get("pins")
        if not isinstance(pins, dict):
            out.append(f"format: bus {bid}: pins must be an object")
            continue
        spec = BUS_PINS[kind]
        out += [f"format: bus {bid}: unknown pin {k!r} (known: {sorted(spec)})"
                for k in sorted(set(pins) - set(spec), key=str)]
        out += [f"format: bus {bid}: pin {k!r} missing" for k, (req, _) in spec.items()
                if req and k not in pins]
        out += [f"format: bus {bid}: pin {k} must be a GPIO number" for k, g in pins.items()
                if k in spec and not _int(g)]
        if kind == "spi" and "mosi" not in pins and "miso" not in pins:
            out.append(f"format: bus {bid}: an SPI bus needs mosi or miso")
        if kind == "i2s" and "dout" not in pins and "din" not in pins:
            out.append(f"format: bus {bid}: an I2S bus needs dout or din")
    return seen


def _peripherals(periph, buses, out) -> None:
    if not isinstance(periph, list):
        out.append("format: peripherals must be a list")
        return
    ids, addrs = set(), set()
    for d in periph:
        if not isinstance(d, dict) or not (isinstance(d.get("id"), str) and ID.fullmatch(d["id"])):
            out.append("format: every peripheral needs an id of lowercase letters, digits or hyphens")
            continue
        pid = d["id"]
        out += [f"format: peripheral {pid}: unknown field {k!r}"
                for k in sorted(set(d) - PERIPHERAL_KEYS, key=str)]
        if pid in ids:
            out.append(f"duplicate-peripheral: peripheral id {pid} is used twice")
        ids.add(pid)
        if not (isinstance(d.get("kind"), str) and ID.fullmatch(d["kind"])):
            out.append(f"format: peripheral {pid}: kind must be lowercase letters, digits or hyphens")
        if d.get("status") not in PERIPHERAL_STATUSES:
            out.append(f"format: peripheral {pid}: status must be one of {list(PERIPHERAL_STATUSES)}")
        if "issue" in d and not (_int(d["issue"]) and d["issue"] > 0):
            out.append(f"format: peripheral {pid}: issue must be a positive issue number")
        if "note" in d and not _text(d["note"]):
            out.append(f"format: peripheral {pid}: note must be a text")
        bus = buses.get(d.get("bus"))
        if bus is None:
            out.append(f"peripheral: {pid}: bus {d.get('bus')!r} is not a bus of this profile")
            continue
        kind = bus["kind"]
        addr, cs = d.get("address"), d.get("cs")
        if kind == "i2c":
            if cs is not None:
                out.append(f"peripheral: {pid}: an I2C device has no cs")
            if not _int(addr) or not 0x08 <= addr <= 0x77:
                out.append(f"i2c-address: {pid}: address must be a 7-bit address 8..119 "
                           f"(0x08..0x77; the others are reserved)")
            elif (bus["id"], addr) in addrs:
                out.append(f"i2c-address: {pid}: address {addr:#04x} is already used on {bus['id']}")
            else:
                addrs.add((bus["id"], addr))
        elif kind == "spi":
            if addr is not None:
                out.append(f"peripheral: {pid}: an SPI device has no address")
            if not _int(cs):
                out.append(f"peripheral: {pid}: an SPI device needs its cs GPIO")
        elif addr is not None or cs is not None:
            out.append(f"peripheral: {pid}: an I2S device has no address and no cs")


def _mqtt(m, profiles, out) -> None:
    if not isinstance(m, dict):
        out.append("format: mqtt must be an object")
        return
    out += [f"format: mqtt: unknown field {k!r}" for k in sorted(set(m) - MQTT_KEYS, key=str)]
    out += [f"format: mqtt: missing field {k!r}" for k in sorted(MQTT_KEYS - set(m))]
    node = m.get("node_id")
    if not (isinstance(node, str) and NODE_ID.fullmatch(node)):
        out.append("topic: node_id must be 3..32 lowercase letters, digits or hyphens")
        return
    out += [f"topic: node_id {p}" for p in level_problems(node)]
    if m.get("control") != "none":
        out.append("control: control must be 'none'; nothing is controlled over the network "
                   "(ADR-0015, commands need their own ADR and #5/#30)")
    if m.get("subscribe") != []:
        out.append("control: subscribe must be an empty list; a node profile v1 is publish only")
    caps = {c.id for name in profiles for c in PROFILES[name].capabilities}
    seen = set()
    disc = m.get("discovery")
    if isinstance(disc, dict):
        out += [f"format: mqtt discovery: unknown field {k!r}"
                for k in sorted(set(disc) - DISCOVERY_KEYS, key=str)]
        want = f"{TOPIC_PREFIX}/{node}/{DISCOVERY_LEVEL}"
        if disc.get("topic") != want:
            out.append(f"topic: discovery topic must be {want!r}")
        if disc.get("retain") is not True:
            out.append("topic: the discovery message must be retained")
        if disc.get("qos") not in (0, 1) or isinstance(disc.get("qos"), bool):
            out.append("topic: discovery qos must be 0 or 1")
        seen.add(disc.get("topic"))
    else:
        out.append("format: mqtt discovery must be an object")
    pub = m.get("publish")
    if not (isinstance(pub, list) and pub):
        out.append("format: mqtt publish must be a non-empty list")
        return
    for t in pub:
        if not isinstance(t, dict):
            out.append("format: every publish entry must be an object")
            continue
        out += [f"format: publish: unknown field {k!r}" for k in sorted(set(t) - PUBLISH_KEYS, key=str)]
        topic = t.get("topic")
        out += [f"topic: {x}" for x in topic_problems(topic, node)]
        if topic in seen:
            out.append(f"topic: {topic!r} is used twice")
        seen.add(topic if isinstance(topic, str) else None)
        if t.get("capability") not in caps:
            out.append(f"topic: {topic!r}: capability {t.get('capability')!r} is not in the "
                       f"declared profiles {sorted(profiles)}")
        if t.get("qos") not in (0, 1) or isinstance(t.get("qos"), bool):
            out.append(f"topic: {topic!r}: qos must be 0 or 1")
        if not isinstance(t.get("retain"), bool):
            out.append(f"topic: {topic!r}: retain must be true or false")


def _scan_strings(v, out, path="") -> None:
    if isinstance(v, dict):
        for k, x in v.items():
            _scan_strings(x, out, f"{path}.{k}" if path else str(k))
    elif isinstance(v, list):
        for i, x in enumerate(v):
            _scan_strings(x, out, f"{path}[{i}]")
    elif isinstance(v, str):
        for pattern, what in hqf.FORBIDDEN:   # MAC, raw dump, device path, USB serial
            if pattern.search(v):
                out.append(f"private: {path} looks like {what}")
        if IPV4.search(v):
            out.append(f"private: {path} looks like an IPv4 address")
        if DEVPATH.search(v):
            out.append(f"private: {path} looks like a device path")


def bus_signals(p) -> list[dict]:
    """The bus pins and SPI chip selects as signals of a borg.board pin assignment."""
    out = []
    buses = {b["id"]: b for b in p.get("buses", []) if isinstance(b, dict) and "id" in b}
    for b in buses.values():
        kind, pins = b.get("kind"), b.get("pins")
        if kind not in BUS_PINS or not isinstance(pins, dict):
            continue
        for role, g in pins.items():
            if role not in BUS_PINS[kind]:
                continue
            direction = BUS_PINS[kind][role][1]
            if direction is None:           # I2S BCLK/WS: driven by the master
                direction = "out" if b.get("role") == "master" else "in"
            out.append(_signal(f"{b['id']}.{role}", g, direction, kind))
    for d in p.get("peripherals", []):
        if isinstance(d, dict) and "cs" in d and buses.get(d.get("bus"), {}).get("kind") == "spi":
            out.append(_signal(f"{d.get('bus')}.cs.{d.get('id')}", d["cs"], "out", "spi"))
    return out


def _signal(name, gpio, direction, function) -> dict:
    s = {"name": name, "gpio": gpio, "direction": direction, "function": function}
    if direction != "in":
        s["safety_class"] = "none"
    return s


def check(p, root=None) -> list[str]:
    """Problems of a node profile against its board profile; empty means it passes.
    Never raises."""
    try:
        return _check(p, Path(root) if root else build_profile.ROOT)
    except Exception as e:  # noqa: BLE001 - a malformed document must not crash the gate
        return [f"error: node profile could not be checked: {type(e).__name__}"]


def _check(p, root: Path) -> list[str]:
    out = validate(p)
    if not isinstance(p, dict) or not _text(p.get("board_profile")):
        return out
    board, bad = build_profile.load_board(p["board_profile"], root)
    if board is None:
        return out + [f"board: {x}" for x in bad]
    signals = []
    if "base_pins" in p:
        try:
            base = build_profile._load_pins(p["base_pins"], root)
        except ValueError as e:
            return out + [f"base_pins: {e}"]
        if base.get("profile") != p["board_profile"]:
            out.append(f"base_pins: assignment is for {base.get('profile')!r}, "
                       f"the node profile names {p['board_profile']!r}")
        if base.get("wifi") != p.get("wifi"):
            out.append("base_pins: wifi differs from the node profile")
        signals += base["signals"]
    signals += bus_signals(p)
    assignment = {"profile": board["id"], "wifi": p.get("wifi", True), "signals": signals}
    out += [f"pin-{f.code}: {f.message}" + (f" ({f.signal})" if f.signal else "")
            for f in board_mod.errors(board_mod.check(board, assignment))]
    return out


def discovery_payload(p, firmware_version: str) -> dict:
    """The retained discovery message of a node with a passing profile `p`.
    Raises ValueError if the profile is invalid (structure only, no files read)."""
    bad = validate(p)
    if bad:
        raise ValueError("node profile is invalid: " + "; ".join(bad))
    if not (isinstance(firmware_version, str) and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+[0-9a-z.+-]*",
                                                               firmware_version)):
        raise ValueError("firmware_version must be a version such as 0.7.5")
    specs = {c.id: c for name in p["profiles"] for c in PROFILES[name].capabilities}
    m = p["mqtt"]
    return {
        "contract": DISCOVERY_CONTRACT, "version": DISCOVERY_VERSION,
        "node_id": m["node_id"], "node_profile": p["id"], "board_profile": p["board_profile"],
        "firmware_version": firmware_version, "profiles": list(p["profiles"]),
        "control": "none",
        "topics": [{"topic": t["topic"], "capability": t["capability"],
                    "interface": specs[t["capability"]].interface,
                    "interface_version": specs[t["capability"]].interface_version,
                    "safety_class": specs[t["capability"]].safety_class,
                    "retain": t["retain"]} for t in m["publish"]],
        "peripherals": [{"id": d["id"], "kind": d["kind"], "bus": d["bus"], "status": d["status"]}
                        for d in p["peripherals"]],
    }


DISCOVERY_MESSAGE_KEYS = ("contract", "version", "node_id", "node_profile", "board_profile",
                          "firmware_version", "profiles", "control", "topics", "peripherals")
DISCOVERY_TOPIC_KEYS = ("topic", "capability", "interface", "interface_version",
                        "safety_class", "retain")


def validate_discovery(msg) -> list[str]:
    """Problems of a received discovery message; empty means it is well formed.
    A well-formed message is a claim of the node, not evidence (gate E1)."""
    if not isinstance(msg, dict):
        return ["format: discovery message must be an object"]
    out = [f"format: unknown field {k!r}" for k in sorted(set(msg) - set(DISCOVERY_MESSAGE_KEYS), key=str)]
    out += [f"format: missing field {k!r}" for k in DISCOVERY_MESSAGE_KEYS if k not in msg]
    if msg.get("contract") != DISCOVERY_CONTRACT or not _int(msg.get("version")) \
            or msg["version"] != DISCOVERY_VERSION:
        out.append(f"format: contract must be {DISCOVERY_CONTRACT} version {DISCOVERY_VERSION}")
    if msg.get("control") != "none":
        out.append("control: control must be 'none'")
    node = msg.get("node_id")
    if not (isinstance(node, str) and NODE_ID.fullmatch(node)):
        return out + ["topic: node_id must be 3..32 lowercase letters, digits or hyphens"]
    out += [f"topic: node_id {x}" for x in level_problems(node)]
    topics = msg.get("topics")
    if not isinstance(topics, list) or not topics:
        out.append("format: topics must be a non-empty list")
        topics = []
    for t in topics:
        if not isinstance(t, dict) or set(t) != set(DISCOVERY_TOPIC_KEYS):
            out.append(f"format: every topic needs exactly {list(DISCOVERY_TOPIC_KEYS)}")
            continue
        out += [f"topic: {x}" for x in topic_problems(t["topic"], node)]
        if t["safety_class"] not in board_mod.SAFETY_CLASSES:
            out.append(f"format: topic {t['topic']!r}: unknown safety_class")
    _scan_strings(msg, out)
    return out
