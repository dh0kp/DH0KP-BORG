"""Fail-safe guard state machines for TX/PTT and actuators (issue #5).

Pure logic: no I/O, no clocks, no threads. Every input carries the caller's
monotonic time `now` (seconds), so behaviour is deterministic and testable.
A real node runs the same rules locally and drives a hardware inhibit that
does not depend on this software (see docs/GUARD.md).

Invariants (tested in tests/test_guard.py):
  * After construction or reset() the output is OFF: PTT released, motor stopped.
  * Only a LOCAL source can authorize; network sources can at most request.
  * Any fault (link loss, timeout, hardware inhibit, e-stop, limit) turns the
    output OFF immediately; nothing turns it ON implicitly.
  * Outputs are re-evaluated on every call, including tick().
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

LOCAL = "local"


class TxState(str, Enum):
    INHIBITED = "inhibited"   # default: receive only
    ARMED = "armed"           # locally authorized, not keyed
    KEYED = "keyed"           # PTT asserted
    LOCKOUT = "lockout"       # fault latched; needs local reset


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
    lockout_on_tx_timeout: bool = True  # TOT latches until local reset

    def __post_init__(self):
        for name in ("arm_timeout_s", "tx_timeout_s", "link_timeout_s"):
            if not getattr(self, name) > 0:
                raise ValueError(f"{name} must be > 0")


@dataclass(frozen=True)
class MotorConfig:
    enable_timeout_s: float = 300.0
    motion_timeout_s: float = 60.0      # maximum single move
    link_timeout_s: float = 2.0
    reverse_dead_time_s: float = 1.0    # pause before reversing direction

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

    def __init__(self, config: TxConfig | None = None, now: float = 0.0):
        super().__init__()
        self.config = config or TxConfig()
        self.reset(now, reason="boot")

    # -- state -----------------------------------------------------------
    def reset(self, now: float, reason: str = "reset") -> None:
        """Boot/reset: always INHIBITED, link considered lost."""
        self.state = TxState.INHIBITED
        self.armed_at = None
        self.keyed_at = None
        self.last_heartbeat = None
        self.hw_inhibit = False
        self._log(now, f"reset:{reason}")

    @property
    def ptt(self) -> bool:
        return self.state is TxState.KEYED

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
        self.last_heartbeat = now
        self.tick(now)

    def set_hw_inhibit(self, active: bool, now: float) -> None:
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
        self._drop(now, TxState.INHIBITED, "revoked")

    def request_ptt(self, source: str, now: float) -> bool:
        self.tick(now)
        if self.state is TxState.KEYED:
            return True
        if self.state is not TxState.ARMED or self.hw_inhibit or not self._link_ok(now):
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
        """Evaluate timeouts and inhibits. Call periodically."""
        if self.state in (TxState.INHIBITED, TxState.LOCKOUT):
            return
        if self.hw_inhibit:
            self._drop(now, TxState.INHIBITED, "hw-inhibit")
            return
        if self.state is TxState.KEYED:
            if not self._link_ok(now):
                self._drop(now, TxState.INHIBITED, "link-lost")
                return
            if now - self.keyed_at >= self.config.tx_timeout_s or now < self.keyed_at:
                to = TxState.LOCKOUT if self.config.lockout_on_tx_timeout else TxState.INHIBITED
                self._drop(now, to, "tx-timeout")
                return
        if self.armed_at is not None and (now - self.armed_at >= self.config.arm_timeout_s
                                          or now < self.armed_at):
            self._drop(now, TxState.INHIBITED, "arm-timeout")


class MotorGuard(_Base):
    """Actuator guard. Outputs: `drive` is None (stopped) or a Direction."""

    def __init__(self, config: MotorConfig | None = None, now: float = 0.0,
                 tx_guard: TxGuard | None = None):
        super().__init__()
        self.config = config or MotorConfig()
        self.tx_guard = tx_guard  # optional mutual interlock: no motion while keyed
        self.reset(now, reason="boot")

    def reset(self, now: float, reason: str = "reset") -> None:
        self.state = MotorState.STOPPED
        self.direction = None
        self.enabled_at = None
        self.moving_since = None
        self.stopped_at = now
        self.last_direction = None
        self.last_heartbeat = None
        self.limits = {Direction.CW: False, Direction.CCW: False}
        self.estop = False
        self._log(now, f"reset:{reason}")

    @property
    def drive(self):
        return self.direction if self.state is MotorState.MOVING else None

    def _link_ok(self, now: float) -> bool:
        return (self.last_heartbeat is not None
                and 0 <= now - self.last_heartbeat <= self.config.link_timeout_s)

    def _tx_blocks(self) -> bool:
        return self.tx_guard is not None and self.tx_guard.ptt

    def _stop(self, now: float, to: MotorState, reason: str) -> None:
        if self.state is MotorState.MOVING:
            self.last_direction = self.direction
            self.stopped_at = now
        if self.state is not to:
            self._log(now, f"{self.state.value}->{to.value}:{reason}")
        self.state = to
        self.direction = None
        self.moving_since = None
        if to in (MotorState.STOPPED, MotorState.LOCKOUT):
            self.enabled_at = None

    def heartbeat(self, now: float) -> None:
        self.last_heartbeat = now
        self.tick(now)

    def set_limit(self, direction: Direction, active: bool, now: float) -> None:
        self.limits[Direction(direction)] = bool(active)
        self.tick(now)

    def emergency_stop(self, now: float) -> None:  # immediate, from any state
        self.estop = True
        self._stop(now, MotorState.LOCKOUT, "e-stop")

    def local_clear_lockout(self, source: str, now: float) -> bool:
        self.tick(now)
        if source != LOCAL or self.state is not MotorState.LOCKOUT:
            return False
        self.estop = False
        self._stop(now, MotorState.STOPPED, "lockout-cleared")
        return True

    def enable(self, source: str, now: float) -> bool:
        self.tick(now)
        if source != LOCAL or self.state is MotorState.LOCKOUT:
            self._log(now, f"deny-enable:{source}")
            return False
        if self.state is MotorState.STOPPED:
            self.state = MotorState.ENABLED
            self._log(now, "stopped->enabled:local")
        self.enabled_at = now
        return True

    def disable(self, now: float) -> None:
        self._stop(now, MotorState.STOPPED, "disabled")

    def move(self, direction, source: str, now: float) -> bool:
        self.tick(now)
        d = Direction(direction)
        if self.state is MotorState.MOVING and self.direction is d:
            return True
        if self.state is MotorState.MOVING:  # reversal: stop first, honour dead time
            self._stop(now, MotorState.ENABLED, "reverse-request")
            self._log(now, f"deny-move:{source}:reverse-dead-time")
            return False
        ok = (self.state is MotorState.ENABLED and self._link_ok(now)
              and not self.limits[d] and not self._tx_blocks()
              and not (self.last_direction is not None and self.last_direction is not d
                       and now - self.stopped_at < self.config.reverse_dead_time_s))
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
        if self.state is MotorState.MOVING:
            if not self._link_ok(now):
                self._stop(now, MotorState.STOPPED, "link-lost")
                return
            if self.limits[self.direction]:
                self._stop(now, MotorState.ENABLED, "limit")
            elif self._tx_blocks():
                self._stop(now, MotorState.ENABLED, "tx-interlock")
            elif now - self.moving_since >= self.config.motion_timeout_s or now < self.moving_since:
                self._stop(now, MotorState.STOPPED, "motion-timeout")
                return
        if self.enabled_at is not None and (now - self.enabled_at >= self.config.enable_timeout_s
                                            or now < self.enabled_at):
            self._stop(now, MotorState.STOPPED, "enable-timeout")
