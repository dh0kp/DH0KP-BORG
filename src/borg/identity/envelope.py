# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""borg.command-envelope v1 (#1, #51, ADR-0008): principal, session, lease,
fencing token and sequence number on every control command.

`check()` is what a receiving node or adapter runs before acting. It fails
closed and never grants TX or motion:

- every receiver must name the ops it offers (`allowed_ops`); anything else
  is refused (deny by default);
- ops that only a local operator may perform (borg.node.agent.LOCAL_ONLY_OPS)
  and anything that looks like keying, tuning, motion or firmware writes are
  refused even if a receiver lists them;
- safe-direction ops (`SAFE_OPS`, e.g. STOP) are never blocked by a missing or
  stale lease: making things safer must always work.

Clock model: `issued_at` and `now` are wall-clock UNIX seconds (sender and
receiver respectively). A small forward skew is tolerated (`max_skew_s`).
Lease bookkeeping uses the receiver's `now` only. For `callsign:` resources the
caller also passes `day`, the receiver's current UTC date (a `datetime.date`, a
timezone-aware `datetime` or a UNIX timestamp, see `utc_day()`); `check()` never
reads a clock itself. Without a usable `day` a `callsign:` envelope is refused.
`radio:`, `rfpath:` and `rotor:` envelopes ignore `day`.
"""
from __future__ import annotations

import datetime as _dt
import re
import threading
from dataclasses import dataclass

from ..node.agent import LOCAL_ONLY_OPS
from .lease import LeaseManager

CONTRACT, VERSION = "borg.command-envelope", 1
# Safe direction: accepted with a well-formed envelope, without lease or replay checks.
SAFE_OPS = frozenset({"stop", "release_ptt", "disable", "safe_state"})
# Exact names never accepted, in addition to LOCAL_ONLY_OPS.
KEYING_OPS = frozenset({"ptt", "set_ptt", "request_ptt", "key", "transmit", "move", "set_position",
                        "park"})
# Any op with one of these name parts (split on _ . -) is refused as well.
FORBIDDEN_PARTS = frozenset({"ptt", "tx", "transmit", "key", "keying", "keyer", "morse", "cw",
                             "tone", "carrier", "tune", "tuner", "move", "rotate", "pos",
                             "position", "goto", "park", "azimuth", "elevation", "motor", "ota",
                             "flash", "firmware", "enable", "authorize", "provision", "relay",
                             "output", "actuate"})
# Unambiguous substrings, so that run-together names (setptt, sendmorse) are caught too.
FORBIDDEN_SUBSTRINGS = ("ptt", "transmit", "morse", "keyer", "keying", "carrier", "firmware",
                        "flash", "actuat", "azimuth", "elevation", "rotat", "provision",
                        "authoriz", "factory", "tune")
FORBIDDEN_OPS = LOCAL_ONLY_OPS | KEYING_OPS
_FIELDS = {"contract", "version", "principal_id", "session_id", "lease", "seq", "issued_at", "op",
           "args"}
_PRINCIPAL = re.compile(r"u-[a-z0-9-]{1,64}")
_OP = re.compile(r"[a-z][a-z0-9_.-]{0,63}")
_RESOURCE = re.compile(r"(radio|rfpath|rotor|callsign):[A-Za-z0-9_.-]{1,64}")
_PARTS = re.compile(r"[_.-]")


def _int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


# Read-only ops that name what they read (e.g. get_ptt) and would otherwise trip the
# heuristics. Exact list, not a prefix: get_set_ptt or read_then_transmit stay forbidden.
# A receiver must implement these without side effects.
READ_EXEMPT_OPS = frozenset({"get_ptt", "get_tx_power", "get_azimuth", "get_elevation",
                             "get_position", "read_position"})


def forbidden(op: str) -> bool:
    """True for local-only ops and anything that could key, tune, move or flash."""
    if op in SAFE_OPS or op in READ_EXEMPT_OPS:
        return False
    if op in FORBIDDEN_OPS:
        return True
    return bool(FORBIDDEN_PARTS & set(_PARTS.split(op))) \
        or any(sub in op for sub in FORBIDDEN_SUBSTRINGS)


def utc_day(day) -> _dt.date | None:
    """UTC date for `check(day=...)`: a `date` as is, an aware `datetime` converted
    to UTC, a finite UNIX timestamp (int/float seconds) converted to its UTC date.
    Anything else (None, a naive `datetime`, text, bool, NaN, out of range) -> None."""
    if isinstance(day, _dt.datetime):
        if day.tzinfo is None or day.utcoffset() is None:
            return None
        try:
            return day.astimezone(_dt.timezone.utc).date()
        except (OverflowError, ValueError):
            return None
    if isinstance(day, _dt.date):
        return day
    if isinstance(day, (int, float)) and not isinstance(day, bool):
        try:
            return _dt.datetime.fromtimestamp(day, _dt.timezone.utc).date()
        except (OverflowError, OSError, ValueError):
            return None
    return None


@dataclass(frozen=True)
class Verdict:
    ok: bool
    reason: str

    def __bool__(self) -> bool:
        return self.ok


class ReplayGuard:
    """Strictly increasing `seq` per (principal, resource, token)."""

    def __init__(self):
        self._lock = threading.Lock()
        self._last: dict[tuple, int] = {}

    def accept(self, principal: str, resource: str, token: int, seq: int) -> bool:
        key = (principal, resource, token)
        with self._lock:
            if seq <= self._last.get(key, 0):
                return False
            self._last[key] = seq
            return True


def make(principal_id: str, resource: str, token: int, op: str, issued_at: float, seq: int,
         session_id: str | None = None, args: dict | None = None) -> dict:
    env = {"contract": CONTRACT, "version": VERSION, "principal_id": principal_id,
           "session_id": session_id, "lease": {"resource": resource, "token": token},
           "seq": seq, "issued_at": issued_at, "op": op, "args": dict(args or {})}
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
    if env.get("contract") != CONTRACT or env.get("version") != VERSION \
            or isinstance(env.get("version"), bool):
        p.append("not a borg.command-envelope v1")
    if not isinstance(env.get("principal_id"), str) or not _PRINCIPAL.fullmatch(env["principal_id"]):
        p.append("principal_id missing or malformed")
    sid = env.get("session_id")
    if sid is not None and not (isinstance(sid, str) and 0 < len(sid) <= 128):
        p.append("session_id malformed")
    lease = env.get("lease")
    if not isinstance(lease, dict) or set(lease) != {"resource", "token"} \
            or not isinstance(lease.get("resource"), str) \
            or not _RESOURCE.fullmatch(lease["resource"]) \
            or not _int(lease.get("token")) or lease["token"] < 1:
        p.append("lease must be {resource, token>=1}")
    if not _int(env.get("seq")) or env["seq"] < 1:
        p.append("seq must be an integer >= 1")
    t = env.get("issued_at")
    if not isinstance(t, (int, float)) or isinstance(t, bool) or t != t or t in (float("inf"),
                                                                                 float("-inf")):
        p.append("issued_at must be a finite number")
    if not isinstance(env.get("op"), str) or not _OP.fullmatch(env["op"]):
        p.append("op missing or malformed")
    if "args" in env and not isinstance(env["args"], dict):
        p.append("args must be an object")
    return p


def check(env, leases: LeaseManager, now: float, *, allowed_ops: frozenset,
          replay: ReplayGuard, max_age_s: float = 5.0, max_skew_s: float = 1.0,
          day=None) -> Verdict:
    """Receiver-side gate. Fails closed; never a TX or motion permission.

    `day` (keyword) is the receiver's current UTC date for `callsign:` resources,
    as accepted by `utc_day()`; the lease manager checks the assignment on it.
    Other resources ignore it.
    """
    if not isinstance(allowed_ops, frozenset) or not allowed_ops:
        return Verdict(False, "receiver must declare a non-empty allowed_ops")
    if not isinstance(replay, ReplayGuard):
        return Verdict(False, "receiver must pass a ReplayGuard")
    problems = validate(env)
    if problems:
        return Verdict(False, problems[0])
    op = env["op"]
    if op in SAFE_OPS:
        return Verdict(True, "safe-direction op; never blocked by lease state")
    if forbidden(op):
        return Verdict(False, f"op {op!r} is local-only, keying, tuning, motion or firmware; "
                              "never via envelope")
    if any(forbidden(o) for o in allowed_ops):
        return Verdict(False, "receiver allowed_ops contains a forbidden op (configuration error)")
    if op not in allowed_ops:
        return Verdict(False, f"op {op!r} not offered by this receiver")
    age = now - env["issued_at"]
    if age < -max_skew_s or age > max_age_s:
        return Verdict(False, "envelope too old or from the future")
    res, token = env["lease"]["resource"], env["lease"]["token"]
    is_call = res.startswith("callsign:")
    d = utc_day(day) if is_call else None
    if is_call and d is None:
        return Verdict(False, "callsign envelope needs the receiver's UTC date (day: a date, "
                              "an aware datetime or a UNIX timestamp)")
    current = leases.current(res, now)
    if current is None or current.holder_id != env["principal_id"]:
        return Verdict(False, "principal holds no live control lease on this resource")
    if is_call:
        if not leases.validate(res, token, now, d):
            return Verdict(False, "stale fencing token or no valid callsign assignment on "
                                  f"{d.isoformat()}")
    elif not leases.validate(res, token, now):
        return Verdict(False, "stale fencing token")
    if not replay.accept(env["principal_id"], res, token, env["seq"]):
        return Verdict(False, "replayed or out-of-order seq")
    return Verdict(True, "ok")
