# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Board profiles and pin-assignment checks (contract borg.board-profile v1, #22, #23).

A board profile (hardware/boards/*.v1.json) lists the GPIOs of a board family and
classes of pins with a rule. `check(profile, assignment)` checks a pin assignment
against it without any hardware and returns findings; an assignment is valid only
if no finding is an error. Safety rule: a signal of safety class `tx` (PTT) or
`actuator` must never sit on a strapping pin or on a pin that is active during
boot, since a reset could then key the transmitter or move a motor (GUARD.md).

This is datasheet knowledge plus read-only evidence; it says nothing about the
electrical pinout of a real breakout.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

RULES = {"forbidden", "needs_check", "no_safety_output", "input_only", "adc1", "adc2", "dac"}
DIRECTIONS = {"in", "out", "bidir"}
SAFETY_CLASSES = {"none", "tx", "actuator"}
FUNCTIONS = {"gpio", "adc", "dac", "uart", "i2c", "spi", "i2s", "pwm"}
PROFILE_DIR = Path(__file__).resolve().parents[2] / "hardware" / "boards"


@dataclass(frozen=True)
class Finding:
    level: str          # "error" or "warning"
    code: str
    signal: str | None
    gpio: int | None
    message: str


def load_profile(path) -> dict:
    with open(path, encoding="utf-8") as f:
        profile = json.load(f)
    problems = validate_profile(profile)
    if problems:
        raise ValueError("invalid board profile: " + "; ".join(problems))
    return profile


def validate_profile(p) -> list[str]:
    out = []
    if not isinstance(p, dict):
        return ["profile must be an object"]
    if p.get("schema") != "borg.board-profile" or p.get("version") != 1:
        out.append("schema must be borg.board-profile version 1")
    if not isinstance(p.get("id"), str) or not p["id"].strip():
        out.append("id missing")
    for key in ("chip", "flash", "evidence"):
        if not isinstance(p.get(key), dict) or not p[key]:
            out.append(f"{key} missing")
    ev = p.get("evidence")
    if isinstance(ev, dict) and (
            not isinstance(ev.get("kind"), str) or not ev["kind"].strip()
            or not isinstance(ev.get("not_proven"), list) or not ev["not_proven"]
            or not all(isinstance(x, str) and x.strip() for x in ev["not_proven"])):
        out.append("evidence needs kind and a non-empty not_proven list")
    gpios = p.get("gpios")
    if not isinstance(gpios, list) or not gpios or not all(_int(g) for g in gpios) \
            or len(set(gpios)) != len(gpios):
        out.append("gpios must be a list of distinct integers")
        gpios = []
    classes = p.get("pin_classes")
    if not isinstance(classes, dict) or not classes:
        return out + ["pin_classes must be a non-empty object"]
    for name, c in classes.items():
        if not isinstance(c, dict) or c.get("rule") not in RULES:
            out.append(f"pin class {name}: rule must be one of {sorted(RULES)}")
            continue
        pins = c.get("pins")
        if not isinstance(pins, list) or not all(_int(g) and g in gpios for g in pins):
            out.append(f"pin class {name}: pins must be GPIOs of the profile")
        if not isinstance(c.get("reason"), str) or not c["reason"].strip():
            out.append(f"pin class {name}: reason missing")
    return out


def _int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _pins(profile, rule) -> dict[int, list[str]]:
    out: dict[int, list[str]] = {}
    for name, c in profile["pin_classes"].items():
        if c["rule"] == rule:
            for g in c["pins"]:
                out.setdefault(g, []).append(f"{name}: {c['reason']}")
    return out


def check(profile: dict, assignment: dict) -> list[Finding]:
    """Check a pin assignment {"profile", "wifi", "signals": [...]} against a profile.
    The direction of each signal is taken as declared: a PTT line declared as an
    input is not recognised as one; that is for the review of the assignment."""
    problems = validate_profile(profile)
    if problems:
        return [Finding("error", "profile-invalid", None, None, "invalid board profile: " + p)
                for p in problems]
    f: list[Finding] = []

    def err(code, msg, sig=None, gpio=None):
        f.append(Finding("error", code, sig, gpio, msg))

    if not isinstance(assignment, dict):
        return [Finding("error", "format", None, None, "assignment must be an object")]
    if assignment.get("profile") != profile["id"]:
        err("profile", f"assignment is for {assignment.get('profile')!r}, not {profile['id']!r}")
    wifi = assignment.get("wifi")
    if not isinstance(wifi, bool):
        err("format", "wifi must be true or false (ADC2 depends on it)")
        wifi = True
    signals = assignment.get("signals")
    if not isinstance(signals, list):
        return f + [Finding("error", "format", None, None, "signals must be a list")]
    forbidden = _pins(profile, "forbidden")
    needs_check = _pins(profile, "needs_check")
    boot = _pins(profile, "no_safety_output")
    input_only = _pins(profile, "input_only")
    adc1, adc2 = _pins(profile, "adc1"), _pins(profile, "adc2")
    dac = _pins(profile, "dac")
    seen_names, seen_pins = set(), {}
    for s in signals:
        if not isinstance(s, dict) or not isinstance(s.get("name"), str) or not s["name"]:
            err("format", "every signal needs a name")
            continue
        name, g = s["name"], s.get("gpio")
        if name in seen_names:
            err("duplicate-name", f"signal {name} is assigned twice", name, g)
        seen_names.add(name)
        if not _int(g) or g not in profile["gpios"]:
            err("no-such-gpio", f"GPIO {g!r} does not exist on {profile['id']}", name, None)
            continue
        if g in seen_pins:
            err("duplicate-gpio", f"GPIO {g} already used by {seen_pins[g]}", name, g)
        seen_pins.setdefault(g, name)
        direction = s.get("direction")
        safety = s.get("safety_class")
        if direction in ("out", "bidir") and safety is None:
            # Unknown is the cautious reading: an output must say whether it can key
            # a transmitter or move something, or the safety rule could be skipped.
            err("safety", "every output must state its safety_class (none, tx or actuator)",
                name, g)
        safety = "none" if safety is None else safety
        function = s.get("function", "gpio")
        if direction not in DIRECTIONS:
            err("format", f"direction must be one of {sorted(DIRECTIONS)}", name, g)
        if safety not in SAFETY_CLASSES:
            err("format", f"safety_class must be one of {sorted(SAFETY_CLASSES)}", name, g)
        if function not in FUNCTIONS:
            err("format", f"function must be one of {sorted(FUNCTIONS)}", name, g)
        for why in forbidden.get(g, []):
            err("reserved", f"GPIO {g} is reserved ({why})", name, g)
        if safety in ("tx", "actuator"):
            if direction != "out":
                err("safety", f"a {safety} signal must be an output", name, g)
            if s.get("inactive_level") not in ("low", "high"):
                err("safety", "a tx/actuator signal must state its inactive_level; it must "
                    "be held there by hardware while the pin floats at reset", name, g)
            for why in needs_check.get(g, []) + boot.get(g, []):
                err("safety", f"GPIO {g} must not carry {safety} ({why})", name, g)
        elif g in needs_check and s.get("strap_checked") is not True:
            err("strapping", f"GPIO {g} is a strapping pin; set strap_checked after an "
                f"explicit check ({needs_check[g][0]})", name, g)
        if g in input_only and direction in ("out", "bidir"):
            err("input-only", f"GPIO {g} is input only", name, g)
        if g in input_only and s.get("pull") in ("up", "down"):
            err("input-only", f"GPIO {g} has no internal pull; use an external one", name, g)
        if function == "adc":
            if g not in adc1 and g not in adc2:
                err("adc", f"GPIO {g} has no ADC", name, g)
            elif g in adc2 and wifi:
                err("adc2-wifi", f"GPIO {g} is ADC2, not usable with Wi-Fi active", name, g)
            if direction != "in":
                err("adc", "an ADC signal is an input", name, g)
        if function == "dac":
            if g not in dac:
                err("dac", f"GPIO {g} has no DAC", name, g)
            if direction != "out":
                err("dac", "a DAC signal is an output", name, g)
    return f


def errors(findings) -> list[Finding]:
    return [x for x in findings if x.level == "error"]
