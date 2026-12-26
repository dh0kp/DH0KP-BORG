# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Capability registry for the BORG core (#2).

Pure logic with injected time, like the guard. The registry is an inventory:
it records what modules declare, whether they are alive, and whether their
TX/actuator capabilities are covered by a live guard. It never sends a command
and nothing it reports enables an output. A stale module or a missing guard
only changes what discovery reports; safety is enforced locally by the guard
(#5) and hardware interlocks, not here.

Not authenticated: any caller can (re-)register or heartbeat any module id.
Acceptable for an in-process library; the network API must add authenticated
registration before it is exposed beyond loopback (see docs/CORE.md).
"""
from __future__ import annotations

import copy
from dataclasses import dataclass
from enum import Enum

from borg.manifest import validate


class RegistryError(Exception):
    def __init__(self, message: str, errors: list[str] | None = None):
        super().__init__(message)
        self.errors = errors or []


class Health(str, Enum):
    OK = "ok"            # heartbeat within TTL
    STALE = "stale"      # registered, heartbeat overdue
    UNKNOWN = "unknown"  # not registered


@dataclass
class _Module:
    manifest: dict
    last_seen: float


class Registry:
    def __init__(self, heartbeat_ttl_s: float = 10.0):
        if not heartbeat_ttl_s > 0:
            raise ValueError("heartbeat_ttl_s must be > 0")
        self.ttl = heartbeat_ttl_s
        self._modules: dict[str, _Module] = {}

    # -- membership --------------------------------------------------------
    def register(self, manifest: dict, now: float) -> str:
        """Accept a valid manifest (re-registration replaces and counts as heartbeat)."""
        errors = validate(manifest)
        if errors:
            raise RegistryError("invalid manifest", errors)
        mid = manifest["module"]["id"]
        old = self._modules.get(mid)
        if old is not None and old.manifest["module"]["role"] != manifest["module"]["role"]:
            raise RegistryError(f"module {mid} cannot change role "
                                f"{old.manifest['module']['role']} -> {manifest['module']['role']}")
        # A backwards clock must not make a module look fresh again (as in heartbeat()).
        last_seen = now if old is None else max(old.last_seen, now)
        self._modules[mid] = _Module(copy.deepcopy(manifest), last_seen)
        return mid

    def unregister(self, module_id: str) -> None:
        self._modules.pop(module_id, None)

    def heartbeat(self, module_id: str, now: float) -> None:
        m = self._modules.get(module_id)
        if m is None:
            raise RegistryError(f"unknown module {module_id}")
        if now < m.last_seen:
            return  # clock went backwards: keep the older timestamp (fails towards stale)
        m.last_seen = now

    # -- queries -----------------------------------------------------------
    def health(self, module_id: str, now: float) -> Health:
        m = self._modules.get(module_id)
        if m is None:
            return Health.UNKNOWN
        age = now - m.last_seen
        return Health.OK if 0 <= age <= self.ttl else Health.STALE

    def guard_status(self, cap: dict, now: float) -> str:
        """For tx/actuator capabilities: 'ok', 'missing', 'not-a-guard' or 'stale'."""
        if cap["safety_class"] == "none":
            return "n/a"
        g = self._modules.get(cap.get("guard_ref", ""))
        if g is None:
            return "missing"
        if g.manifest["module"]["role"] != "guard":
            return "not-a-guard"
        return "ok" if self.health(cap["guard_ref"], now) is Health.OK else "stale"

    def capabilities(self, now: float, interface: str | None = None,
                     status: str | None = None, available_only: bool = False) -> list[dict]:
        """Discovery. `available` means: module alive and, for tx/actuator, its guard
        registered with role 'guard' and alive. It is information for planning and
        UIs, never an authorization to key or move."""
        out = []
        for mid in sorted(self._modules):
            m = self._modules[mid]
            h = self.health(mid, now)
            for cap in m.manifest["capabilities"]:
                if interface is not None and cap["interface"] != interface:
                    continue
                if status is not None and cap["status"] != status:
                    continue
                gs = self.guard_status(cap, now)
                available = h is Health.OK and gs in ("n/a", "ok")
                if available_only and not available:
                    continue
                out.append({"module": mid, "role": m.manifest["module"]["role"], "health": h.value,
                            "capability": cap["id"], "interface": cap["interface"],
                            "interface_version": cap["interface_version"],
                            "safety_class": cap["safety_class"], "status": cap["status"],
                            "guard": gs, "available": available})
        return out

    def problems(self, now: float) -> list[str]:
        """Human-readable list of inconsistencies (for health endpoints / UIs)."""
        out = []
        for mid in sorted(self._modules):
            if self.health(mid, now) is Health.STALE:
                out.append(f"{mid}: heartbeat overdue")
        for c in self.capabilities(now):
            if c["guard"] not in ("n/a", "ok"):
                out.append(f"{c['module']}/{c['capability']}: guard {c['guard']}")
        return out

    def snapshot(self, now: float) -> dict:
        return {
            "contract": "borg.core.registry-snapshot", "version": "0.1",
            "modules": [{"id": mid, "role": m.manifest["module"]["role"],
                         "health": self.health(mid, now).value}
                        for mid, m in sorted(self._modules.items())],
            "capabilities": self.capabilities(now),
            "problems": self.problems(now),
        }

    def manifest(self, module_id: str) -> dict:
        m = self._modules.get(module_id)
        if m is None:
            raise RegistryError(f"unknown module {module_id}")
        return copy.deepcopy(m.manifest)
