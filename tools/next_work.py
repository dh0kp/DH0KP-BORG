#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""List the ready work packages in the order the lane takes them (#1).

    python3 tools/next_work.py                    # live, via gh (read only)
    python3 tools/next_work.py --first            # only the number of the next one
    python3 tools/next_work.py --input DUMP.json  # offline, {"issues": [...], "prs": [...]}

Exit 0: at least one candidate, 1: none, 2: usage or unreadable input.
Changes nothing on GitHub; claiming stays a step of the lane (AGENTS.md).
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from borg.next_work import NO_PRIORITY, candidates  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
from issue_status import gh, normalise  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--input", help='JSON {"issues": [...], "prs": [...]} as gh --json gives them')
    ap.add_argument("--first", action="store_true", help="print only the number of the next candidate")
    a = ap.parse_args(argv)
    try:
        if a.input:
            data = json.loads(Path(a.input).read_text(encoding="utf-8"))
            raw, prs = data["issues"], data.get("prs", [])
        else:
            raw = gh("issue", "list", "--state", "open", "--limit", "500", "--json", "number,title,state,labels")
            prs = gh("pr", "list", "--state", "open", "--limit", "200", "--json", "number,title,body")
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    found = candidates(normalise(raw), prs)
    if a.first:
        if found:
            print(found[0].number)
    else:
        for c in found:
            p = "P?" if c.priority == NO_PRIORITY else f"P{c.priority}"
            print(f"#{c.number}\t{p}\t{c.title}")
        print(f"{len(found)} ready")
    return 0 if found else 1


if __name__ == "__main__":
    sys.exit(main())
