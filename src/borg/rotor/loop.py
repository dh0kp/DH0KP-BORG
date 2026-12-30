# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Closed simulation loop: RotorSim <- MotorGuard.drive <- RotorController (#8, stage A).

One `step()` is one firmware period (GUARD.md F1):
  1. input scan: e-stop contact and both limit switches -> MotorGuard;
  2. MotorGuard.tick() (independent of the controller, like the node's own task);
  3. RotorController.update() - only while `controller_alive`, so a dead
     controller sends no heartbeat and the guard's link watchdog acts;
  4. the motor input is set to MotorGuard.drive and nothing else;
  5. invariants are checked, then the model advances by `dt`.
"""
from __future__ import annotations

from borg.guard import Direction, MotorGuard
from borg.rotor.controller import RotorController
from borg.rotor.sim import RotorSim


class SimLoop:
    def __init__(self, sim: RotorSim, guard: MotorGuard, controller: RotorController,
                 dt: float = 0.1):
        if not dt > 0:
            raise ValueError("dt must be > 0")
        self.sim, self.guard, self.controller, self.dt = sim, guard, controller, dt
        self.t0 = sim.t
        self.k = 0
        self.controller_alive = True
        self.violations: list = []
        self.history: list = []   # (t, guard.drive, sim.powered, true az)
        self.scan_inputs()

    @property
    def t(self) -> float:
        return self.t0 + self.k * self.dt   # integer steps: no float drift

    def scan_inputs(self) -> None:
        t, s, g = self.t, self.sim, self.guard
        g.set_estop(s.estop_pressed, t)
        for d in Direction:
            g.set_limit(d, s.limit_active(d), t)

    def _apply(self) -> None:
        t, s, g = self.t, self.sim, self.guard
        drive = g.drive
        if drive is not None and s.limit_active(drive):
            self.violations.append((t, f"drive {drive.value} against active limit"))
        s.set_drive(drive)
        if s.powered is not None and g.drive is not s.powered:
            self.violations.append((t, f"motor powered {s.powered.value} while guard drive is {g.drive}"))
        self.history.append((t, g.drive, s.powered, s.az))

    def step(self) -> None:
        t = self.t
        self.scan_inputs()
        self.guard.tick(t)
        if self.controller_alive:
            self.controller.update(t)
        self._apply()
        self.k += 1
        self.sim.advance_to(self.t)

    def run_for(self, seconds: float) -> None:
        for _ in range(int(round(seconds / self.dt))):
            self.step()

    def run_until(self, pred, max_s: float) -> bool:
        for _ in range(int(round(max_s / self.dt))):
            if pred():
                return True
            self.step()
        return bool(pred())

    def reset(self, reason: str = "reset") -> None:
        """Node reset/boot: guard and controller restart; the rotor keeps its
        momentum (it runs down), nothing is driven."""
        self.guard.reset(self.t, reason)
        self.controller.reset(self.t, reason)
        self._apply()
        self.scan_inputs()

    def check(self) -> list:
        """All invariant violations, including the model's own counters."""
        out = list(self.violations)
        s = self.sim
        if s.drive_into_active_limit:
            out.append(("sim", f"{s.drive_into_active_limit} drive commands against an active limit"))
        if s.reversed_while_turning:
            out.append(("sim", f"powered against the motion for {s.reversed_while_turning} sub-steps"))
        if s.hard_stop_hits:
            out.append(("sim", f"{s.hard_stop_hits} sub-steps against a mechanical stop"))
        return out
