# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Azimuth controller: target -> actual, only through MotorGuard (#8, stage A).

The controller never powers anything itself. It asks `MotorGuard.move()` and
`MotorGuard.stop()`; whether the motor turns is decided by `MotorGuard.drive`.
It sends `MotorGuard.heartbeat()` on every `update()`, so when the controller
stops running (crash, hang, host down) the guard's link watchdog stops the motor.

Rules (docs/ROTOR.md):
  * Targets are compass azimuths 0..360; the controller picks the mechanical
    azimuth (with overlap, e.g. 0..450) that is nearest to the current position
    and inside [min_az, max_az]. The rotor never passes its end, so this is the
    shortest *allowed* path, not always the shortest angle.
  * Dead band: a target within `deadband_deg` of the position needs no move.
  * Run-down: the controller stops `stop_lead_deg` before the target, waits
    `settle_s`, then checks; at most `max_corrections` short correction moves.
  * Direction change: stop first; the guard enforces the reverse dead time and
    the controller retries until the guard accepts or `start_timeout_s` ends.
  * Own travel timeout per move (expected time x factor + margin); a move whose
    expected time exceeds the guard's motion_timeout_s is refused up front.
  * Progress watch: after `start_grace_s`, the position must advance by at least
    `progress_min_deg` in the commanded direction every `progress_window_s`;
    otherwise stop and fault (frozen sensor, jammed rotor, wrong wiring).
  * Every fault stops the motor and latches until `acknowledge(now)`.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable, Optional

from borg.guard import Direction, MotorGuard, MotorState

SOURCE = "rotor-controller"   # a non-local source: it may request motion, never enable


class CtrlState(str, Enum):
    IDLE = "idle"              # no target
    STARTING = "starting"      # waiting for the guard to accept the move (dead time)
    MOVING = "moving"          # guard drives towards the target
    SETTLING = "settling"      # stopped, waiting for run-down before checking
    AT_TARGET = "at-target"    # within the dead band
    FAULT = "fault"            # stopped; latched until acknowledge()


class Fault(str, Enum):
    ENCODER_LOST = "encoder-lost"            # no position reading
    STALLED = "stalled"                      # no progress: sensor frozen or rotor jammed
    WRONG_DIRECTION = "wrong-direction"      # position moves against the command
    MOVE_TIMEOUT = "move-timeout"            # controller's travel time exceeded
    START_DENIED = "start-denied"            # guard did not accept the move in time
    LIMIT = "limit"                          # limit switch in the travel direction
    ESTOP = "e-stop"                         # guard in lockout / e-stop active
    GUARD_STOPPED = "guard-stopped"          # guard stopped the move (link, timeout, interlock)
    NOT_SETTLED = "not-settled"              # still outside the dead band after corrections


class Reject(str, Enum):
    NOT_A_NUMBER = "not-a-number"
    OUT_OF_RANGE = "out-of-range"            # no mechanical azimuth inside [min_az, max_az]
    FAULT_PENDING = "fault-pending"          # acknowledge the fault first
    NO_POSITION = "no-position"              # position unknown
    NOT_ENABLED = "guard-not-enabled"        # the guard needs a local enable
    LIMIT_ACTIVE = "limit-active"            # limit switch active in the needed direction
    TOO_LONG = "exceeds-guard-motion-timeout"


@dataclass(frozen=True)
class ControllerConfig:
    min_az_deg: float = 0.0        # allowed mechanical range (rotctld min_az)
    max_az_deg: float = 360.0      # rotctld max_az; 450 for an overlap rotor
    rate_dps: float = 6.0          # nominal rate for the travel timeout (placeholder)
    deadband_deg: float = 2.0
    stop_lead_deg: float = 1.5     # expected run-down distance (placeholder: rate*coast/2)
    settle_s: float = 1.0          # >= run-down time of the rotor
    max_corrections: int = 2
    start_timeout_s: float = 3.0   # beyond this the guard's refusal is a fault
    timeout_factor: float = 1.5
    timeout_margin_s: float = 3.0
    start_grace_s: float = 1.0     # spin-up before progress is checked
    progress_window_s: float = 1.5
    progress_min_deg: float = 1.0

    def __post_init__(self):
        for f in self.__dataclass_fields__:
            v = getattr(self, f)
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
                raise ValueError(f"{f} must be a finite number")
        if not self.min_az_deg < self.max_az_deg:
            raise ValueError("min_az_deg must be < max_az_deg")
        if self.max_az_deg - self.min_az_deg > 540:
            raise ValueError("range above 540 deg is not supported")
        for f in ("rate_dps", "deadband_deg", "settle_s", "start_timeout_s", "progress_window_s",
                  "progress_min_deg"):
            if not getattr(self, f) > 0:
                raise ValueError(f"{f} must be > 0")
        if self.timeout_factor < 1 or self.stop_lead_deg < 0 or self.max_corrections < 0:
            raise ValueError("timeout_factor >= 1, stop_lead_deg >= 0, max_corrections >= 0")


@dataclass
class Result:
    ok: bool
    reason: str
    mech_target: Optional[float] = None


@dataclass
class RotorController:
    guard: MotorGuard
    read_azimuth: Callable[[float], Optional[float]]
    config: ControllerConfig = field(default_factory=ControllerConfig)
    events: list = field(default_factory=list)

    def __post_init__(self):
        self.reset(None, reason="boot")

    # -- bookkeeping ------------------------------------------------------------
    def _log(self, now, event: str) -> None:
        self.events.append((now, event))

    def reset(self, now, reason: str = "reset") -> None:
        """Forget target, fault and motion state. Does not move anything."""
        self.state = CtrlState.IDLE
        self.fault: Optional[Fault] = None
        self.fault_reason = ""
        self.target: Optional[float] = None
        self.direction: Optional[Direction] = None
        self.corrections = 0
        self.start_requested = None
        self.moving_since = None
        self.deadline = None
        self.settle_since = None
        self.progress_ref = None
        self._log(now, f"reset:{reason}")

    def _set(self, now, state: CtrlState, why: str) -> None:
        if state is not self.state:
            self._log(now, f"{self.state.value}->{state.value}:{why}")
        self.state = state

    def _fault(self, now, fault: Fault, reason: str) -> None:
        self.guard.stop(now)
        self.fault, self.fault_reason = fault, reason
        self.direction = None
        self._set(now, CtrlState.FAULT, f"{fault.value}:{reason}")

    # -- target selection -------------------------------------------------------
    def resolve(self, compass_deg: float, position: float) -> Optional[float]:
        """Mechanical azimuth for a compass azimuth: the candidate az + k*360
        inside [min_az, max_az] nearest to `position`, or None."""
        c = self.config
        cands = [compass_deg + k * 360.0 for k in range(-2, 3)]
        cands = [x for x in cands if c.min_az_deg <= x <= c.max_az_deg]
        if not cands:
            return None
        return min(cands, key=lambda x: (abs(x - position), x))

    def _travel_timeout(self, distance: float) -> float:
        c = self.config
        return (distance / c.rate_dps) * c.timeout_factor + c.timeout_margin_s

    # -- commands ---------------------------------------------------------------
    def set_target(self, compass_deg, now: float) -> Result:
        """Compass target 0..360 (360 == 0)."""
        if isinstance(compass_deg, bool) or not isinstance(compass_deg, (int, float)) \
                or not math.isfinite(compass_deg):
            return self._reject(now, Reject.NOT_A_NUMBER, compass_deg)
        if not 0.0 <= compass_deg <= 360.0:
            return self._reject(now, Reject.OUT_OF_RANGE, compass_deg)
        return self._accept(compass_deg, now, mechanical=False)

    def set_mech_target(self, mech_deg, now: float) -> Result:
        """Mechanical target inside [min_az, max_az] (rotctld-style, overlap explicit)."""
        if isinstance(mech_deg, bool) or not isinstance(mech_deg, (int, float)) \
                or not math.isfinite(mech_deg):
            return self._reject(now, Reject.NOT_A_NUMBER, mech_deg)
        if not self.config.min_az_deg <= mech_deg <= self.config.max_az_deg:
            return self._reject(now, Reject.OUT_OF_RANGE, mech_deg)
        return self._accept(mech_deg, now, mechanical=True)

    def _reject(self, now, why: Reject, value) -> Result:
        self._log(now, f"reject:{why.value}:{value!r}")
        return Result(False, why.value)

    def _accept(self, value: float, now: float, mechanical: bool) -> Result:
        if self.state is CtrlState.FAULT:
            return self._reject(now, Reject.FAULT_PENDING, value)
        self.guard.heartbeat(now)
        pos = self.read_azimuth(now)
        if pos is None:
            return self._reject(now, Reject.NO_POSITION, value)
        mech = value if mechanical else self.resolve(value, pos)
        if mech is None:
            return self._reject(now, Reject.OUT_OF_RANGE, value)
        err = mech - pos
        need = Direction.CW if err > 0 else Direction.CCW
        if abs(err) > self.config.deadband_deg:
            if self.guard.state not in (MotorState.ENABLED, MotorState.MOVING):
                return self._reject(now, Reject.NOT_ENABLED, value)
            if self.guard.limits[need]:
                return self._reject(now, Reject.LIMIT_ACTIVE, value)
            expected = abs(err) / self.config.rate_dps
            if expected >= self.guard.config.motion_timeout_s:
                return self._reject(now, Reject.TOO_LONG, value)
        self.target = mech
        self.corrections = 0
        self._log(now, f"target:{value:g}->mech:{mech:g}:pos:{pos:g}")
        if abs(err) <= self.config.deadband_deg:
            if self.state is CtrlState.MOVING:
                self.guard.stop(now)
            self.direction = None
            self._set(now, CtrlState.AT_TARGET, "in-deadband")
        elif self.state is CtrlState.MOVING and self.direction is need:
            self.deadline = now + self._travel_timeout(abs(err))   # same direction: keep going
        else:
            if self.state is CtrlState.MOVING:
                self.guard.stop(now)    # direction change: stop first, dead time follows
            self._start(now, need, "new-target")
        return Result(True, "accepted", mech)

    def stop(self, now: float) -> None:
        """Operator/API stop: stop the motor, drop the target."""
        self.guard.stop(now)
        self.target = None
        self.direction = None
        if self.state is not CtrlState.FAULT:
            self._set(now, CtrlState.IDLE, "stop")

    def acknowledge(self, now: float) -> bool:
        if self.state is not CtrlState.FAULT:
            return False
        self._log(now, f"acknowledge:{self.fault.value}")
        self.fault, self.fault_reason, self.target = None, "", None
        self._set(now, CtrlState.IDLE, "acknowledged")
        return True

    def _start(self, now, d: Direction, why: str) -> None:
        self.direction = d
        self.start_requested = now
        self._set(now, CtrlState.STARTING, f"{why}:{d.value}")

    # -- periodic -----------------------------------------------------------------
    def update(self, now: float) -> None:
        """Call on a fixed period while the controller runs. Sends the heartbeat."""
        self.guard.heartbeat(now)
        if self.state in (CtrlState.IDLE, CtrlState.AT_TARGET, CtrlState.FAULT):
            return
        pos = self.read_azimuth(now)
        if pos is None:
            self._fault(now, Fault.ENCODER_LOST, "no position reading")
            return
        c = self.config
        if self.state is CtrlState.STARTING:
            err = self.target - pos
            if abs(err) <= c.deadband_deg:
                self._set(now, CtrlState.AT_TARGET, "in-deadband")
                return
            self.direction = Direction.CW if err > 0 else Direction.CCW
            if self.guard.move(self.direction, SOURCE, now):
                self.moving_since = now
                self.deadline = now + self._travel_timeout(abs(err))
                self.progress_ref = None
                self._set(now, CtrlState.MOVING, f"guard-accepted:{self.direction.value}")
                return
            g = self.guard
            if g.state is MotorState.LOCKOUT or g.estop:
                self._fault(now, Fault.ESTOP, "guard in lockout")
            elif g.limits[self.direction]:
                self._fault(now, Fault.LIMIT, f"limit {self.direction.value} active")
            elif g.state is not MotorState.ENABLED:
                self._fault(now, Fault.GUARD_STOPPED, f"guard {g.state.value}")
            elif now - self.start_requested >= c.start_timeout_s:
                self._fault(now, Fault.START_DENIED, f"guard refused {self.direction.value} "
                            f"for {now - self.start_requested:g} s")
            return
        if self.state is CtrlState.MOVING:
            g, d = self.guard, self.direction
            if g.drive is not d:
                if g.state is MotorState.LOCKOUT or g.estop:
                    self._fault(now, Fault.ESTOP, "guard in lockout")
                elif g.limits[d]:
                    self._fault(now, Fault.LIMIT, f"limit {d.value} reached")
                else:
                    last = g.events[-1][1] if g.events else "?"
                    self._fault(now, Fault.GUARD_STOPPED, f"guard {g.state.value} ({last})")
                return
            if now >= self.deadline:
                self._fault(now, Fault.MOVE_TIMEOUT, f"travel exceeded {self.deadline - self.moving_since:g} s")
                return
            sign = 1.0 if d is Direction.CW else -1.0
            if (self.target - pos) * sign <= c.stop_lead_deg:
                self.guard.stop(now)
                self.settle_since = now
                self._set(now, CtrlState.SETTLING, f"stop-lead at {pos:g}")
                return
            if now - self.moving_since >= c.start_grace_s:
                if self.progress_ref is None:
                    self.progress_ref = (now, pos)
                elif now - self.progress_ref[0] >= c.progress_window_s:
                    moved = (pos - self.progress_ref[1]) * sign
                    window = now - self.progress_ref[0]
                    if moved <= -c.progress_min_deg:
                        self._fault(now, Fault.WRONG_DIRECTION, f"{moved:g} deg in {window:g} s")
                    elif moved < c.progress_min_deg:
                        self._fault(now, Fault.STALLED, f"{moved:g} deg in {window:g} s")
                    else:
                        self.progress_ref = (now, pos)
            return
        if self.state is CtrlState.SETTLING and now - self.settle_since >= c.settle_s:
            err = self.target - pos
            if abs(err) <= c.deadband_deg:
                self.direction = None
                self._set(now, CtrlState.AT_TARGET, f"settled at {pos:g}")
            elif self.corrections < c.max_corrections:
                self.corrections += 1
                self._start(now, Direction.CW if err > 0 else Direction.CCW,
                            f"correction-{self.corrections}")
            else:
                self._fault(now, Fault.NOT_SETTLED, f"error {err:g} deg after "
                            f"{self.corrections} corrections")
