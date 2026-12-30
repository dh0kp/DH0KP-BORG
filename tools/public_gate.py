#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Public content and privacy gate, fail closed (#25, docs/PUBLIC_GATE.md).

    python3 tools/public_gate.py                 # every git-tracked file
    python3 tools/public_gate.py PATH [PATH ...] # only these files/directories
    python3 tools/public_gate.py --json          # machine-readable findings

Prints ``path:line: rule`` with the match masked. Exit 0: no findings,
1: findings, 2: the file list could not be built (git missing or failing).
Changes nothing.
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg import publicgate  # noqa: E402


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("paths", nargs="*", help="files or directories (default: git ls-files)")
    ap.add_argument("--root", default=str(ROOT), help="repository root (default: this checkout)")
    ap.add_argument("--json", action="store_true", help="print findings as JSON")
    args = ap.parse_args(argv)
    root = Path(args.root).resolve()
    try:
        paths = publicgate.expand(root, args.paths) if args.paths else None
        findings = publicgate.run(root, paths)
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"public_gate: cannot list files: {type(exc).__name__}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps({"findings": [f.as_dict() for f in findings], "count": len(findings)}, indent=2))
    else:
        for f in findings:
            print(f.format())
        print(f"public_gate: {len(findings)} finding(s)", file=sys.stderr)
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
