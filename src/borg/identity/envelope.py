# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""borg.command-envelope v1 (#1, #51): principal, session, lease and fencing
token on every control command.

`check()` is what a receiving node or adapter runs before acting. It fails
closed and never grants TX or motion: ops that only a local operator may
perform (borg.node.agent.LOCAL_ONLY_OPS) and keying ops are refused outright,
whatever the lease says.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from ..node.agent import LOCAL_ONLY_OPS
from .lease import LeaseManager

CONTRACT, VERSION = "borg.command-envelope", 1
# Never accepted in an envelope, in addition to LOCAL_ONLY_OPS.
KEYING_OPS = frozenset({"ptt", "set_ptt", "request_ptt", "key", "transmit", "move", "set_position",
                        "park"})
FORBIDDEN_OPS = LOCAL_ONLY_OPS | KEYING_OPS
_FIELDS = {"contract", "version", "principal_id", "session_id", "lease", "issued_at", "op", "args"}
_PRINCIPAL = re.compile(r"^u-[a-z0-9-]{1,64}$")
_OP = re.compile(r"^[a-z][a-z0-9_.-]{0,63}$")
_RESOURCE = re.compile(r"^(radio|rfpath|rotor|callsign):.+$")


@dataclass(frozen=True)
class Verdict:
    ok: bool
    reason: str

    def __bool__(self) -> bool:
        return self.ok


def make(principal_id: str, resource: str, token: int, op: str, issued_at: float,
         session_id: str | None = None, args: dict | None = None) -> dict:
    env = {"contract": CONTRACT, "version": VERSION, "principal_id": principal_id,
           "session_id": session_id, "lease": {"resource": resource, "token": token},
           "issued_at": issued_at, "op": op, "args": dict(args or {})}
    problems = validate(env)
    if problems:
        raise ValueError("; ".join(problems))
    return env


def validate(env) -> list[str]:
    """Structural check against contracts/command-envelope.v1.schema.json."""
    if not isinstance(env, dict):
        return ["envelope must be an object"]
    p = []
    if set(env) - _FIELDS:
        p.append(f"unknown fields {sorted(set(env) - _FIELDS)}")
    if env.get("contract") != CONTRACT or env.get("version") != VERSION:
        p.append("not a borg.command-envelope v1")
    if not isinstance(env.get("principal_id"), str) or not _PRINCIPAL.match(env["principal_id"]):
        p.append("principal_id missing or malformed")
    sid = env.get("session_id")
    if sid is not None and not (isinstance(sid, str) and 0 < len(sid) <= 128):
        p.append("session_id malformed")
    lease = env.get("lease")
    if not isinstance(lease, dict) or set(lease) != {"resource", "token"} \
            or not isinstance(lease.get("resource"), str) or not _RESOURCE.match(lease["resource"]) \
            or not isinstance(lease.get("token"), int) or isinstance(lease.get("token"), bool) \
            or lease["token"] < 1:
        p.append("lease must be {resource, token>=1}")
    t = env.get("issued_at")
    if not isinstance(t, (int, float)) or isinstance(t, bool) or t != t:
        p.append("issued_at must be a number")
    if not isinstance(env.get("op"), str) or not _OP.match(env["op"]):
        p.append("op missing or malformed")
    if "args" in env and not isinstance(env["args"], dict):
        p.append("args must be an object")
    return p


def check(env, leases: LeaseManager, now: float, max_age_s: float = 5.0,
          allowed_ops: frozenset | None = None) -> Verdict:
    """Receiver-side gate. Fails closed; never a TX or motion permission."""
    problems = validate(env)
    if problems:
        return Verdict(False, problems[0])
    op = env["op"]
    if op in FORBIDDEN_OPS:
        return Verdict(False, f"op {op!r} is local-only or keying; never via envelope")
    if allowed_ops is not None and op not in allowed_ops:
        return Verdict(False, f"op {op!r} not offered by this receiver")
    age = now - env["issued_at"]
    if age < 0 or age > max_age_s:
        return Verdict(False, "envelope too old or from the future")
    res, token = env["lease"]["resource"], env["lease"]["token"]
    current = leases.current(res, now)
    if current is None or current.holder_id != env["principal_id"]:
        return Verdict(False, "principal holds no live control lease on this resource")
    if not leases.validate(res, token, now):
        return Verdict(False, "stale fencing token")
    return Verdict(True, "ok")
