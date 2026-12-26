#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Check an ESP-IDF partition table against a board profile (#22). Reads files only.
Usage: check_partitions.py PROFILE.json TABLE.csv [APP_IMAGE_BYTES]   (exit 0 = passes)"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from borg.partitions import check, summary  # noqa: E402


def main(argv) -> int:
    if len(argv) not in (3, 4):
        print(__doc__.strip().splitlines()[-1], file=sys.stderr)
        return 2
    try:
        profile = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
        text = Path(argv[2]).read_text(encoding="utf-8")
        app_size = int(argv[3], 0) if len(argv) == 4 else None
    except (OSError, ValueError) as e:
        print(f"cannot read input: {e}", file=sys.stderr)
        return 2
    if app_size is not None and app_size <= 0:
        print("APP_IMAGE_BYTES must be positive", file=sys.stderr)
        return 2
    problems = check(text, profile, app_size)
    for p in problems:
        print(f"{argv[2]}: {p}")
    if problems:
        return 1
    s = summary(text)
    slots = ", ".join(f"{k} 0x{v:x}" for k, v in s["app_slots"].items())
    print(f"{argv[2]}: passes, app slots: {slots}, OTA: {s['ota']}, "
          "verified on hardware: no")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
