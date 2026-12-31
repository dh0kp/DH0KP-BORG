# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Command-envelope fronts for the rigctld and rotctld adapters (#46, #1, ADR-0008).

`RigCommandService.handle(env)` runs `borg.identity.envelope.check()` and only
then calls the read-only/tune-only `RigctldClient`. It never offers PTT: keying
stays with the local guard (#5) and its gate-checked path. `stop` is always
accepted and does nothing on the rig, because this adapter never keys.

Training identity (#51, docs/IDENTITY.md I9): `RigCommandService(…, sessions=…)`
takes a lookup of registered training sessions. An envelope that names a
`session_id`, that carries `args["identity"]`, or whose principal is the
trainee of a registered session must name a registered session of that
trainee and an identity that passes `TrainingSession.check_identity()`.
Otherwise it is refused before the rig is contacted (deny by default). Other
envelopes are handled as before. A passed check is no TX permission.
"""
from __future__ import annotations

import time
from collections import deque
from typing import Callable, Iterable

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
        refusal = self._gate(env, now)
        if refusal is not None:
            self._log(now, env, "refused")
            return {"ok": False, "reason": refusal}
        try:
            result = self._dispatch(op, env.get("args", {}))
        except (HamlibError, ValueError, TypeError) as e:
            self._log(now, env, "error")
            return {"ok": False, "reason": f"{type(e).__name__}: {e}"}
        self._log(now, env, "ok")
        return {"ok": True, "result": result}

    def _gate(self, env: dict, now: float) -> str | None:
        """Extra receiver check after `check()`, before dispatch. None = pass."""
        return None

    def _dispatch(self, op: str, args: dict):  # pragma: no cover - overridden
        raise NotImplementedError


class RigCommandService(_EnvelopeService):
    RESOURCE_PREFIX = "radio:"
    SAFE_RESULT = "safe: this adapter never keys"

    def __init__(self, client: RigctldClient, leases: LeaseManager, resource: str,
                 clock=time.time, journal_max: int = 1000,
                 sessions: Callable[[], Iterable] | None = None):
        """`sessions()` returns the registered training sessions (e.g.
        `AssignmentCheck.sessions`). They must run on this service's `clock`,
        like the lease manager. None: no session is known, so every envelope
        that needs an identity check is refused."""
        if not isinstance(client, RigctldClient):
            raise TypeError("client must be a RigctldClient")
        if sessions is not None and not callable(sessions):
            raise TypeError("sessions must be a callable that returns the registered sessions")
        # Tune ops are offered only if the client itself was built with allow_tune=True.
        ops = READ_OPS | (TUNE_OPS if client.allow_tune else frozenset())
        super().__init__(client, leases, resource, ops, clock, journal_max)
        self.sessions = sessions

    def _registered(self) -> list | None:
        if self.sessions is None:
            return []
        try:
            return list(self.sessions())
        except Exception:  # noqa: BLE001 - a failing lookup denies
            return None

    def _gate(self, env: dict, now: float) -> str | None:
        """Training identity (#51): deny unless `check_identity()` passes where it applies."""
        principal, sid = env["principal_id"], env.get("session_id")
        args = env.get("args") or {}
        sessions = self._registered()
        if sessions is None:
            return "identity refused: session lookup failed"
        own = [s for s in sessions if getattr(s, "trainee_id", None) == principal]
        if sid is None and "identity" not in args and not own:
            return None                     # no session, no identity: as before
        if sid is None:
            return ("identity refused: principal is a trainee of a registered session or "
                    "names an identity; the envelope must name its session_id")
        match = [s for s in sessions if getattr(s, "session_id", None) == sid]
        if len(match) != 1:
            return f"identity refused: session {sid[:80]!r} is not registered"
        session = match[0]
        if session.trainee_id != principal:
            return "identity refused: principal is not the trainee of this session"
        identity = args.get("identity")
        if not isinstance(identity, str):
            return "identity refused: args.identity (the on-air identifier) is missing"
        emission = args.get("emission", session.scope.emission)
        if not isinstance(emission, str):
            return "identity refused: args.emission must be text"
        day = ev.utc_day(now)
        if day is None:
            return "identity refused: no UTC date from the service clock"
        try:
            ok, why = session.check_identity(identity, emission, now, day)
        except Exception as e:  # noqa: BLE001 - any error in the check denies
            return f"identity refused: check failed ({type(e).__name__})"
        return None if ok is True else f"identity {why}"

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
