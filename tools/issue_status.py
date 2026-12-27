#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Check the status labels and status blocks of all issues (#1).

    python3 tools/issue_status.py                    # live, via gh (read only)
    python3 tools/issue_status.py --input DUMP.json  # offline, a saved dump

Run at lane start, at lane end and after each PR merge. Exit 0: no errors,
1: errors (printed), 2: usage or unreadable input. Changes nothing on GitHub.
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from borg.issue_status import check_all  # noqa: E402

REPO = "dh0kp/DH0KP-BORG"
TRUSTED = "dh0kp"


def gh(*args):
    out = subprocess.run(["gh", *args, "-R", REPO], check=True, capture_output=True, text=True, timeout=120).stdout
    return json.loads(out)


def normalise(raw):
    issues = []
    for i in raw:
        issues.append({
            "number": i["number"], "title": i.get("title", ""), "state": i.get("state", "OPEN"),
            "labels": [x["name"] if isinstance(x, dict) else x for x in i.get("labels") or ()],
            "comments": [{"author": (c.get("author") or {}).get("login", "") if isinstance(c.get("author"), dict)
                          else c.get("author", ""), "body": c.get("body", "")} for c in i.get("comments") or ()],
        })
    return issues


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--input", help='JSON {"issues": [...], "prs": [...]} as gh --json gives them')
    a = ap.parse_args(argv)
    try:
        if a.input:
            data = json.loads(Path(a.input).read_text(encoding="utf-8"))
            raw, prs = data["issues"], data.get("prs", [])
        else:
            raw = gh("issue", "list", "--state", "all", "--limit", "500", "--json", "number,title,state,labels,comments")
            prs = gh("pr", "list", "--state", "open", "--limit", "200", "--json", "number,title,body")
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    findings = check_all(normalise(raw), TRUSTED, prs)
    for x in findings:
        print(f"{x.level}: #{x.number}: {x.code}: {x.message}")
    errors = sum(x.level == "error" for x in findings)
    print(f"{len(raw)} issues, {errors} errors, {len(findings) - errors} warnings")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
