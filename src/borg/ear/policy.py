# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""RX policy gates (#20), local and deny by default.

Each use of received audio has its own gate. A gate is open only if the operator's
policy file opens it explicitly, with a decision date and an end date that has not
passed. Everything else is denied: no file, a malformed file, an unknown gate, a
wrong type, a missing or passed end date. Software and AI never write or widen the
policy; it is read only. The operator's file lives outside the repository
(contracts/rx-policy.v1.example.json shows the format, with every gate closed).

The end time is compared with the system clock. A host without a battery clock can
start with a clock that runs behind (before time sync), and then an ended gate looks
open until the clock is set: keep end dates short and the clock synchronised.

Stage A. Which gate a use needs is an operator contract (#17/#30), not a legal rule.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone

FORMAT = "borg.rx-policy"
VERSION = "1"
GATES = ("live_processing", "ram_buffer", "metadata", "persistent_audio",
         "transcripts", "export", "training", "publication")
_UTC = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
_DATE = re.compile(r"^\d{4}-\d\d-\d\d$")
_TOP = {"format", "version", "decided_by", "decided_on", "note", "gates"}
_GATE = {"allow", "until", "note"}


def _utc(s: str) -> float:
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()


def _valid(s, pattern, fmt) -> bool:
    """The whole string fits the pattern (fullmatch: no trailing newline) and is a real date."""
    if not isinstance(s, str) or not pattern.fullmatch(s):
        return False
    try:
        datetime.strptime(s, fmt)
    except ValueError:
        return False
    return True


def check(doc) -> list[str]:
    """Problems of a policy document; empty when it is well formed."""
    if not isinstance(doc, dict):
        return ["not an object"]
    p = [f"unknown field {k!r}" for k in sorted(set(doc) - _TOP)]
    if doc.get("format") != FORMAT or doc.get("version") != VERSION:
        p.append("needs format borg.rx-policy, version '1'")
    if not isinstance(doc.get("decided_by"), str) or not doc.get("decided_by"):
        p.append("decided_by is required")
    if not _valid(doc.get("decided_on"), _DATE, "%Y-%m-%d"):
        p.append("decided_on must be YYYY-MM-DD")
    gates = doc.get("gates")
    if not isinstance(gates, dict):
        return p + ["gates must be an object"]
    for name, g in gates.items():
        if name not in GATES:
            p.append(f"unknown gate {name!r}")
            continue
        if not isinstance(g, dict):
            p.append(f"{name}: not an object")
            continue
        p += [f"{name}: unknown field {k!r}" for k in sorted(set(g) - _GATE)]
        if not isinstance(g.get("allow"), bool):
            p.append(f"{name}: allow must be true or false")
        if g.get("allow") is True:
            if not _valid(g.get("until"), _UTC, "%Y-%m-%dT%H:%M:%SZ"):
                p.append(f"{name}: an open gate needs until as YYYY-MM-DDTHH:MM:SSZ")
    return p


class Policy:
    """Read only. allows(gate, now) is False unless the file opens the gate until a later time."""

    def __init__(self, doc=None, source=None, problems=None):
        self.source = source
        self.problems = list(problems or [])
        if doc is not None and not self.problems:
            self.problems = check(doc)
        self._open = {}
        if doc is not None and not self.problems:
            for name, g in doc["gates"].items():
                if g["allow"] is True:
                    self._open[name] = _utc(g["until"])

    @classmethod
    def deny_all(cls, reason="no policy"):
        return cls(problems=[reason])

    def allows(self, gate: str, now: float) -> bool:
        if gate not in GATES:
            raise ValueError(f"unknown gate {gate!r}")
        until = self._open.get(gate)
        return until is not None and now < until

    def why_not(self, gate: str, now: float) -> str | None:
        if self.allows(gate, now):
            return None
        if self.problems:
            return "policy denied: " + "; ".join(self.problems)
        if gate in self._open:
            return f"policy denied: {gate} ended"
        return f"policy denied: {gate} not opened"


def load(path) -> Policy:
    """The policy at path, or one that denies everything if it cannot be read cleanly."""
    if not path:
        return Policy.deny_all("no policy file")
    try:
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
    except (OSError, ValueError) as e:
        return Policy.deny_all(f"cannot read policy: {type(e).__name__}")
    return Policy(doc, source=str(path))
