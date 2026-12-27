#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Check the hardware pool register (#144): python3 tools/check_pool.py [hardware/pool.json]

Read only. Prints one line per lot and every problem; exit 0 valid, 1 problems,
2 unreadable. free = qualified or returned units without a holder; arrived but
not yet qualified units are shown as unverified, never as free.
"""
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg.pool import STATES, validate  # noqa: E402


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    path = pathlib.Path(argv[0]) if argv else ROOT / "hardware/pool.json"
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        print(f"{path}: cannot read: {e}", file=sys.stderr)
        return 2
    problems = validate(doc)
    if not problems:
        for lot in doc["lots"]:
            st = lot["states"]
            free = st.get("qualified", 0) + st.get("returned", 0)
            parts = " ".join(f"{s}={st[s]}" for s in STATES if st.get(s))
            free = "?" if lot["quantity"] == "unknown" else free   # unknown stock: never claim free units
            print(f"{lot['id']:<22} qty={lot['quantity']!s:<8} free={free!s:<4} {parts}")
    for pr in problems:
        print(f"error: {pr}")
    print(f"{path.name}: {'ok' if not problems else f'{len(problems)} problems'}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
