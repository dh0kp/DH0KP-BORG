# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""IDENTITY state for the core (#51, #49): GET /v0/identity.

Contract ``borg.core.identity-view`` 0.1. Stage A (ADR-0016): read-only,
simulation only.

The view shows what the in-memory identity layer (``borg.identity``) holds right
now:

* ``roles``: every role of ``borg.identity.Role`` with the number of users that
  have it (no user list, no licences, no credentials);
* ``leases``: the live leases of the ``LeaseManager`` (``LeaseManager.snapshot``):
  resource, resource kind, mode, pseudonymous holder id (``u-…``), seconds until
  expiry and, for ``callsign:`` leases, whether the token is void because the
  assignment check failed. Fencing tokens and sites are never shown;
* ``sessions``: the registered training sessions (optional), with their state as
  recorded, the instructor and trainee ids, callsign, display identifier, band
  and emission. ``supervised_now`` is False once the heartbeat or the maximum
  duration has run out, even before the session has recorded the lock. The view
  never calls ``precondition()`` or ``tick()``.

Nothing is changed: no lease is granted, renewed, released or taken over, no
assignment lookup is asked, no session is locked or resumed. The view has no
write path and grants nothing: a lease or a session shown here is no TX, PTT or
motion permission and opens no gate (ADR-0007).

Fail safe: no source, a clock behind the lease table, or any error gives
``available`` false, ``display_state`` ``UNAVAILABLE/RX``, ``source`` ``"none"``
and empty lists, never old or partial data. Every action is disabled.
"""
from __future__ import annotations

import time

from borg.identity import IdentityStore, LeaseManager, Role
from borg.identity.session import SessionState

CONTRACT = "borg.core.identity-view"
VERSION = "0.1"
UNAVAILABLE_RX = "UNAVAILABLE/RX"
SIMULATION = "SIMULATION"
MAX_ITEMS = 200
DECK_REASON = "the identity view is read-only (stage A, #51): no login, no write path"
ACTIONS = (
    ("acquire-lease", "Acquire a lease", "write"),
    ("release-lease", "Release a lease", "write"),
    ("start-session", "Start a training session", "write"),
)
_ACTION_REASON = {
    "acquire-lease": "leases are granted only in-process by the LeaseManager",
    "release-lease": "leases are released only by their holder in-process",
    "start-session": "a training session needs the instructor's explicit local start",
}


class IdentitySource:
    """What the core shows: an ``IdentityStore``, a ``LeaseManager`` and, optionally,
    a zero-argument lookup of registered sessions (e.g. ``AssignmentCheck.sessions``).

    ``clock`` must be the monotonic clock the lease manager and the sessions use."""

    def __init__(self, store: IdentityStore, leases: LeaseManager, sessions=None,
                 clock=time.monotonic):
        if not isinstance(store, IdentityStore) or not isinstance(leases, LeaseManager):
            raise TypeError("IdentitySource needs an IdentityStore and a LeaseManager")
        if sessions is not None and not callable(sessions):
            raise TypeError("sessions must be a zero-argument lookup or None")
        self.store = store
        self.leases = leases
        self.sessions = sessions
        self.clock = clock


class _Unknown(Exception):
    """Short fixed reason why the state cannot be shown."""


def _roles(store) -> list:
    users = store.users()
    return [{"role": r.value, "users": sum(1 for u in users if r in u.roles)} for r in Role]


def _leases(manager, now) -> list:
    snap = manager.snapshot(now)
    if snap is None:
        raise _Unknown("clock behind the lease table")
    out = []
    for lease, void in snap:
        out.append({"resource": lease.resource, "kind": lease.resource.split(":", 1)[0],
                    "mode": lease.mode, "holder_id": lease.holder_id,
                    "expires_in_s": round(lease.expires_at - now, 1),
                    "assignment_void": void if lease.resource.startswith("callsign:") else None})
    return out


def _supervised_now(s, now) -> bool:
    if s.state is not SessionState.ACTIVE:
        return False
    if now < s.started_at or now < s.last_heartbeat:
        return False
    return (now - s.last_heartbeat <= s.config.heartbeat_timeout_s
            and now - s.started_at < s.config.max_duration_s)


def _sessions(lookup, now) -> list:
    if lookup is None:
        return []
    out = []
    for s in list(lookup()):
        out.append({"session_id": s.session_id, "state": SessionState(s.state).value,
                    "lock_reason": s.lock_reason, "supervised_now": _supervised_now(s, now),
                    "instructor_id": s.instructor_id, "trainee_id": s.trainee_id,
                    "callsign": s.callsign, "identifier": s.identifier,
                    "band": s.scope.band, "emission": s.scope.emission})
    return sorted(out, key=lambda e: e["session_id"])


def _cap(items) -> tuple[list, bool]:
    return items[:MAX_ITEMS], len(items) > MAX_ITEMS


def view(source: IdentitySource | None) -> dict:
    """Build the identity view; ``source`` None gives the unavailable view."""
    roles, leases, sessions = [], [], []
    counts = {"users": 0, "leases": 0, "sessions": 0}
    truncated = False
    if source is None:
        backend = {"kind": "none", "status": "none", "error": "no identity source configured"}
    else:
        backend = {"kind": "identity-memory", "status": "ok", "error": None}
        try:
            now = source.clock()
            roles = _roles(source.store)
            leases = _leases(source.leases, now)
            sessions = _sessions(source.sessions, now)
            counts = {"users": len(source.store.users()), "leases": len(leases),
                      "sessions": len(sessions)}
            leases, t1 = _cap(leases)
            sessions, t2 = _cap(sessions)
            truncated = t1 or t2
        except _Unknown as e:
            backend.update(status="error", error=str(e))
        except Exception as e:  # any failure: unavailable, never old or partial data
            backend.update(status="error", error=type(e).__name__)
        if backend["status"] == "error":
            roles, leases, sessions = [], [], []
            counts = {"users": 0, "leases": 0, "sessions": 0}
            truncated = False
    ok = backend["status"] == "ok"
    actions = [{"id": aid, "label": label, "kind": kind, "enabled": False,
                "reason": f"{DECK_REASON}; {_ACTION_REASON[aid]}"} for aid, label, kind in ACTIONS]
    return {"contract": CONTRACT, "version": VERSION, "stage": "A", "read_only": True,
            "tx_authority": False, "available": ok,
            "display_state": SIMULATION if ok else UNAVAILABLE_RX,
            "source": "simulation" if ok else "none", "backend": backend,
            "counts": counts, "truncated": truncated,
            "roles": roles, "leases": leases, "sessions": sessions,
            "note": "in-memory identity state; a lease or a session is no TX, PTT or motion "
                    "permission and opens no gate; tokens and sites are not shown",
            "actions": actions}
