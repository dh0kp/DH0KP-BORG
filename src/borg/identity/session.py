# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Supervised training session (#51). Simulation only.

A session records that an instructor supervises a trainee within a limited
scope. It is at most a *precondition* for later TX checks, never a permission:
it holds no guard, opens no release gate and cannot key (rule I6, ADR-0007).
Software does not replace the instructor's direct supervision.

States: ACTIVE -> LOCKED (stop, revoke, takeover, disconnect, expiry, logout,
role/record change, loss of a precondition). LOCKED is final: there is no
resume. A new session needs a new explicit start (rule I5).

Time: `now` is the caller's monotonic time in seconds, `day` the UTC date.
"""
from __future__ import annotations

import datetime as _dt
import itertools
import threading
from dataclasses import dataclass, field
from enum import Enum

from .authz import Resource, authorize
from .model import IdentityStore, LicenceClass

INSTRUCTOR_CLASSES = (LicenceClass.A, LicenceClass.E)
EMISSIONS = ("voice", "cw", "digital")
_ids = itertools.count(1)


class SessionRefused(Exception):
    pass


class SessionState(str, Enum):
    ACTIVE = "active"
    LOCKED = "locked"


class Presence(str, Enum):
    LOCAL_CONFIRMED = "local-confirmed"   # instructor confirms being at the station
    REMOTE = "remote"                     # not accepted (AfuV §13a(6) to be checked separately)
    UNCONFIRMED = "unconfirmed"


@dataclass(frozen=True)
class Scope:
    band: str
    emission: str  # voice | cw | digital

    def __post_init__(self):
        if self.emission not in EMISSIONS:
            raise ValueError(f"emission must be one of {EMISSIONS}")


@dataclass(frozen=True)
class ClassPlan:
    """Operator-configured bands/emissions per licence class.

    This is station configuration, not a statement of law. The default plan is
    empty, so every scope is refused until the operator fills it in.
    """
    allowed: dict = field(default_factory=dict)  # LicenceClass -> {"bands": set, "emissions": set}

    def permits(self, cls: LicenceClass, scope: Scope) -> bool:
        p = self.allowed.get(cls)
        return bool(p) and scope.band in p.get("bands", ()) and scope.emission in p.get("emissions", ())


@dataclass(frozen=True)
class SessionConfig:
    heartbeat_timeout_s: float = 10.0
    max_duration_s: float = 3600.0

    def __post_init__(self):
        if not (self.heartbeat_timeout_s > 0 and self.max_duration_s > 0):
            raise ValueError("timeouts must be > 0")


def suffix_for(emission: str) -> str:
    """AfuV §11(5) as a reference: '/Trainee' for voice, '/T' for CW and digital."""
    if emission == "voice":
        return "/Trainee"
    if emission in ("cw", "digital"):
        return "/T"
    raise ValueError(f"unknown emission {emission!r}")


class TrainingSession:
    """Use `start()`; the constructor does not check anything."""

    def __init__(self, *, store, instructor_id, trainee_id, callsign, scope, config, now, day):
        self.session_id = f"s-{next(_ids)}"
        self.store = store
        self.instructor_id = instructor_id
        self.trainee_id = trainee_id
        self.callsign = callsign
        self.scope = scope
        self.config = config
        self.started_at = now
        self.started_on = day
        self.last_heartbeat = now
        self.state = SessionState.ACTIVE
        self.lock_reason = None
        self.events = [(now, "started")]
        self._epochs = (store.epoch(instructor_id), store.epoch(trainee_id))
        self._lock = threading.Lock()

    @property
    def identifier(self) -> str:
        """Computed on-air identifier, e.g. 'Q0TEST/Trainee'. Display only."""
        return self.callsign + suffix_for(self.scope.emission)

    # -- transitions to LOCKED (all final) -------------------------------
    def _lock_now(self, now: float, reason: str) -> None:
        with self._lock:
            if self.state is SessionState.ACTIVE:
                self.state = SessionState.LOCKED
                self.lock_reason = reason
                self.events.append((now, f"locked:{reason}"))

    def stop(self, user_id: str, now: float) -> bool:
        """STOP: instructor or trainee, at once."""
        if user_id not in (self.instructor_id, self.trainee_id):
            return False
        self._lock_now(now, f"stop:{user_id}")
        return True

    def revoke(self, user_id: str, now: float) -> bool:
        if user_id != self.instructor_id:
            return False
        self._lock_now(now, "revoked")
        return True

    def takeover(self, user_id: str, now: float) -> bool:
        """Instructor takes control back. The trainee's session ends."""
        if user_id != self.instructor_id:
            return False
        self._lock_now(now, "takeover")
        return True

    def logout(self, user_id: str, now: float) -> None:
        if user_id in (self.instructor_id, self.trainee_id):
            self._lock_now(now, f"logout:{user_id}")

    def heartbeat(self, user_id: str, now: float) -> bool:
        """Instructor presence heartbeat. A late heartbeat cannot hide a timeout."""
        self.tick(now)
        if user_id != self.instructor_id or self.state is not SessionState.ACTIVE:
            return False
        with self._lock:
            self.last_heartbeat = now
        return True

    def tick(self, now: float) -> None:
        if self.state is not SessionState.ACTIVE:
            return
        if now < self.last_heartbeat or now < self.started_at:
            self._lock_now(now, "clock-backwards")
        elif now - self.last_heartbeat > self.config.heartbeat_timeout_s:
            self._lock_now(now, "instructor-disconnect")
        elif now - self.started_at >= self.config.max_duration_s:
            self._lock_now(now, "expired")
        elif (self.store.epoch(self.instructor_id), self.store.epoch(self.trainee_id)) != self._epochs:
            self._lock_now(now, "role-or-record-change")

    # -- transmission identity (AfuV §11(5) reference) --------------------
    def transmission_identity(self, emission: str, now: float, day: _dt.date) -> str:
        """The exact identifier to use in this session for `emission`.

        Refuses (SessionRefused) unless the session precondition still holds and
        `emission` is the session's scope. Returns e.g. 'Q0TEST/Trainee' for
        voice, 'Q0TEST/T' for CW or digital. Never a TX permission.
        """
        ok, why = self.precondition(now, day)
        if not ok:
            raise SessionRefused(why)
        if emission != self.scope.emission:
            raise SessionRefused(f"emission {emission!r} outside the session scope "
                                 f"{self.scope.emission!r}")
        return self.callsign + suffix_for(emission)

    def check_identity(self, identifier: str, emission: str, now: float,
                       day: _dt.date) -> tuple[bool, str]:
        """Deny unless `identifier` is exactly `transmission_identity(emission)`.

        A bare callsign, the other suffix, another callsign, a different case or
        any extra part is refused. A refusal never locks the session; a lost
        precondition locks it as in `precondition()`.
        """
        try:
            expected = self.transmission_identity(emission, now, day)
        except (SessionRefused, ValueError) as e:
            return False, f"refused: {e}"
        if identifier != expected:
            return False, f"refused: identifier must be {expected!r}"
        return True, "identifier matches the session (not a TX permission)"

    # -- precondition ------------------------------------------------------
    def precondition(self, now: float, day: _dt.date) -> tuple[bool, str]:
        """True only while every start condition still holds. Never a TX permission."""
        self.tick(now)
        if self.state is not SessionState.ACTIVE:
            return False, f"session locked: {self.lock_reason}"
        try:
            _check(self.store, self.instructor_id, self.trainee_id, self.callsign, day)
        except SessionRefused as e:
            self._lock_now(now, f"precondition-lost:{e}")
            return False, f"session locked: {self.lock_reason}"
        return True, "supervision precondition met (not a TX permission)"

    def record(self) -> dict:
        """Kind and scope of the training, for disclosure on request (AfuV §12 reference)."""
        return {"contract": "borg.identity.training-session", "version": "0.1",
                "session_id": self.session_id, "instructor_id": self.instructor_id,
                "trainee_id": self.trainee_id, "callsign": self.callsign,
                "identifier": self.identifier, "band": self.scope.band,
                "emission": self.scope.emission, "started_on": self.started_on.isoformat(),
                "state": self.state.value, "lock_reason": self.lock_reason,
                "events": [list(e) for e in self.events]}


def _check(store: IdentityStore, instructor_id, trainee_id, callsign, day):
    try:
        inst, trainee = store.user(instructor_id), store.user(trainee_id)
    except ValueError as e:
        raise SessionRefused(str(e)) from None
    if instructor_id == trainee_id:
        raise SessionRefused("instructor and trainee must differ")
    if not authorize(inst, "session.start", Resource("session")):
        raise SessionRefused("instructor role missing")
    if not authorize(trainee, "session.join", Resource("session")):
        raise SessionRefused("trainee role missing")
    lic = store.licence(instructor_id, day)
    if lic is None or lic.licence_class not in INSTRUCTOR_CLASSES:
        raise SessionRefused("instructor has no verified, valid class A/E licence")
    if store.training(instructor_id, day) is None:
        raise SessionRefused("instructor has no verified, valid training authorization")
    a = store.callsign(callsign)
    if a is None or not a.usable_by(instructor_id):
        raise SessionRefused("callsign not assigned to the instructor")
    if not a.valid_on(day):
        raise SessionRefused(f"callsign {a.callsign} not valid on {day.isoformat()}")
    return lic, a


def start(store: IdentityStore, *, instructor_id: str, trainee_id: str, callsign: str,
          scope: Scope, presence: Presence, plan: ClassPlan, now: float, day: _dt.date,
          config: SessionConfig | None = None) -> TrainingSession:
    """Explicit start by the instructor. Raises SessionRefused on any missing condition."""
    if presence is not Presence.LOCAL_CONFIRMED:
        raise SessionRefused("instructor presence not confirmed locally")
    lic, a = _check(store, instructor_id, trainee_id, callsign, day)
    if not plan.permits(lic.licence_class, scope):
        raise SessionRefused("scope outside the instructor's class plan")
    return TrainingSession(store=store, instructor_id=instructor_id, trainee_id=trainee_id,
                           callsign=a.callsign, scope=scope, config=config or SessionConfig(),
                           now=now, day=day)


__all__ = ["ClassPlan", "Presence", "Scope", "SessionConfig", "SessionRefused", "SessionState",
           "TrainingSession", "start", "suffix_for"]
