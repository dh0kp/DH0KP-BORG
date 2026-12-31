# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Resource leases with fencing tokens (#51). Simulation only.

One lease table per station core. Resources are named `radio:…`, `rfpath:…`,
`rotor:…` or `callsign:…` (rule I7):

* `control` leases are exclusive per resource.
* `rx` leases are shared and only allowed where the operator enabled shared RX
  for that resource (default: none).
* Every grant gets a fencing token from one monotonically increasing counter.
  A command is accepted only with the current control token of an unexpired
  lease; anything older is a stale command and is refused.
* A takeover is atomic and happens only after `stop_confirmed()` reports a
  safe STOP (e.g. from the local guard: PTT released, motor stopped).
* A callsign lease carries a site. A second live lease on the same callsign is
  refused, and from a different site with an explicit reason (AfuV §11(6) as a
  reference only, no interpretation). The callsign part is canonicalised to the
  upper-case base callsign, so `callsign:q0test` and `callsign:Q0TEST/T` name
  the same resource as `callsign:Q0TEST`; a suffix cannot open a second lease.
* A callsign lease needs an assignment (AfuV §19(3)/§11 references): the
  manager asks its `assignments` lookup (e.g. `assignment.AssignmentCheck`)
  with holder, base callsign, `now` and the UTC `day`. Without a lookup, without
  a date or on any refusal or error the lease is refused (deny by default).
  `validate()` and `renew()` ask again; once the lookup refuses for a lease
  (e.g. the assignment expired), that token stays invalid for good, even if a
  later call passes an earlier date. The lease is not removed: it keeps the
  callsign blocked until release or TTL, and no command with it is accepted.

A lease is no TX or motion permission: the local guard (#5) and the release
gates (#17) decide independently (ADR-0007). `now` is monotonic seconds.
"""
from __future__ import annotations

import datetime as _dt
import re
import threading
from dataclasses import dataclass
from typing import Callable

from .model import CALLSIGN

PREFIXES = ("radio:", "rfpath:", "rotor:", "callsign:")
MODES = ("control", "rx")


class LeaseError(Exception):
    pass


class LeaseConflict(LeaseError):
    pass


class LeaseDenied(LeaseError):
    """A callsign lease without a valid assignment for this holder."""


@dataclass(frozen=True)
class Lease:
    resource: str
    holder_id: str
    mode: str
    token: int
    expires_at: float
    site: str | None = None


def base_callsign(text: str) -> str:
    """Upper-case base callsign of `text`, e.g. 'q0test/T' -> 'Q0TEST'.

    Splits on '/' and needs exactly one part with a callsign shape; anything
    else (no part, or two parts that could each be a callsign) is refused.
    """
    text = str(text)
    if not re.fullmatch(r"[A-Za-z0-9/]+", text):         # no whitespace, newline or other bytes
        raise LeaseError(f"callsign {text!r} has characters other than letters, digits and '/'")
    parts = [p for p in text.upper().split("/") if CALLSIGN.fullmatch(p)]
    if len(parts) != 1:
        raise LeaseError(f"no unambiguous base callsign in {text!r}")
    return parts[0]


def _check_resource(resource: str) -> str:
    """Validate a resource name; callsign resources come back canonical."""
    if not isinstance(resource, str) or not resource.startswith(PREFIXES) \
            or resource.split(":", 1)[1] == "":
        raise LeaseError(f"unknown resource {resource!r}")
    if resource.startswith("callsign:"):
        return "callsign:" + base_callsign(resource.split(":", 1)[1])
    return resource


class LeaseManager:
    def __init__(self, shared_rx=(), max_ttl_s: float = 300.0,
                 assignments: Callable[..., tuple] | None = None):
        """`assignments(holder_id, callsign, now, day) -> (bool, reason)` decides
        `callsign:` leases; None refuses every callsign lease. Other resources
        never call it."""
        self._shared_rx = frozenset(_check_resource(r) for r in shared_rx)
        self.max_ttl_s = max_ttl_s
        self._assignments = assignments
        self._void: set[int] = set()        # callsign tokens whose assignment check failed
        self._lock = threading.Lock()
        self._token = 0
        self._leases: dict[str, list[Lease]] = {}
        self._last_now = float("-inf")
        self.events: list = []

    # -- internals (lock held) ---------------------------------------------
    def _clock(self, now: float) -> bool:
        """False if the clock ran backwards: then every lease is dropped (fail safe)."""
        if now < self._last_now:
            self._leases.clear()
            self.events.append((now, "clock-backwards:all-leases-dropped"))
            self._last_now = now
            return False
        self._last_now = now
        return True

    def _live(self, resource: str, now: float) -> list[Lease]:
        live = [l for l in self._leases.get(resource, []) if now < l.expires_at]
        self._leases[resource] = live
        return live

    def _assignment(self, holder_id, resource, now, day) -> tuple[bool, str]:
        """Ask the lookup for a callsign resource. Fails closed."""
        if self._assignments is None:
            return False, "no assignment lookup configured"
        if not isinstance(day, _dt.date) or isinstance(day, _dt.datetime):
            return False, "callsign leases need the UTC date (day)"
        try:
            res = self._assignments(holder_id, resource.split(":", 1)[1], now, day)
            ok, why = res
        except Exception as e:  # noqa: BLE001 - any lookup error denies
            return False, f"assignment lookup failed: {type(e).__name__}"
        return (ok is True), str(why)

    def _deny_call(self, holder_id, resource, now, day) -> None:
        ok, why = self._assignment(holder_id, resource, now, day)
        if not ok:
            self.events.append((now, f"deny-callsign:{resource}:{holder_id}"))
            raise LeaseDenied(f"{resource} refused for {holder_id}: {why}")

    def _grant(self, resource, holder_id, mode, now, ttl, site) -> Lease:
        if not 0 < ttl <= self.max_ttl_s:
            raise LeaseError(f"ttl must be in (0, {self.max_ttl_s}]")
        self._token += 1
        lease = Lease(resource, holder_id, mode, self._token, now + ttl, site)
        self._leases.setdefault(resource, []).append(lease)
        self.events.append((now, f"grant:{resource}:{mode}:{holder_id}:{lease.token}"))
        return lease

    # -- API -----------------------------------------------------------------
    def acquire(self, holder_id: str, resource: str, mode: str, now: float, ttl: float,
                site: str | None = None, day: _dt.date | None = None) -> Lease:
        resource = _check_resource(resource)
        if mode not in MODES:
            raise LeaseError(f"mode must be one of {MODES}")
        is_call = resource.startswith("callsign:")
        if is_call and (mode != "control" or not site):
            raise LeaseError("callsign leases are exclusive and need a site")
        with self._lock:
            self._clock(now)
            if is_call:
                self._deny_call(holder_id, resource, now, day)
            live = self._live(resource, now)
            if mode == "rx":
                if resource not in self._shared_rx:
                    raise LeaseConflict(f"shared RX not enabled for {resource}")
                return self._grant(resource, holder_id, mode, now, ttl, site)
            for l in live:
                if l.mode != "control":
                    continue
                if is_call and l.site != site:
                    raise LeaseConflict(f"{resource} already in use at another site "
                                        "(simultaneous use refused, AfuV §11(6) reference)")
                raise LeaseConflict(f"{resource} controlled by {l.holder_id}")
            return self._grant(resource, holder_id, mode, now, ttl, site)

    def acquire_as(self, user, resource: str, mode: str, now: float, ttl: float,
                   site: str | None = None, day: _dt.date | None = None) -> Lease:
        """`acquire` after the object-level check `lease.acquire` (deny by default)."""
        from .authz import Resource, authorize
        d = authorize(user, "lease.acquire", Resource("lease", None, resource, mode))
        if not d:
            raise PermissionError(f"lease.acquire denied: {d.reason}")
        return self.acquire(user.user_id, resource, mode, now, ttl, site, day)

    def current(self, resource: str, now: float) -> Lease | None:
        try:
            resource = _check_resource(resource)
        except LeaseError:
            return None
        with self._lock:
            if not self._clock(now):
                return None
            return next((l for l in self._live(resource, now) if l.mode == "control"), None)

    def snapshot(self, now: float) -> list[tuple[Lease, bool]] | None:
        """Read-only list of the live leases as (lease, void), sorted by resource.

        `void` is True for a callsign token whose assignment check failed. The
        table is not changed: expired leases are skipped, not removed, the
        lookup is not asked and the clock is not advanced. A clock behind the
        last seen time gives None (state unknown); the next changing call
        drops every lease as usual.
        """
        with self._lock:
            if now < self._last_now:
                return None
            out = [(l, l.token in self._void)
                   for res in sorted(self._leases) for l in self._leases[res]
                   if now < l.expires_at]
        return out

    def validate(self, resource: str, token: int, now: float,
                 day: _dt.date | None = None) -> bool:
        """True only for the current control token of a live lease.

        For `callsign:` resources the assignment is checked again with `day`;
        a refusal voids the token for good (no stale use after expiry).
        """
        try:
            resource = _check_resource(resource)
        except LeaseError:
            return False
        with self._lock:
            if not self._clock(now):
                return False
            lease = next((l for l in self._live(resource, now)
                          if l.mode == "control" and l.token == token), None)
            if lease is None:
                self.events.append((now, f"stale-command:{resource}:{token}"))
                return False
            if resource.startswith("callsign:"):
                return self._call_still_valid(lease, now, day)
            return True

    def _call_still_valid(self, lease: Lease, now: float, day) -> bool:
        """Lock held. Re-check a callsign lease; void its token on refusal."""
        if lease.token in self._void:
            self.events.append((now, f"void-token:{lease.resource}:{lease.token}"))
            return False
        if not isinstance(day, _dt.date) or isinstance(day, _dt.datetime):
            self.events.append((now, f"no-day:{lease.resource}:{lease.token}"))
            return False
        ok, _why = self._assignment(lease.holder_id, lease.resource, now, day)
        if not ok:
            self._void.add(lease.token)
            self.events.append((now, f"assignment-lost:{lease.resource}:{lease.token}"))
        return ok

    def renew(self, lease: Lease, now: float, ttl: float,
              day: _dt.date | None = None) -> Lease:
        with self._lock:
            if not self._clock(now):
                raise LeaseError("clock ran backwards")
            live = self._live(lease.resource, now)
            if lease not in live:
                raise LeaseError("lease expired, released or taken over")
            if lease.resource.startswith("callsign:") and \
                    not self._call_still_valid(lease, now, day):
                raise LeaseDenied(f"{lease.resource}: assignment no longer valid "
                                  "for this lease")
            if not 0 < ttl <= self.max_ttl_s:
                raise LeaseError(f"ttl must be in (0, {self.max_ttl_s}]")
            new = Lease(lease.resource, lease.holder_id, lease.mode, lease.token, now + ttl, lease.site)
            live[live.index(lease)] = new
            return new

    def release(self, lease: Lease, now: float) -> None:
        with self._lock:
            self._clock(now)
            live = self._leases.get(lease.resource, [])
            if lease in live:
                live.remove(lease)
                self.events.append((now, f"release:{lease.resource}:{lease.token}"))

    def takeover(self, holder_id: str, resource: str, now: float, ttl: float,
                 stop_confirmed: Callable[[], bool], site: str | None = None,
                 day: _dt.date | None = None) -> Lease:
        """Atomically replace the control lease, only after a confirmed safe STOP."""
        resource = _check_resource(resource)
        if resource.startswith("callsign:") and not site:
            raise LeaseError("callsign leases need a site")
        with self._lock:
            self._clock(now)
            live = self._live(resource, now)
            if not stop_confirmed():
                self.events.append((now, f"deny-takeover:{resource}:no-safe-stop"))
                raise LeaseConflict("takeover refused: safe STOP not confirmed")
            if resource.startswith("callsign:"):
                for l in live:
                    if l.site != site:
                        raise LeaseConflict(f"{resource} in use at another site")
                self._deny_call(holder_id, resource, now, day)
            self._leases[resource] = [l for l in live if l.mode != "control"]
            return self._grant(resource, holder_id, "control", now, ttl, site)
