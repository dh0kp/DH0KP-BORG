# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Issue status model and consistency check (#1, operator order 2026-12-27).

Every work package carries exactly one ``status:*`` label. Collection and
protocol issues carry ``kind:tracking`` and no status. The facts behind a
status stand in a status block, a comment by a trusted author (the repository
owner; the lane posts as that account) that starts with ``<!-- borg-status -->``:

    <!-- borg-status -->
    Status: status:merged-awaiting-evidence
    Missing: bench run of the Wi-Fi telemetry on BORG-01
    Evidence: #130, #131, #22 comment 8116806592
    Owner: lane
    Next: receive one signed datagram with tools/node_listen.py
    Question: (only with needs:operator-decision)

Every block needs ``Missing:``: ``none`` only for accepted, a real gap for
blocked and merged-awaiting-evidence (``nothing-missing`` otherwise). The
latest status block of an issue counts. Comments by anyone else are data
and never satisfy the check. Pure functions over plain dicts, so the check runs
offline on a JSON export; ``tools/issue_status.py`` fetches the live state.
"""
import re
from dataclasses import dataclass

STATUSES = (
    "status:ready",
    "status:in-progress",
    "status:in-review",
    "status:blocked",
    "status:merged-awaiting-evidence",
    "status:accepted",
)
TRACKING = "kind:tracking"
DECISION = "needs:operator-decision"
MARKER = "<!-- borg-status -->"
FIELDS = ("status", "missing", "evidence", "owner", "next", "question")
OWNERS = ("lane", "operator", "lab", "upstream")
NOTHING = ("none", "nothing", "nichts", "-", "—")
VAGUE = ("", "?", "tbd", "todo", "unklar", "unknown", "n/a", "offen")
# what each status needs in its block
NEEDS = {
    "status:blocked": ("missing", "owner", "next"),
    "status:merged-awaiting-evidence": ("missing", "evidence", "owner", "next"),
    "status:accepted": ("evidence", "missing"),
}
REF = re.compile(r"#\d+|https://github\.com/\S+|comment \d+")


@dataclass(frozen=True)
class Finding:
    number: int
    level: str          # "error" or "warning"
    code: str
    message: str


def parse_block(body: str):
    """The fields of a status block, or None if the body is not one."""
    body = body.lstrip()
    if not body.startswith(MARKER):
        return None
    out = {}
    for line in body[len(MARKER):].splitlines():
        m = re.match(r"\s*([A-Za-z]+)\s*:\s*(.*)$", line)
        if m and m.group(1).lower() in FIELDS:
            out[m.group(1).lower()] = m.group(2).strip()
    return out


def latest_block(issue: dict, trusted: str):
    for c in reversed(issue.get("comments") or []):
        if (c.get("author") or "") == trusted:
            block = parse_block(c.get("body") or "")
            if block is not None:
                return block
    return None


def _norm(text) -> str:
    return (text or "").strip().lower().rstrip(".")


def _vague(text) -> bool:
    return _norm(text) in VAGUE


def check_issue(issue: dict, trusted: str, open_pr_refs=frozenset()):
    n, labels, state = issue["number"], set(issue.get("labels") or ()), issue.get("state", "OPEN").upper()
    status = sorted(labels & set(STATUSES))
    f = []

    def err(code, msg):
        f.append(Finding(n, "error", code, msg))

    if TRACKING in labels:
        if status:
            err("tracking-with-status", f"kind:tracking issue carries {', '.join(status)}")
        return f
    if state == "CLOSED" and not status:
        return f                                   # closed and never part of the model
    if not status:
        err("no-status", "work package without status label")
        return f
    if len(status) > 1:
        err("several-status", f"more than one status label: {', '.join(status)}")
        return f
    s = status[0]
    if state == "CLOSED" and s not in ("status:accepted", "status:merged-awaiting-evidence"):
        err("closed-not-done", f"closed issue still {s}")
    block = latest_block(issue, trusted)
    need = NEEDS.get(s, ())
    if DECISION in labels:
        need = need + ("question",)
    if need:
        if block is None:
            err("no-block", f"{s} needs a status block ({', '.join(need)})")
            return f
        if block.get("status") != s:
            err("block-mismatch", f"latest status block says {block.get('status') or 'nothing'}, label is {s}")
            return f
        for k in need:
            if _vague(block.get(k)):
                err(f"vague-{k}", f"{s}: field {k.capitalize()} missing or vague")
            elif k == "missing" and s != "status:accepted" and _norm(block[k]) in NOTHING:
                err("nothing-missing", f"{s} but Missing says nothing is missing")
        if "owner" in need and not _vague(block.get("owner")) and block["owner"].split()[0].lower().strip(",;") not in OWNERS:
            err("unknown-owner", f"Owner must start with one of {', '.join(OWNERS)}")
        if "evidence" in need and not _vague(block.get("evidence")) and not REF.search(block["evidence"]):
            err("evidence-without-link", "Evidence names no issue, PR, comment or link")
        if s == "status:accepted" and not _vague(block.get("missing")) and _norm(block["missing"]) not in NOTHING:
            err("accepted-with-gaps", "accepted, but Missing is not empty")
    if s == "status:in-review" and n not in open_pr_refs:
        err("review-without-pr", "status:in-review but no open PR names this issue")
    if s in ("status:ready", "status:in-progress") and n in open_pr_refs:
        f.append(Finding(n, "warning", "pr-open", f"an open PR names this issue, status is {s}"))
    return f


def pr_refs(prs) -> frozenset:
    """Issue numbers an open PR names: #N in its title, or a list "#N, #M" after
    closes/fixes/resolves/refs/part of/Teil von in its body."""
    refs = set()
    for p in prs:
        refs.update(int(x) for x in re.findall(r"#(\d+)", p.get("title") or ""))
        for m in re.finditer(r"(?i)\b(?:close[sd]?|fix(?:es|ed)?|resolve[sd]?|refs?|part of|teil von)\s+"
                             r"(#\d+(?:\s*(?:,|and|und)\s*#\d+)*)", p.get("body") or ""):
            refs.update(int(x) for x in re.findall(r"#(\d+)", m.group(1)))
    return frozenset(refs)


def check_all(issues, trusted: str, prs=()):
    refs = pr_refs(prs)
    out = []
    for i in sorted(issues, key=lambda x: x["number"]):
        out.extend(check_issue(i, trusted, refs))
    return out
