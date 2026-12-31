#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Check node profiles (borg.node-profile v1, #276) against their board profile. Reads files only.
Usage: check_node_profile.py NODE.json [NODE.json ...]   (exit 0 = all pass)"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from borg.node_profile import check  # noqa: E402


def main(argv) -> int:
    if len(argv) < 2:
        print(__doc__.strip().splitlines()[-1], file=sys.stderr)
        return 2
    bad = 0
    for name in argv[1:]:
        try:
            doc = json.loads(Path(name).read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            print(f"{name}: cannot read: {e}", file=sys.stderr)
            return 2
        problems = check(doc)
        for p in problems:
            print(f"{name}: {p}")
        if problems:
            bad += 1
        else:
            print(f"{name}: passes, verified on hardware: no")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
