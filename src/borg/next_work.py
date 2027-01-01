# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Pick the next work package for the lane (#1, operator 2027-01-02: find new work on your own).

Pure functions over the same plain dicts as borg.issue_status, so the choice
runs offline on a JSON export; tools/next_work.py fetches the live state. Read
only: it never claims, labels or comments.

A candidate is an open issue with the label status:ready, without kind:tracking
and without needs:operator-decision, that no open PR names (borg.issue_status.pr_refs).
Order: priority from the title (the first P0..P3 in it, no priority last), then
the issue number. Whether a candidate needs hardware, a lab allocation or an
operator GO is not visible here: the lane reads the issue before it claims it.
"""
import re
from dataclasses import dataclass

from borg.issue_status import DECISION, TRACKING, pr_refs

READY = "status:ready"
NO_PRIORITY = 9
PRIORITY = re.compile(r"\bP([0-3])\b")


@dataclass(frozen=True)
class Candidate:
    number: int
    priority: int
    title: str


def priority(title) -> int:
    m = PRIORITY.search(title or "")
    return int(m.group(1)) if m else NO_PRIORITY


def candidates(issues, prs=()) -> list[Candidate]:
    taken = pr_refs(prs)
    out = []
    for i in issues:
        labels = set(i.get("labels") or ())
        if (i.get("state", "OPEN").upper() != "OPEN" or READY not in labels or TRACKING in labels
                or DECISION in labels or i["number"] in taken):
            continue
        out.append(Candidate(i["number"], priority(i.get("title")), i.get("title", "")))
    return sorted(out, key=lambda c: (c.priority, c.number))
