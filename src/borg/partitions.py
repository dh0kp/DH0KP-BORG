# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Check an ESP-IDF partition table (CSV) against a board profile (#22).

No device access: this reads text only. `check(text, profile, app_size=None)`
never raises and returns problems; empty means the table passes these rules:
- every entry has an explicit offset and size, no overlap, all inside the flash
  size of the profile, nothing below 0x9000 (bootloader and partition table);
- app partitions are aligned to 0x10000, all others to 0x1000;
- OTA A/B: with any ota_N there is exactly one `otadata` of 0x2000, ota_0 and
  ota_1 exist and all OTA slots have the same size;
- an optional app image size must fit every app slot with a reserve (default 10 %).
Passing these rules says nothing about whether real firmware fits or runs: that
stays an open, empirical question until a build and a bench test show it (#22).
"""
from __future__ import annotations

import csv
import io
import re

FIRST_OFFSET = 0x9000           # bootloader at 0x1000, partition table at 0x8000
APP_ALIGN, DATA_ALIGN = 0x10000, 0x1000
OTADATA_SIZE = 0x2000
MAX_ENTRIES = 95
MAX_NAME = 16
MAX_TEXT_BYTES = 64 * 1024
APP_SUBTYPES = {"factory", "test"} | {f"ota_{n}" for n in range(16)}
DATA_SUBTYPES = {"ota", "phy", "nvs", "coredump", "nvs_keys", "efuse", "undefined",
                 "esphttpd", "fat", "spiffs", "littlefs"}
FLAGS = {"", "encrypted", "readonly"}
_NUM = re.compile(r"^(0x[0-9a-fA-F]+|[0-9]+)([KM]?)$")


def parse_size(text):
    """`0x1000`, `4096`, `24K` or `1M` as an int; None if not a size."""
    m = _NUM.fullmatch(text.strip()) if isinstance(text, str) else None
    if not m:
        return None
    value = int(m.group(1), 0)
    return value * {"": 1, "K": 1024, "M": 1024 * 1024}[m.group(2)]


def parse(text):
    """Entries as dicts, and problems found while reading."""
    out, entries = [], []
    if not isinstance(text, str):
        return [], ["table must be text"]
    if len(text.encode("utf-8")) > MAX_TEXT_BYTES:
        return [], [f"table is larger than {MAX_TEXT_BYTES} bytes"]
    lines = [ln for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
    for row in csv.reader(io.StringIO("\n".join(lines))):
        cells = [c.strip() for c in row]
        where = f"entry {len(entries) + 1}"
        if len(cells) < 5 or len(cells) > 6:
            out.append(f"{where}: expected 5 or 6 columns (name, type, subtype, offset, size, flags)")
            entries.append(None)
            continue
        name, typ, sub, off, size = cells[:5]
        flags = cells[5] if len(cells) == 6 else ""
        e = {"name": name, "type": typ, "subtype": sub, "offset": parse_size(off),
             "size": parse_size(size), "flags": flags}
        where = f"{name or where}"
        if not name or len(name.encode("utf-8")) > MAX_NAME:
            out.append(f"{where}: name must be 1..{MAX_NAME} bytes")
        if typ == "app":
            if sub not in APP_SUBTYPES:
                out.append(f"{where}: unknown app subtype {sub!r}")
        elif typ == "data":
            if sub not in DATA_SUBTYPES:
                out.append(f"{where}: unknown data subtype {sub!r}")
        else:
            out.append(f"{where}: type must be app or data")
        if e["offset"] is None:
            out.append(f"{where}: offset must be given explicitly")
        if e["size"] is None or e["size"] == 0:
            out.append(f"{where}: size must be a positive number")
        if set(f.strip() for f in flags.split(":")) - FLAGS:
            out.append(f"{where}: unknown flags {flags!r}")
        entries.append(e)
    if not entries:
        out.append("table has no entries")
    if len(entries) > MAX_ENTRIES:
        out.append(f"table has more than {MAX_ENTRIES} entries")
    return entries, out


def check(text, profile, app_size=None, reserve=0.10) -> list[str]:
    """Problems of a partition table for a board profile; empty means it passes."""
    try:
        return _check(text, profile, app_size, reserve)
    except Exception as e:  # noqa: BLE001 - a malformed table must not crash the gate
        return [f"table could not be checked: {type(e).__name__}"]


def _check(text, profile, app_size, reserve) -> list[str]:
    flash = profile.get("flash") if isinstance(profile, dict) else None
    mib = flash.get("size_mib") if isinstance(flash, dict) else None
    if type(mib) is not int or mib <= 0:
        return ["profile has no flash.size_mib"]
    if app_size is not None and (type(app_size) is not int or app_size <= 0):
        return ["app_size must be a positive integer"]
    if isinstance(reserve, bool) or not (isinstance(reserve, (int, float)) and 0 <= reserve < 1):
        return ["reserve must be in 0..1"]
    flash_size = mib * 1024 * 1024
    entries, out = parse(text)
    good = [e for e in entries if e and e["offset"] is not None and e["size"]]
    names = [e["name"] for e in entries if e]
    for n in sorted({n for n in names if names.count(n) > 1}):
        out.append(f"{n}: name appears twice")

    for e in good:
        start, end = e["offset"], e["offset"] + e["size"]
        align = APP_ALIGN if e["type"] == "app" else DATA_ALIGN
        if start < FIRST_OFFSET:
            out.append(f"{e['name']}: starts below 0x{FIRST_OFFSET:x} (bootloader/partition table)")
        if start % align:
            out.append(f"{e['name']}: offset 0x{start:x} is not aligned to 0x{align:x}")
        if e["size"] % DATA_ALIGN:
            out.append(f"{e['name']}: size 0x{e['size']:x} is not a multiple of 0x{DATA_ALIGN:x}")
        if end > flash_size:
            out.append(f"{e['name']}: ends at 0x{end:x}, beyond the {mib} MiB flash")
    ordered = sorted(good, key=lambda e: e["offset"])
    for a, b in zip(ordered, ordered[1:]):
        if a["offset"] + a["size"] > b["offset"]:
            out.append(f"{a['name']} and {b['name']} overlap")

    apps = [e for e in good if e["type"] == "app"]
    ota = [e for e in apps if e["subtype"].startswith("ota_")]
    otadata = [e for e in good if e["type"] == "data" and e["subtype"] == "ota"]
    if not apps:
        out.append("table has no app partition")
    if ota:
        subs = {e["subtype"] for e in ota}
        if not {"ota_0", "ota_1"} <= subs:
            out.append("OTA A/B needs ota_0 and ota_1")
        if len(subs) != len(ota):
            out.append("an OTA slot appears twice")
        if len({e["size"] for e in ota}) > 1:
            out.append("OTA slots differ in size")
        if len(otadata) != 1:
            out.append("OTA needs exactly one otadata partition")
        elif otadata[0]["size"] != OTADATA_SIZE:
            out.append(f"otadata must be 0x{OTADATA_SIZE:x}")
    elif otadata:
        out.append("otadata without OTA slots")

    if app_size is not None:
        need = int(app_size * (1 + reserve) + 0.999999)
        for e in apps:
            if e["size"] < need:
                out.append(f"{e['name']}: 0x{e['size']:x} is smaller than the app image "
                           f"0x{app_size:x} plus {round(reserve * 100)} % reserve")
    return out


def summary(text) -> dict:
    """Slot sizes and used bytes of a table that passed `check`."""
    entries, _ = parse(text)
    apps = [e for e in entries if e["type"] == "app"]
    used = sum(e["size"] for e in entries)
    return {"app_slots": {e["name"]: e["size"] for e in apps},
            "ota": any(e["subtype"].startswith("ota_") for e in apps),
            "used_bytes": used, "verified_on_hardware": False}
