# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Check the UART log of the BORG node firmware skeleton (#22, #23).

The firmware (firmware/borg-node) prints, after each boot:

  BORG BOOT fw=.. idf=.. model=N rev=N cores=N features=0x.. flash=BYTES reset=N radio=off|wifi gpio_out=none|ptt_od:N rxd=N@BAUD
  BORG PART name=.. type=N subtype=N offset=0x.. size=0x..     (one per partition)
  BORG HB n=N up_ms=N heap=N [rxd_bytes=N] [aud=r|t|rt|- afr=N are=N]   (every 2 s)
  BORG PTT ... / BORG RXD ...                                  (0.3.x: PTT state, radio TXD bytes; not checked)

`check(text, board, table, ptt_gpio=27)` never raises and returns problems for the **last**
boot in the log; empty means the boot matches the board profile and the
partition table, and the heartbeat runs. That is evidence for "boots and
reports" only: it says nothing about RF, whether PTT really releases, the guard, Wi-Fi or any pin.
"""
from __future__ import annotations

import re

from borg import partitions
from borg.build_profile import chip_target

MAX_LOG_BYTES = 1024 * 1024
HEARTBEAT_MS = 2000
MIN_HEARTBEATS = 3
CHIP_MODEL_ESP32 = 1                  # esp_chip_model_t CHIP_ESP32
# esp_chip_model_t per ESP-IDF target (esp_chip_info.h); the board profile's chip gives the target.
CHIP_MODELS = {"esp32": 1, "esp32s2": 2, "esp32s3": 9, "esp32c3": 5, "esp32c6": 13}
_KV = re.compile(r"(\w+)=(\S+)")
_LINE = re.compile(r"^BORG (BOOT|PART|HB) (.*)$")
# esp_reset_reason_t values accepted for the last boot: power-on (also EN/RTS
# after flashing) and external pin. Panic (4), watchdogs (5-7), brownout (9)
# and all others fail.
GOOD_RESET = {1: "POWERON", 2: "EXT"}
# ROM, panic and brownout output: after the last BORG BOOT it means the board
# reset or crashed again, so the log does not show a stable run.
_CRASH = re.compile(r"rst:0x|Guru Meditation|Brownout detector|abort\(\) was called|"
                    r"Backtrace:|Rebooting\.\.\.|panic", re.IGNORECASE)
_TYPES = {"app": 0x00, "data": 0x01}
PSEUDO_TYPES = {0x02, 0x03}           # ESP_PARTITION_TYPE_BOOTLOADER, _PARTITION_TABLE
_SUBTYPES = {"app": {"factory": 0x00, "test": 0x20, **{f"ota_{i}": 0x10 + i for i in range(16)}},
             "data": {"ota": 0x00, "phy": 0x01, "nvs": 0x02, "coredump": 0x03, "nvs_keys": 0x04,
                      "efuse": 0x05, "undefined": 0x06, "esphttpd": 0x80, "fat": 0x81,
                      "spiffs": 0x82, "littlefs": 0x83}}


def _fields(rest: str) -> dict:
    return dict(_KV.findall(rest))


def parse(text: str) -> dict:
    """The lines of the last boot: {"boot", "parts", "beats", "crash"}; crash holds
    ROM/panic/brownout lines that came after the last BORG BOOT."""
    boot, parts, beats, crash = None, [], [], []
    for raw in text.splitlines():
        m = _LINE.match(raw.strip())
        if not m:
            if boot is not None and _CRASH.search(raw):
                crash.append(raw.strip()[:120])
            continue                    # ROM and bootloader output, logs
        kind, f = m.group(1), _fields(m.group(2))
        if kind == "BOOT":
            boot, parts, beats, crash = f, [], [], []
        elif boot is not None:
            (parts if kind == "PART" else beats).append(f)
    return {"boot": boot, "parts": parts, "beats": beats, "crash": crash}


def _int(v, base=10):
    try:
        return int(v, base)
    except (TypeError, ValueError):
        return None


def _revision(text) -> int | None:
    """Board profile 'v3.1' -> 301, as esp_chip_info reports it."""
    m = re.fullmatch(r"v(\d+)\.(\d+)", text or "")
    return int(m.group(1)) * 100 + int(m.group(2)) if m else None


def check(text, board: dict, table: str, ptt_gpio=27) -> list[str]:
    """ptt_gpio: the PTT line of the build's pin assignment (build_profile.ptt_gpio);
    27 is the classic K1 adapter V1.1, the default before builds named their pins."""
    try:
        return _check(text, board, table, ptt_gpio)
    except Exception as e:              # the docstring promises no exception
        return [f"log could not be checked: {type(e).__name__}"]


# Outputs the firmware may report: none, or the build's PTT GPIO open-drain (#30):
# GPIO27 on the classic K1 adapter V1.1, GPIO17 on the S3 (#23).
GPIO_OUT = ("none", "ptt_od:27")     # classic default, kept for callers


def _check(text, board: dict, table: str, ptt_gpio=27) -> list[str]:
    if not isinstance(text, str):
        return ["log must be text"]
    if len(text) > MAX_LOG_BYTES:                # characters; the CLI limits the bytes
        return [f"log is longer than {MAX_LOG_BYTES} characters"]
    log = parse(text)
    b = log["boot"]
    if b is None:
        return ["no 'BORG BOOT' line: the firmware did not start or the log is incomplete"]
    out = []
    if b.get("radio") not in ("off", "wifi"):        # wifi: provisioned agent (#22), no BT
        out.append(f"radio must be off or wifi, log says {b.get('radio')!r}")
    if type(ptt_gpio) is not int:
        return out + ["ptt_gpio must be an integer"]
    if b.get("gpio_out") not in ("none", f"ptt_od:{ptt_gpio}"):
        out.append(f"gpio_out must be none or ptt_od:{ptt_gpio}, log says {b.get('gpio_out')!r}")
    reset = _int(b.get("reset"))
    if reset not in GOOD_RESET:
        out.append(f"reset reason {b.get('reset')!r} is not a clean start "
                   f"({', '.join(f'{k}={v}' for k, v in GOOD_RESET.items())})")
    out += [f"reset or crash after the last boot: {c}" for c in log["crash"][:5]]
    chip = board.get("chip") if isinstance(board, dict) else None
    flash = board.get("flash") if isinstance(board, dict) else None
    if not isinstance(chip, dict) or not isinstance(flash, dict):
        return out + ["board profile needs chip and flash objects"]
    for k, v in (("chip.revision", chip.get("revision")), ("chip.cores", chip.get("cores")),
                 ("flash.size_mib", flash.get("size_mib"))):
        if v is None:
            out.append(f"board profile has no {k}; it cannot be compared")
    want_model = CHIP_MODELS.get(chip_target(chip.get("model")))
    if want_model is None:
        out.append(f"board profile chip {chip.get('model')!r} has no known esp_chip_model_t")
    elif _int(b.get("model")) != want_model:
        out.append(f"chip model {b.get('model')!r} is not {chip.get('model')} ({want_model})")
    rev = _revision(chip.get("revision"))
    if rev is None and chip.get("revision") is not None:
        out.append(f"board profile revision {chip.get('revision')!r} is not in the form vN.M; "
                   "it cannot be compared")
    elif rev is not None and _int(b.get("rev")) != rev:
        out.append(f"chip revision {b.get('rev')!r}, board profile says {chip.get('revision')} ({rev})")
    if chip.get("cores") is not None and _int(b.get("cores")) != chip["cores"]:
        out.append(f"cores {b.get('cores')!r}, board profile says {chip['cores']}")
    if flash.get("size_mib") is not None and _int(b.get("flash")) != flash["size_mib"] * 1024 * 1024:
        out.append(f"flash {b.get('flash')!r} bytes, board profile says {flash['size_mib']} MiB")
    entries, problems = partitions.parse(table)
    out += [f"partition table: {p}" for p in problems]
    seen = {}
    for p in log["parts"]:
        if _int(p.get("type")) in PSEUDO_TYPES:
            continue                    # bootloader / partition table as listed by newer ESP-IDF
        if p.get("name") in seen:
            out.append(f"partition {p.get('name')} appears more than once in the log")
        seen[p.get("name")] = (_int(p.get("type")), _int(p.get("subtype")),
                               _int(p.get("offset"), 16), _int(p.get("size"), 16))
    names = set()
    for e in entries:
        if not e:
            continue
        names.add(e["name"])
        want = (_TYPES.get(e["type"]), _SUBTYPES.get(e["type"], {}).get(e["subtype"]),
                e["offset"], e["size"])
        got = seen.get(e["name"])
        if got is None:
            out.append(f"partition {e['name']} missing in the log")
        elif got != want:
            out.append(f"partition {e['name']}: log has type/subtype/offset/size {got}, "
                       f"table has {want}")
    out += [f"partition {n} in the log is not in the table" for n in seen if n not in names]
    beats = log["beats"]
    if len(beats) < MIN_HEARTBEATS:
        out.append(f"{len(beats)} heartbeats after the last boot, need at least {MIN_HEARTBEATS}")
    prev = None
    for f in beats:
        n, up = _int(f.get("n")), _int(f.get("up_ms"))
        if n is None or up is None or _int(f.get("heap")) is None:
            out.append(f"heartbeat with unreadable fields: {f}")
            break
        if prev is not None:
            if n != prev[0] + 1:
                out.append(f"heartbeat {n} follows {prev[0]}: a line was lost or the counter jumped")
                break
            gap = up - prev[1]
            if not 0.8 * HEARTBEAT_MS <= gap <= 1.2 * HEARTBEAT_MS:
                out.append(f"heartbeat gap {gap} ms, expected {HEARTBEAT_MS} ms +- 20 %")
                break
        prev = (n, up)
    return out


def summary(text, board, table, ptt_gpio=27) -> dict:
    log = parse(text) if isinstance(text, str) else {"boot": None, "beats": []}
    b = log["boot"] or {}
    return {"fw": b.get("fw"), "idf": b.get("idf"), "heartbeats": len(log["beats"]),
            "problems": check(text, board, table, ptt_gpio),
            "scope": "boot and UART report only; no RF, PTT, guard, Wi-Fi or pin evidence"}
