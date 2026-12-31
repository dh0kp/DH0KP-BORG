# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Command-envelope fronts for the rigctld and rotctld adapters (#46, #1, ADR-0008).

`RigCommandService.handle(env)` runs `borg.identity.envelope.check()` and only
then calls the read-only/tune-only `RigctldClient`. It never offers PTT: keying
stays with the local guard (#5) and its gate-checked path. `stop` is always
accepted and does nothing on the rig, because this adapter never keys.
"""
from __future__ import annotations

import time
from collections import deque

from ..identity import envelope as ev
from ..identity.lease import LeaseManager
from .hamlib import HamlibError, RigctldClient, RotctldClient

READ_OPS = frozenset({"get_freq", "get_mode", "get_ptt"})
TUNE_OPS = frozenset({"set_freq", "set_mode"})
ROT_READ_OPS = frozenset({"get_position"})


class _EnvelopeService:
    """Common envelope front: check() first, then dispatch to a read/tune-only client."""

    RESOURCE_PREFIX = ""
    SAFE_RESULT = ""

    def __init__(self, client, leases: LeaseManager, resource: str, allowed_ops: frozenset,
                 clock=time.time, journal_max: int = 1000):
        if not (isinstance(resource, str) and resource.startswith(self.RESOURCE_PREFIX)):
            raise ValueError(f"resource must be a {self.RESOURCE_PREFIX}… lease resource")
        self.client, self.leases, self.resource, self.clock = client, leases, resource, clock
        self.replay = ev.ReplayGuard()
        self.allowed_ops = allowed_ops
        # (now, principal, op, outcome); bounded so a long-running service cannot grow it.
        self.journal: deque[tuple[float, str, str, str]] = deque(maxlen=journal_max)

    def _log(self, now, env, outcome):
        d = env if isinstance(env, dict) else {}
        self.journal.append((now, str(d.get("principal_id", "?"))[:80],
                             str(d.get("op", "?"))[:80], outcome))

    def handle(self, env) -> dict:
        now = self.clock()
        # Resource check before check(), so a foreign-resource envelope does not use up its seq.
        if not ev.validate(env) and env["op"] not in ev.SAFE_OPS \
                and env["lease"]["resource"] != self.resource:
            self._log(now, env, "refused")
            return {"ok": False, "reason": "envelope is for another resource"}
        # The UTC date from the same clock; only callsign: envelopes use it, and this
        # service accepts its own radio:/rotor: resource only.
        v = ev.check(env, self.leases, now, allowed_ops=self.allowed_ops, replay=self.replay,
                     day=ev.utc_day(now))
        if not v:
            self._log(now, env, "refused")
            return {"ok": False, "reason": v.reason}
        op = env["op"]
        if op in ev.SAFE_OPS:
            self._log(now, env, "safe")
            return {"ok": True, "result": self.SAFE_RESULT}
        try:
            result = self._dispatch(op, env.get("args", {}))
        except (HamlibError, ValueError, TypeError) as e:
            self._log(now, env, "error")
            return {"ok": False, "reason": f"{type(e).__name__}: {e}"}
        self._log(now, env, "ok")
        return {"ok": True, "result": result}

    def _dispatch(self, op: str, args: dict):  # pragma: no cover - overridden
        raise NotImplementedError


class RigCommandService(_EnvelopeService):
    RESOURCE_PREFIX = "radio:"
    SAFE_RESULT = "safe: this adapter never keys"

    def __init__(self, client: RigctldClient, leases: LeaseManager, resource: str,
                 clock=time.time, journal_max: int = 1000):
        if not isinstance(client, RigctldClient):
            raise TypeError("client must be a RigctldClient")
        # Tune ops are offered only if the client itself was built with allow_tune=True.
        ops = READ_OPS | (TUNE_OPS if client.allow_tune else frozenset())
        super().__init__(client, leases, resource, ops, clock, journal_max)

    def _dispatch(self, op: str, args: dict):
        c = self.client
        if op == "get_freq":
            return c.get_frequency()
        if op == "get_mode":
            m = c.get_mode()
            return {"mode": m.mode, "passband_hz": m.passband_hz}
        if op == "get_ptt":
            p = c.get_ptt()
            return "unknown" if p is None else p
        if op == "set_freq":
            c.set_frequency(args.get("hz"))
            return None
        if op == "set_mode":
            c.set_mode(args.get("mode"), args.get("passband_hz", 0))
            return None
        raise ValueError(f"op {op!r} not implemented")  # unreachable: allowlist


class RotCommandService(_EnvelopeService):
    """rotctld behind the envelope: position read only. Motion is not released; `stop`
    is accepted and does nothing, because this adapter never moves the rotor."""

    RESOURCE_PREFIX = "rotor:"
    SAFE_RESULT = "safe: this adapter never moves the rotor"

    def __init__(self, client: RotctldClient, leases: LeaseManager, resource: str,
                 clock=time.time, journal_max: int = 1000):
        if not isinstance(client, RotctldClient):
            raise TypeError("client must be a RotctldClient")
        super().__init__(client, leases, resource, ROT_READ_OPS, clock, journal_max)

    def _dispatch(self, op: str, args: dict):
        if op == "get_position":
            p = self.client.get_position()
            return {"azimuth_deg": p.azimuth_deg, "elevation_deg": p.elevation_deg}
        raise ValueError(f"op {op!r} not implemented")  # unreachable: allowlist
