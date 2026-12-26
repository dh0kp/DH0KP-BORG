#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Validate HQF reports (borg.hqf-report v1, #22).
Usage: validate_hqf.py REPORT.json [REPORT.json ...]   (exit 0 = all valid)"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from borg.hqf import summary, validate  # noqa: E402


def main(argv) -> int:
    if len(argv) < 2:
        print(__doc__.strip().splitlines()[-1], file=sys.stderr)
        return 2
    bad = 0
    for name in argv[1:]:
        try:
            with open(name, encoding="utf-8") as f:
                report = json.load(f)
        except (OSError, ValueError) as e:
            print(f"{name}: cannot read: {e}", file=sys.stderr)
            return 2
        problems = validate(report)
        for p in problems:
            print(f"{name}: {p}")
        if problems:
            bad += 1
        else:
            s = summary(report)
            print(f"{name}: valid, {s['counts']}, bench evidence: {s['bench_evidence']}, "
                  "acceptance: no")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
