# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Object-level authorization (#51): deny by default.

`authorize(user, action, resource)` answers one question: may this user do
this action on this object? Unknown actions, unknown resource kinds, users
without roles and anything not listed below are denied (rule I3).

This module decides access to data and to the start of sessions/leases. It is
never a TX permission: keying stays with the local guard (#5) and the release
gates (#17), see ADR-0007.
"""
from __future__ import annotations

from dataclasses import dataclass

from .model import Role, User

STATION = "station"  # owner id of shared station events

ACTIONS = ("log.read", "log.export", "workspace.read", "workspace.write",
           "session.start", "session.join", "lease.acquire", "user.manage")
KINDS = ("log", "workspace", "session", "lease", "user")

_ANY = frozenset(Role)
_CONTROL = frozenset({Role.LICENSED_OPERATOR, Role.INSTRUCTOR})


@dataclass(frozen=True)
class Resource:
    kind: str
    owner_id: str | None = None   # None: no owner (system object)
    resource_id: str | None = None
    mode: str | None = None       # lease.acquire: "control" or "rx"


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: str

    def __bool__(self) -> bool:
        return self.allowed


def _deny(reason: str) -> Decision:
    return Decision(False, reason)


def authorize(user: User | None, action: str, resource: Resource) -> Decision:
    if not isinstance(user, User) or not user.roles:
        return _deny("no authenticated user with roles")
    if action not in ACTIONS or not isinstance(resource, Resource) or resource.kind not in KINDS:
        return _deny(f"unknown action or resource: {action!r}")
    roles = user.roles
    own = resource.owner_id is not None and resource.owner_id == user.user_id
    kind = resource.kind

    if action in ("log.read", "log.export") and kind == "log":
        if own:
            return Decision(True, "owner")
        if resource.owner_id == STATION:
            if action == "log.read" and roles & _ANY:
                return Decision(True, "shared station event")
            if action == "log.export" and roles & {Role.ADMIN, Role.LICENSED_OPERATOR}:
                return Decision(True, "station log export by operator")
        # Admin gets no access to private logs (data minimisation, rule I4).
        return _deny("not the owner")
    if action in ("workspace.read", "workspace.write") and kind == "workspace":
        return Decision(True, "owner") if own else _deny("not the owner")
    if action == "session.start" and kind == "session":
        return Decision(True, "instructor role") if Role.INSTRUCTOR in roles \
            else _deny("needs instructor role")
    if action == "session.join" and kind == "session":
        return Decision(True, "trainee role") if Role.TRAINEE in roles \
            else _deny("needs trainee role")
    if action == "lease.acquire" and kind == "lease":
        if resource.mode == "rx":
            return Decision(True, "rx lease")
        if resource.mode == "control":
            return Decision(True, "control role") if roles & _CONTROL \
                else _deny("control lease needs licensed-operator or instructor role")
        return _deny("unknown lease mode")
    if action == "user.manage" and kind == "user":
        return Decision(True, "admin") if Role.ADMIN in roles else _deny("needs admin role")
    return _deny(f"{action} not defined for {kind}")


def entry_owner(entry) -> str:
    """Owner of a borg.logbook Entry: its owner_id, or STATION for shared/older entries."""
    return entry.owner_id if getattr(entry, "owner_id", None) else STATION


def readable_entries(user: User, logbook, kind=None) -> list:
    """The entries `user` may read (log.read), filtered per entry (IDOR, rule I4)."""
    return [e for e in logbook.entries(kind)
            if authorize(user, "log.read", Resource("log", entry_owner(e), e.id))]


def export_log(user: User, logbook, entry_ids, owner_of=None) -> str:
    """ADIF export of `entry_ids` from a borg.logbook.Logbook (#31, the only log SoR).

    The owner comes from each entry's stored `owner_id` (#31). `owner_of(entry_id)`
    is accepted only for compatibility and must agree with the stored owner; a
    disagreement denies. Every entry is checked before anything is exported; one
    denial aborts the whole export, so a forged id list cannot leak a single
    foreign entry (IDOR, rule I4). The owner id itself is never exported.
    """
    from borg.logbook import adif
    from borg.logbook.store import LogbookError

    ids = list(entry_ids)
    entries = []
    for eid in ids:
        try:
            e = logbook.get(eid)
        except (LogbookError, KeyError) as exc:
            raise PermissionError(f"log.export denied for entry {eid}: unknown entry") from exc
        owner = entry_owner(e)
        if owner_of is not None and owner_of(eid) != owner:
            raise PermissionError(f"log.export denied for entry {eid}: owner mismatch")
        d = authorize(user, "log.export", Resource("log", owner, eid))
        if not d:
            raise PermissionError(f"log.export denied for entry {eid}: {d.reason}")
        entries.append(e)
    return adif.export(entries)
