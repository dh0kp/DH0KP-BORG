# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Deterministic rotor model (#8, stage A, docs/ROTOR.md).

Time is given from outside (`advance_to(t)`); nothing reads a clock. The model
integrates with a fixed sub-step, so the same inputs give the same trajectory.

The only motor input is `set_drive(d)` with d in {None, Direction.CW,
Direction.CCW}: in the closed loop this is exactly `MotorGuard.drive`.
CW increases the mechanical azimuth. The mechanical azimuth may exceed 360 in
an overlap rotor (e.g. 0..450), as with rotctld's min_az/max_az.

Every number in RotorSimConfig is a PLACEHOLDER until the operator has
surveyed the real rotor (#8): rotor type, rate, run-down, limits and position
sensor are unknown.
"""
from __future__ import annotations

import math
import random
from dataclasses import dataclass
from typing import Optional

from borg.guard import Direction

_SIGN = {Direction.CW: 1.0, Direction.CCW: -1.0}


@dataclass(frozen=True)
class RotorSimConfig:
    min_az_deg: float = 0.0            # usable mechanical range, start (CCW end)
    max_az_deg: float = 360.0          # usable mechanical range, end (CW end); 450 = overlap
    switch_overtravel_deg: float = 2.0  # limit switch beyond the usable range
    hard_overtravel_deg: float = 5.0   # mechanical stop beyond the usable range
    ccw_switch_deg: Optional[float] = None  # explicit switch position (default: min - overtravel)
    cw_switch_deg: Optional[float] = None   # explicit switch position (default: max + overtravel)
    rate_dps: float = 6.0              # nominal rate, deg/s (placeholder: 60 s per turn)
    spinup_s: float = 0.3              # 0 -> full rate after power on
    coast_s: float = 0.5               # full rate -> 0 after power off (no brake)
    brake: bool = False                # optional brake, engages after brake_delay_s unpowered
    brake_delay_s: float = 0.1
    brake_stop_s: float = 0.1          # full rate -> 0 with the brake engaged
    switch_cuts_power: bool = True     # original limit stops kept (GUARD.md H4)
    resolution_deg: float = 0.5        # position sensor quantisation
    noise_deg: float = 0.0             # position sensor noise (Gaussian sigma)
    seed: int = 1                      # fixed seed for the noise
    substep_s: float = 0.01            # integration step

    def __post_init__(self):
        for name in ("rate_dps", "substep_s"):
            v = getattr(self, name)
            if not (math.isfinite(v) and v > 0):
                raise ValueError(f"{name} must be > 0")
        for name in ("spinup_s", "coast_s", "brake_delay_s", "brake_stop_s", "resolution_deg",
                     "noise_deg", "switch_overtravel_deg", "hard_overtravel_deg"):
            v = getattr(self, name)
            if not (math.isfinite(v) and v >= 0):
                raise ValueError(f"{name} must be >= 0")
        if not self.min_az_deg < self.max_az_deg:
            raise ValueError("min_az_deg must be < max_az_deg")
        if self.max_az_deg - self.min_az_deg > 540:
            raise ValueError("range above 540 deg is not modelled")
        lo, hi = self.hard_limits
        if not lo <= self.ccw_switch < self.cw_switch <= hi:
            raise ValueError("switches must lie inside the mechanical stops")

    @property
    def ccw_switch(self) -> float:
        return self.min_az_deg - self.switch_overtravel_deg if self.ccw_switch_deg is None \
            else self.ccw_switch_deg

    @property
    def cw_switch(self) -> float:
        return self.max_az_deg + self.switch_overtravel_deg if self.cw_switch_deg is None \
            else self.cw_switch_deg

    @property
    def hard_limits(self) -> tuple:
        return (self.min_az_deg - self.hard_overtravel_deg, self.max_az_deg + self.hard_overtravel_deg)


class RotorSim:
    """Simulated rotor with limit switches, e-stop contact and position sensor."""

    def __init__(self, config: RotorSimConfig | None = None, az_deg: float = 0.0, t: float = 0.0):
        self.config = c = config or RotorSimConfig()
        lo, hi = c.hard_limits
        if not lo <= az_deg <= hi:
            raise ValueError("start azimuth outside the mechanical stops")
        self.t = float(t)
        self.az = float(az_deg)        # true mechanical azimuth
        self.v = 0.0                   # signed angular velocity, deg/s
        self.drive: Optional[Direction] = None  # the motor input as last set
        self.estop_pressed = False     # physical e-stop contact; also cuts motor power (H4)
        self.rate_scale = 1.0          # < 1: heavy or iced rotor; 0: jammed
        self.unpowered_since = self.t
        self._last_powered: Optional[Direction] = None
        self._rng = random.Random(c.seed)
        self._frozen: Optional[float] = None   # sensor reading stuck at this value
        self.sensor_failed = False     # sensor open circuit: no reading at all
        # diagnostics, checked by the loop's invariants
        self.drive_into_active_limit = 0   # set_drive towards an active switch
        self.reversed_while_turning = 0    # powered against the current motion
        self.hard_stop_hits = 0           # sub-steps spent against a mechanical stop
        self.powered_time_s = 0.0

    # -- inputs -----------------------------------------------------------
    def set_drive(self, drive) -> None:
        d = None if drive is None else Direction(drive)
        if d is not None and self.limit_active(d):
            self.drive_into_active_limit += 1
        self.drive = d

    def freeze_sensor(self) -> None:
        """Position sensor sticks at its current reading (e.g. broken coupling)."""
        self._frozen = self._quantise(self.az)

    # -- outputs ----------------------------------------------------------
    def limit_active(self, d) -> bool:
        d = Direction(d)
        if d is Direction.CW:
            return self.az >= self.config.cw_switch
        return self.az <= self.config.ccw_switch

    @property
    def powered(self) -> Optional[Direction]:
        """Direction the motor is actually energised in (after the hardware cuts)."""
        d = self.drive
        if d is None or self.estop_pressed:
            return None
        if self.config.switch_cuts_power and self.limit_active(d):
            return None
        return d

    @property
    def turning(self) -> bool:
        return abs(self.v) > 1e-9

    def read_azimuth(self, now: float | None = None) -> Optional[float]:
        """Sensor reading in mechanical degrees, or None if the sensor failed."""
        if self.sensor_failed:
            return None
        if self._frozen is not None:
            return self._frozen
        noise = self._rng.gauss(0.0, self.config.noise_deg) if self.config.noise_deg else 0.0
        return self._quantise(self.az + noise)

    def _quantise(self, x: float) -> float:
        r = self.config.resolution_deg
        return round(x / r) * r if r else x

    # -- physics ------------------------------------------------------------
    def advance_to(self, t: float) -> None:
        c = self.config
        n = int(round((t - self.t) / c.substep_s))
        if n < 0:
            raise ValueError("time runs backwards")
        h = c.substep_s
        accel = c.rate_dps / c.spinup_s if c.spinup_s else math.inf
        for _ in range(n):
            p = self.powered
            if p is None and self._last_powered is not None:
                self.unpowered_since = self.t
            self._last_powered = p
            if p is not None:
                vt = _SIGN[p] * c.rate_dps * self.rate_scale
                if self.v * vt < 0 and self.turning:
                    self.reversed_while_turning += 1
                a = accel
                self.powered_time_s += h
            else:
                vt = 0.0
                braking = c.brake and self.t - self.unpowered_since >= c.brake_delay_s
                stop_s = c.brake_stop_s if braking else c.coast_s
                a = c.rate_dps / stop_s if stop_s else math.inf
            dv = vt - self.v
            self.v = vt if abs(dv) <= a * h else self.v + math.copysign(a * h, dv)
            self.az += self.v * h
            lo, hi = c.hard_limits
            if self.az < lo or self.az > hi:
                self.az = min(max(self.az, lo), hi)
                self.v = 0.0
                self.hard_stop_hits += 1
            self.t += h
        self.t = float(t)
