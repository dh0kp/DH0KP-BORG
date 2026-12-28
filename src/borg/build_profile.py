# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Build profiles (contract borg.build-profile v1, #22): does a firmware build
fit the board it names? Text and JSON only: no build, no device.

`check(build, root=None)` never raises and returns problems; empty means:
- the board profile exists in hardware/boards/ and `target` matches its chip;
- a build that requires PSRAM names a board whose profile says PSRAM is
  `present`; `unknown` is not enough (no PSRAM assumption, #22);
- the partition table, a relative path inside the repository, passes
  `borg.partitions.check` for that board, including the app image size with
  reserve when `app_image_bytes` is known;
- `pins`, when given, is a relative .json pin assignment inside the repository
  for the same board profile that `borg.board.check` passes without errors and
  that names exactly one transmit-class signal (the PTT line). `ptt_gpio()`
  gives its GPIO, which the firmware log must report (`borg.fwlog`).
A build without `app_image_bytes` passes with budget `unknown`: nothing was built.
Passing is never a hardware acceptance (AGENTS.md).
"""
from __future__ import annotations

import json
import re
from pathlib import Path, PurePosixPath

from borg import partitions
from borg import board as board_mod
from borg.board import validate_profile

SCHEMA, VERSION = "borg.build-profile", 1
KEYS = {"schema", "version", "id", "status", "target", "board_profile", "partition_table",
        "psram", "app_image_bytes", "pins"}
REQUIRED = KEYS - {"app_image_bytes", "pins"}
TARGETS = {"esp32", "esp32s2", "esp32s3", "esp32c3", "esp32c6"}
PSRAM_NEEDS = {"none", "optional", "required"}
STATUSES = {"proposal", "draft"}
# Known chip model prefixes (Espressif datasheets). The classic ESP32 has its own
# list: "ESP32-" alone would also match ESP32-H2, -C2, -C5 or -P4.
CHIP_PREFIXES = (
    ("ESP32-D0WD", "esp32"), ("ESP32-D2WD", "esp32"), ("ESP32-S0WD", "esp32"),
    ("ESP32-U4WDH", "esp32"), ("ESP32-PICO", "esp32"),
    ("ESP32-S2", "esp32s2"), ("ESP32-S3", "esp32s3"),
    ("ESP32-C3", "esp32c3"), ("ESP32-C6", "esp32c6"),
)
BUILD_ID = re.compile(r"^[a-z0-9][a-z0-9-]{2,63}$")
ROOT = Path(__file__).resolve().parents[2]


def chip_target(model) -> str | None:
    """ESP-IDF target for a chip model such as ESP32-D0WD-V3 or ESP32-S3.
    Only known model prefixes map to a target, and a digit right after the
    prefix makes it another chip (ESP32-C61). Any other model, e.g. ESP32-H2,
    ESP32-C2 or ESP32-P4, gives None, so a build never matches it by default.
    Limit: a future chip named with a letter after a known prefix would still
    match; new chips need a review of this table."""
    if not isinstance(model, str):
        return None
    m = model.upper()
    for prefix, target in CHIP_PREFIXES:
        # The next character must not be a digit: ESP32-C61 is its own chip, not a C6.
        if m.startswith(prefix) and not m[len(prefix):len(prefix) + 1].isdigit():
            return target
    return None


def load_board(board_id, root: Path):
    """(profile, problems) for `board_id`: the profile must exist once and be valid."""
    found, broken = [], []
    for f in sorted((root / "hardware" / "boards").glob("*.v1.json")):
        try:
            doc = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            broken.append(f.name)          # could hold the same id: never skip silently
            continue
        if isinstance(doc, dict) and doc.get("id") == board_id:
            found.append((f.name, doc))
    if broken:
        return None, [f"board profile file {n} cannot be read or parsed" for n in broken]
    if not found:
        return None, ["board_profile must name a profile in hardware/boards/"]
    if len(found) > 1:
        return None, [f"board_profile {board_id} is defined in {len(found)} files: "
                      + ", ".join(n for n, _ in found)]
    name, doc = found[0]
    bad = validate_profile(doc)
    if bad:
        return None, [f"board profile {name} is invalid: {p}" for p in bad]
    return doc, []


def _table_path(value, root: Path, suffix=".csv"):
    if not (isinstance(value, str) and value.endswith(suffix) and len(value) <= 200):
        return None
    p = PurePosixPath(value)
    if p.is_absolute() or ".." in p.parts or "\\" in value:
        return None
    full = (root / Path(*p.parts)).resolve()
    if not full.is_relative_to(root.resolve()):
        return None                       # a symlink pointing out of the repository
    return full


def check(build, root=None) -> list[str]:
    """Problems of a build profile; empty means it passes. Never raises."""
    try:
        return _check(build, Path(root) if root else ROOT)
    except Exception as e:  # noqa: BLE001 - a malformed document must not crash the gate
        return [f"build could not be checked: {type(e).__name__}"]


def _check(b, root: Path) -> list[str]:
    if not isinstance(b, dict):
        return ["build must be an object"]
    out = [f"unknown field {k!r}" for k in sorted(set(b) - KEYS, key=str)]
    out += [f"missing field {k!r}" for k in sorted(REQUIRED - set(b))]
    if b.get("schema") != SCHEMA or type(b.get("version")) is not int or b["version"] != VERSION:
        out.append(f"schema must be {SCHEMA} version {VERSION}")
    if not (isinstance(b.get("id"), str) and BUILD_ID.fullmatch(b["id"])):
        out.append("id must be 3..64 lowercase letters, digits or hyphens")
    for k in ("status", "target", "psram", "board_profile", "partition_table"):
        if k in b and not isinstance(b[k], str):
            b = dict(b, **{k: None})     # report it below with its own message
    if b.get("status") not in STATUSES:
        out.append(f"status must be one of {sorted(STATUSES)}")
    if b.get("target") not in TARGETS:
        out.append(f"target must be one of {sorted(TARGETS)}")
    if b.get("psram") not in PSRAM_NEEDS:
        out.append(f"psram must be one of {sorted(PSRAM_NEEDS)}")
    size = b.get("app_image_bytes")
    if size is not None and (type(size) is not int or size <= 0):
        out.append("app_image_bytes must be a positive integer or absent")
        size = None

    if isinstance(b.get("board_profile"), str):
        board, bad = load_board(b["board_profile"], root)
    else:
        board, bad = None, ["board_profile must name a profile in hardware/boards/"]
    if board is None:
        return out + bad
    chip = board.get("chip") if isinstance(board.get("chip"), dict) else {}
    if b.get("target") in TARGETS and chip_target(chip.get("model")) != b["target"]:
        out.append(f"target {b['target']} does not match the board chip {chip.get('model')!r}")
    if b.get("psram") == "required" and board.get("psram") != "present":
        out.append(f"build requires PSRAM, but the board profile says psram is "
                   f"{board.get('psram')!r}; only 'present' counts")

    path = _table_path(b.get("partition_table"), root)
    if path is None:
        out.append("partition_table must be a relative .csv path inside the repository")
        return out
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        out.append("partition_table cannot be read")
        return out
    out += [f"partition_table: {p}" for p in partitions.check(text, board, app_size=size)]
    if "pins" in b:
        out += [f"pins: {p}" for p in _pins_problems(b["pins"], b.get("board_profile"), board, root)]
    return out


def _load_pins(value, root: Path):
    path = _table_path(value, root, suffix=".json")
    if path is None:
        raise ValueError("must be a relative .json path inside the repository")
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        raise ValueError("cannot be read or parsed") from None
    if not isinstance(doc, dict) or not isinstance(doc.get("signals"), list):
        raise ValueError("must be a pin assignment with a signals list")
    return doc


def _tx_signals(doc) -> list:
    return [s for s in doc["signals"] if isinstance(s, dict) and s.get("safety_class") == "tx"]


def _pins_problems(value, board_id, board, root: Path) -> list[str]:
    try:
        doc = _load_pins(value, root)
    except ValueError as e:
        return [str(e)]
    out = []
    if doc.get("profile") != board_id:
        out.append(f"assignment is for {doc.get('profile')!r}, the build names {board_id!r}")
    out += [f"{f.code}: {f.message}" for f in board_mod.check(board, doc) if f.level == "error"]
    tx = _tx_signals(doc)
    if len(tx) != 1 or not isinstance(tx[0].get("gpio"), int) or isinstance(tx[0].get("gpio"), bool):
        out.append(f"needs exactly one transmit-class signal with a GPIO, found {len(tx)}")
    return out


def ptt_gpio(build, root=None) -> int | None:
    """GPIO of the PTT line of a passing build with `pins`; None without pins.
    Raises ValueError when the build does not pass `check`."""
    problems = check(build, root)
    if problems:
        raise ValueError("build does not pass check: " + "; ".join(problems))
    if "pins" not in build:
        return None
    return _tx_signals(_load_pins(build["pins"], Path(root) if root else ROOT))[0]["gpio"]


def summary(build, root=None) -> dict:
    """App slot size and budget state; raises ValueError unless `check` passes."""
    problems = check(build, root)
    if problems:
        raise ValueError("build does not pass check: " + "; ".join(problems))
    root = Path(root) if root else ROOT
    text = _table_path(build["partition_table"], root).read_text(encoding="utf-8")
    slots = partitions.summary(text)["app_slots"]
    size = build.get("app_image_bytes")
    return {"smallest_app_slot": min(slots.values()),
            "budget": "unknown" if size is None else "fits",
            "verified_on_hardware": False}


FW_DIR = Path("firmware") / "borg-node"
KCONFIG_DEFAULTS = {"BORG_PTT_GPIO": 27, "BORG_RXD_GPIO": 35}     # main/Kconfig.projbuild


def _defaults(text) -> dict:
    out = {}
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("CONFIG_") and "=" in line:
            k, v = line[7:].split("=", 1)
            out[k] = v.strip().strip('"')
    return out


def sdkconfig_problems(build, root=None) -> list[str]:
    """Does firmware/borg-node configure exactly this build? sdkconfig.defaults, then
    sdkconfig.defaults.<target> (ESP-IDF reads it after the first for that target):
    the partition table and, with `pins`, the PTT and radio TXD GPIOs. Never raises."""
    root = Path(root) if root else ROOT
    try:
        problems = check(build, root)
        if problems:
            return problems
        cfg = dict(KCONFIG_DEFAULTS)
        cfg.update(_defaults((root / FW_DIR / "sdkconfig.defaults").read_text(encoding="utf-8")))
        extra = root / FW_DIR / f"sdkconfig.defaults.{build['target']}"
        if extra.is_file():
            cfg.update(_defaults(extra.read_text(encoding="utf-8")))
        out = []
        if cfg.get("PARTITION_TABLE_CUSTOM_FILENAME") != f"../../{build['partition_table']}":
            out.append(f"sdkconfig uses partition table {cfg.get('PARTITION_TABLE_CUSTOM_FILENAME')!r}, "
                       f"the build profile {build['partition_table']!r}")
        if "pins" in build:
            doc = _load_pins(build["pins"], root)
            rxd = [x["gpio"] for x in doc["signals"] if isinstance(x, dict)
                   and x.get("name") == "radio_txd" and x.get("direction") == "in"]
            want = {"BORG_PTT_GPIO": str(ptt_gpio(build, root)),
                    "BORG_RXD_GPIO": str(rxd[0]) if len(rxd) == 1 else None}
            for k, v in want.items():
                if v is None:
                    out.append(f"pins: needs exactly one radio_txd input for {k}")
                elif str(cfg.get(k)) != v:
                    out.append(f"sdkconfig {k}={cfg.get(k)}, the pin assignment says {v}")
        return out
    except Exception as e:  # noqa: BLE001 - a gate must not crash
        return [f"sdkconfig could not be checked: {type(e).__name__}"]
