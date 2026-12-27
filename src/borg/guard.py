# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Fail-safe guard state machines for TX/PTT and actuators (issue #5).

Pure logic: no I/O, no clocks, no threads. Every input carries the caller's
monotonic time `now` (seconds), so behaviour is deterministic and testable.
A real node runs the same rules locally and drives a hardware inhibit that
does not depend on this software (see docs/GUARD.md).

Invariants (tested in tests/test_guard.py):
  * After construction or reset() the output is OFF: PTT released, motor stopped.
  * After reset() every physical safety input (HW inhibit, limit switches,
    e-stop) is UNKNOWN and treated as ACTIVE until it is read again.
  * A latched lockout survives reset(); only a local clear removes it.
  * Only a LOCAL source can authorize; network sources can at most request.
  * Any fault (link loss, timeout, hardware inhibit, e-stop, limit, interlock)
    turns the output OFF; nothing turns it ON implicitly.
  * The output properties (`ptt`, `drive`) re-check inhibits and interlocks on
    every read, so a coupled guard never sees a stale ON output. Time-outs and
    the link watchdog act in tick(): firmware must call tick() on a fixed
    period (see docs/GUARD.md, F1).
"""
from __future__ import annotations

import dataclasses
import math
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable, Optional

LOCAL = "local"

Interlock = Optional[Callable[[], bool]]  # returns True while the output must stay off


class TxState(str, Enum):
    INHIBITED = "inhibited"   # default: receive only
    ARMED = "armed"           # locally authorized, not keyed
    KEYED = "keyed"           # PTT asserted
    LOCKOUT = "lockout"       # fault latched; needs local clear


class MotorState(str, Enum):
    STOPPED = "stopped"
    ENABLED = "enabled"       # locally enabled, not moving
    MOVING = "moving"
    LOCKOUT = "lockout"


class Direction(str, Enum):
    CW = "cw"
    CCW = "ccw"


@dataclass(frozen=True)
class TxConfig:
    arm_timeout_s: float = 300.0        # local authorization expires
    tx_timeout_s: float = 120.0         # time-out timer per keying
    link_timeout_s: float = 2.0         # watchdog for the control link
    lockout_on_tx_timeout: bool = True  # TOT latches until local clear

    def __post_init__(self):
        for name in ("arm_timeout_s", "tx_timeout_s", "link_timeout_s"):
            if not getattr(self, name) > 0:
                raise ValueError(f"{name} must be > 0")


@dataclass(frozen=True)
class MotorConfig:
    enable_timeout_s: float = 300.0
    motion_timeout_s: float = 60.0      # maximum single move
    link_timeout_s: float = 2.0
    reverse_dead_time_s: float = 1.0    # pause before reversing, and after reset

    def __post_init__(self):
        for name in ("enable_timeout_s", "motion_timeout_s", "link_timeout_s"):
            if not getattr(self, name) > 0:
                raise ValueError(f"{name} must be > 0")
        if self.reverse_dead_time_s < 0:
            raise ValueError("reverse_dead_time_s must be >= 0")


@dataclass
class _Base:
    events: list = field(default_factory=list)

    def _log(self, now: float, event: str) -> None:
        self.events.append((now, event))


class TxGuard(_Base):
    """PTT guard. `ptt` is the only output; it must drive the keying line."""

    def __init__(self, config: TxConfig | None = None, now: float = 0.0,
                 interlock: Interlock = None):
        super().__init__()
        self.config = config or TxConfig()
        self.interlock = interlock
        self.state = TxState.INHIBITED
        self.reset(now, reason="boot")

    # -- state -----------------------------------------------------------
    def reset(self, now: float, reason: str = "reset") -> None:
        """Boot/reset: never keyed, link lost, HW inhibit unknown (= active).

        A LOCKOUT is preserved: firmware must keep it in reset-surviving
        storage (e.g. RTC/NVS) or treat every cold boot as a lockout.
        """
        if self.state is not TxState.LOCKOUT:
            self.state = TxState.INHIBITED
        self.armed_at = None
        self.keyed_at = None
        self.last_heartbeat = None
        self.hw_inhibit = True  # unknown until set_hw_inhibit() reports the input
        self._log(now, f"reset:{reason}:{self.state.value}")

    def _blocked(self) -> bool:
        return self.hw_inhibit or (self.interlock is not None and self.interlock())

    @property
    def ptt(self) -> bool:
        return self.state is TxState.KEYED and not self._blocked()

    def _link_ok(self, now: float) -> bool:
        return (self.last_heartbeat is not None
                and 0 <= now - self.last_heartbeat <= self.config.link_timeout_s)

    def _drop(self, now: float, to: TxState, reason: str) -> None:
        if self.state is not to:
            self._log(now, f"{self.state.value}->{to.value}:{reason}")
        self.state = to
        self.keyed_at = None
        if to in (TxState.INHIBITED, TxState.LOCKOUT):
            self.armed_at = None

    # -- inputs ----------------------------------------------------------
    def heartbeat(self, now: float) -> None:
        # Evaluate the watchdog against the PREVIOUS heartbeat first, so a late
        # heartbeat cannot hide a link loss; only then refresh the link.
        self.tick(now)
        self.last_heartbeat = now

    def set_hw_inhibit(self, active: bool, now: float) -> None:
        """Report the current level of the hardware inhibit input."""
        self.hw_inhibit = bool(active)
        self.tick(now)

    def authorize(self, source: str, now: float) -> bool:
        """Local operator authorization; arms but never keys."""
        self.tick(now)
        if source != LOCAL:
            self._log(now, f"deny-authorize:{source}")
            return False
        if self.state is TxState.LOCKOUT or self.hw_inhibit:
            self._log(now, "deny-authorize:inhibit")
            return False
        if self.state is TxState.INHIBITED:
            self.state = TxState.ARMED
            self._log(now, "inhibited->armed:local")
        self.armed_at = now
        return True

    def revoke(self, now: float) -> None:
        if self.state is not TxState.LOCKOUT:
            self._drop(now, TxState.INHIBITED, "revoked")

    def request_ptt(self, source: str, now: float) -> bool:
        self.tick(now)
        if self.state is TxState.KEYED:
            return self.ptt
        if self.state is not TxState.ARMED or self._blocked() or not self._link_ok(now):
            self._log(now, f"deny-ptt:{source}")
            return False
        self.state = TxState.KEYED
        self.keyed_at = now
        self._log(now, f"armed->keyed:{source}")
        return True

    def release_ptt(self, now: float) -> None:
        if self.state is TxState.KEYED:
            self._drop(now, TxState.ARMED, "released")
        self.tick(now)

    def local_clear_lockout(self, source: str, now: float) -> bool:
        self.tick(now)
        if source != LOCAL or self.state is not TxState.LOCKOUT:
            return False
        self._drop(now, TxState.INHIBITED, "lockout-cleared")
        return True

    def tick(self, now: float) -> None:
        """Evaluate timeouts, inhibits and interlocks. Call periodically."""
        if self.state in (TxState.INHIBITED, TxState.LOCKOUT):
            return
        if self.hw_inhibit:
            self._drop(now, TxState.INHIBITED, "hw-inhibit")
            return
        if self.state is TxState.KEYED:
            if self.interlock is not None and self.interlock():
                self._drop(now, TxState.ARMED, "interlock")
            elif not self._link_ok(now):
                self._drop(now, TxState.INHIBITED, "link-lost")
                return
            elif now - self.keyed_at >= self.config.tx_timeout_s or now < self.keyed_at:
                to = TxState.LOCKOUT if self.config.lockout_on_tx_timeout else TxState.INHIBITED
                self._drop(now, to, "tx-timeout")
                return
        if self.armed_at is not None and (now - self.armed_at >= self.config.arm_timeout_s
                                          or now < self.armed_at):
            self._drop(now, TxState.INHIBITED, "arm-timeout")


class MotorGuard(_Base):
    """Actuator guard. Output: `drive` is None (stopped) or a Direction."""

    def __init__(self, config: MotorConfig | None = None, now: float = 0.0,
                 interlock: Interlock = None):
        super().__init__()
        self.config = config or MotorConfig()
        self.interlock = interlock
        self.state = MotorState.STOPPED
        self.reset(now, reason="boot")

    def reset(self, now: float, reason: str = "reset") -> None:
        """Boot/reset: stopped; limits and e-stop unknown (= active); dead time
        applies to every direction, since the motor may still be running down.
        A LOCKOUT is preserved (see TxGuard.reset)."""
        if self.state is not MotorState.LOCKOUT:
            self.state = MotorState.STOPPED
        self.direction = None
        self.enabled_at = None
        self.moving_since = None
        self.stopped_at = now
        self.last_direction = None
        self.dead_all = True  # dead time for both directions after reset
        self.last_heartbeat = None
        self.limits = {Direction.CW: True, Direction.CCW: True}
        self.estop = True
        self._log(now, f"reset:{reason}:{self.state.value}")

    def _blocked(self) -> bool:
        return self.estop or (self.interlock is not None and self.interlock())

    @property
    def drive(self):
        if self.state is not MotorState.MOVING or self._blocked() or self.limits[self.direction]:
            return None
        return self.direction

    def _link_ok(self, now: float) -> bool:
        return (self.last_heartbeat is not None
                and 0 <= now - self.last_heartbeat <= self.config.link_timeout_s)

    def _in_dead_time(self, d: Direction, now: float) -> bool:
        if now - self.stopped_at >= self.config.reverse_dead_time_s:
            return False
        return self.dead_all or (self.last_direction is not None and self.last_direction is not d)

    def _stop(self, now: float, to: MotorState, reason: str) -> None:
        if self.state is MotorState.MOVING:
            self.last_direction = self.direction
            self.dead_all = False
            self.stopped_at = now
        if self.state is not to:
            self._log(now, f"{self.state.value}->{to.value}:{reason}")
        self.state = to
        self.direction = None
        self.moving_since = None
        if to in (MotorState.STOPPED, MotorState.LOCKOUT):
            self.enabled_at = None

    def heartbeat(self, now: float) -> None:
        # Evaluate the watchdog against the PREVIOUS heartbeat first, so a late
        # heartbeat cannot hide a link loss; only then refresh the link.
        self.tick(now)
        self.last_heartbeat = now

    def set_limit(self, direction, active: bool, now: float) -> None:
        """Report the current level of one limit switch input."""
        self.limits[Direction(direction)] = bool(active)
        self.tick(now)

    def set_estop(self, active: bool, now: float) -> None:
        """Report the current level of the e-stop input. Pressing latches a
        lockout; releasing only allows a later local clear."""
        self.estop = bool(active)
        if self.estop:
            self._stop(now, MotorState.LOCKOUT, "e-stop")
        self.tick(now)

    def emergency_stop(self, now: float) -> None:
        """Software e-stop: latch a lockout from any state (input level unchanged)."""
        self._stop(now, MotorState.LOCKOUT, "e-stop")

    def local_clear_lockout(self, source: str, now: float) -> bool:
        self.tick(now)
        if source != LOCAL or self.state is not MotorState.LOCKOUT or self.estop:
            return False
        self._stop(now, MotorState.STOPPED, "lockout-cleared")
        return True

    def enable(self, source: str, now: float) -> bool:
        self.tick(now)
        if source != LOCAL or self.state is MotorState.LOCKOUT or self.estop:
            self._log(now, f"deny-enable:{source}")
            return False
        if self.state is MotorState.STOPPED:
            self.state = MotorState.ENABLED
            self._log(now, "stopped->enabled:local")
        self.enabled_at = now
        return True

    def disable(self, now: float) -> None:
        if self.state is not MotorState.LOCKOUT:
            self._stop(now, MotorState.STOPPED, "disabled")

    def move(self, direction, source: str, now: float) -> bool:
        self.tick(now)
        d = Direction(direction)
        if self.state is MotorState.MOVING and self.direction is d:
            return self.drive is d
        if self.state is MotorState.MOVING:  # reversal: stop first, honour dead time
            self._stop(now, MotorState.ENABLED, "reverse-request")
            self._log(now, f"deny-move:{source}:reverse-dead-time")
            return False
        ok = (self.state is MotorState.ENABLED and self._link_ok(now)
              and not self.limits[d] and not self._blocked()
              and not self._in_dead_time(d, now))
        if not ok:
            self._log(now, f"deny-move:{source}:{d.value}")
            return False
        self.state = MotorState.MOVING
        self.direction = d
        self.moving_since = now
        self._log(now, f"enabled->moving:{source}:{d.value}")
        return True

    def stop(self, now: float) -> None:
        if self.state is MotorState.MOVING:
            self._stop(now, MotorState.ENABLED, "stop")
        self.tick(now)

    def tick(self, now: float) -> None:
        if self.state in (MotorState.STOPPED, MotorState.LOCKOUT):
            return
        if self.estop:
            self._stop(now, MotorState.LOCKOUT, "e-stop")
            return
        if self.state is MotorState.MOVING:
            if not self._link_ok(now):
                self._stop(now, MotorState.STOPPED, "link-lost")
                return
            if self.limits[self.direction]:
                self._stop(now, MotorState.ENABLED, "limit")
            elif self.interlock is not None and self.interlock():
                self._stop(now, MotorState.ENABLED, "interlock")
            elif now - self.moving_since >= self.config.motion_timeout_s or now < self.moving_since:
                self._stop(now, MotorState.STOPPED, "motion-timeout")
                return
        if self.enabled_at is not None and (now - self.enabled_at >= self.config.enable_timeout_s
                                            or now < self.enabled_at):
            self._stop(now, MotorState.STOPPED, "enable-timeout")


def couple(tx: TxGuard, motor: MotorGuard) -> None:
    """Mutual interlock: no keying while the motor moves and vice versa.

    Uses the raw states (not the outputs) to avoid recursion. If both are ever
    active at once, both outputs read OFF.
    """
    tx_prev, motor_prev = tx.interlock, motor.interlock  # keep existing interlocks
    tx.interlock = lambda: motor.state is MotorState.MOVING or bool(tx_prev and tx_prev())
    motor.interlock = lambda: tx.state is TxState.KEYED or bool(motor_prev and motor_prev())


# -- station timeout check (#5) ----------------------------------------------
def finite_number(v) -> bool:
    """True for a finite int/float. bool, NaN, +-Infinity and ints too large
    for a float are not usable as timeouts."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return False
    try:
        return math.isfinite(v)
    except OverflowError:
        return False


def timeout_findings(tx: TxConfig | None = None, motor: MotorConfig | None = None, *,
                     tick_s: float, radio_tot_s: float | None = None,
                     motor_full_turn_s: float | None = None) -> list[str]:
    """Problems with a station's timeout values (empty list = consistent).

    Rules (docs/GUARD.md, "Timeouts and their reasons"):
    - F1: the tick period is at most a quarter of the shortest timeout.
    - The link watchdog is the shortest timeout of a guard; otherwise a link loss
      is noticed only after a longer timeout has already acted or not.
    - tx_timeout_s < arm_timeout_s, so one keying cannot outlast its authorization.
    - With a known radio time-out timer, tx_timeout_s + tick_s < radio_tot_s: the
      guard acts only in tick(), so this is what makes it end a transmission (and
      latch a lockout) before the radio does. Derived lane requirement, not ADR-0013.
    - motion_timeout_s < enable_timeout_s, and with a known full-turn time the
      motion timeout is at most 1.5x that time. The factor 1.5 is a voluntary
      margin of this repo (start-up, slow end of travel), not a measured value.
    This checks relations only; it does not make any value legal or measured."""
    out = []
    for cfg in (tx, motor):
        if cfg is not None:
            bad = [f.name for f in dataclasses.fields(cfg)
                   if not isinstance(getattr(cfg, f.name), bool)
                   and not finite_number(getattr(cfg, f.name))]
            if bad:
                return [f"{', '.join(bad)} must be finite"]
    num = finite_number
    if not (num(tick_s) and tick_s > 0):
        return ["tick_s must be a number > 0"]
    for name, v in (("radio_tot_s", radio_tot_s), ("motor_full_turn_s", motor_full_turn_s)):
        if v is not None and not (num(v) and v > 0):
            return [f"{name} must be a number > 0"]
    timeouts = []
    if tx is not None:
        timeouts += [tx.arm_timeout_s, tx.tx_timeout_s, tx.link_timeout_s]
        if tx.link_timeout_s >= min(tx.tx_timeout_s, tx.arm_timeout_s):
            out.append("tx: link_timeout_s must be shorter than tx_timeout_s and arm_timeout_s")
        if tx.tx_timeout_s >= tx.arm_timeout_s:
            out.append("tx: tx_timeout_s must be shorter than arm_timeout_s")
        if radio_tot_s is not None and tx.tx_timeout_s + tick_s >= radio_tot_s:
            out.append(f"tx: tx_timeout_s {tx.tx_timeout_s:g} s + tick {tick_s:g} s is not below the "
                       f"radio TOT {radio_tot_s:g} s; the guard would not end the transmission first")
        if not tx.lockout_on_tx_timeout:
            out.append("tx: lockout_on_tx_timeout is off; a TX timeout should latch until local clear")
    if motor is not None:
        timeouts += [motor.enable_timeout_s, motor.motion_timeout_s, motor.link_timeout_s]
        if motor.link_timeout_s >= min(motor.motion_timeout_s, motor.enable_timeout_s):
            out.append("motor: link_timeout_s must be shorter than motion_timeout_s and enable_timeout_s")
        if motor.motion_timeout_s >= motor.enable_timeout_s:
            out.append("motor: motion_timeout_s must be shorter than enable_timeout_s")
        if motor.reverse_dead_time_s <= 0:
            out.append("motor: reverse_dead_time_s should be > 0 (stop before reversing)")
        if motor_full_turn_s is not None and motor.motion_timeout_s > 1.5 * motor_full_turn_s:
            out.append(f"motor: motion_timeout_s {motor.motion_timeout_s:g} s exceeds 1.5 x the "
                       f"full-turn time {motor_full_turn_s:g} s; a stall would run too long")
    if timeouts and tick_s > min(timeouts) / 4:
        out.append(f"F1: tick period {tick_s:g} s is longer than a quarter of the shortest "
                   f"timeout ({min(timeouts):g} s)")
    return out
