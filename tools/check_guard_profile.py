#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Check station guard profiles (borg.guard-profile 0.1, #5):

    python3 tools/check_guard_profile.py FILE [FILE ...]

Exit 0 = every profile is valid and its timeouts are consistent. That is not a
TX release and not a measurement.
"""
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
from borg import guard_profile  # noqa: E402


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if not argv:
        print(__doc__.strip(), file=sys.stderr)
        return 2
    rc = 0
    for name in argv:
        try:
            errs = guard_profile.check(guard_profile.load(name))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
            errs = [f"cannot read: {e}"]
        for e in errs:
            print(f"{name}: {e}")
        if errs:
            rc = 1
        else:
            print(f"{name}: ok (consistent; not a release, not a measurement)")
    return rc


if __name__ == "__main__":
    sys.exit(main())
