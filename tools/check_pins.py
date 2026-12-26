#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Check a pin assignment against a board profile, without hardware (#22).
Usage: check_pins.py PROFILE.json ASSIGNMENT.json   (exit 0 = no errors)"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from borg.board import check, errors, load_profile  # noqa: E402


def main(argv) -> int:
    if len(argv) != 3:
        print(__doc__.strip().splitlines()[-1], file=sys.stderr)
        return 2
    try:
        profile = load_profile(argv[1])
        with open(argv[2], encoding="utf-8") as f:
            assignment = json.load(f)
    except (OSError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    findings = check(profile, assignment)
    for x in findings:
        where = f" GPIO {x.gpio}" if x.gpio is not None else ""
        print(f"{x.level}: {x.code}: {x.signal or '-'}{where}: {x.message}")
    return 1 if errors(findings) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
