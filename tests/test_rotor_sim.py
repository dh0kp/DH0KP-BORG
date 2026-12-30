# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Rotor simulation scenarios (#8, stage A). Simulation only, no hardware."""
import math
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
from borg.guard import LOCAL, Direction, MotorConfig, MotorGuard, MotorState  # noqa: E402
from borg.rotor.controller import (ControllerConfig, CtrlState, Fault, Reject,  # noqa: E402
                                   RotorController)
from borg.rotor.loop import SimLoop  # noqa: E402
from borg.rotor.sim import RotorSim, RotorSimConfig  # noqa: E402

GCFG = MotorConfig(enable_timeout_s=300, motion_timeout_s=90, link_timeout_s=2,
                   reverse_dead_time_s=1)
DONE = (CtrlState.AT_TARGET, CtrlState.FAULT, CtrlState.IDLE)


def make(az=90.0, gcfg=GCFG, enable=True, ctrl=None, **simkw):
    simkw.setdefault("noise_deg", 0.1)
    sim = RotorSim(RotorSimConfig(**simkw), az_deg=az)
    guard = MotorGuard(gcfg)
    cfg = ctrl or ControllerConfig(min_az_deg=sim.config.min_az_deg, max_az_deg=sim.config.max_az_deg)
    c = RotorController(guard, sim.read_azimuth, cfg)
    loop = SimLoop(sim, guard, c)
    if enable:
        guard.heartbeat(loop.t)
        assert guard.enable(LOCAL, loop.t)   # the operator's local enable
    return loop


def drive_spans(loop):
    """[(direction, t_on, t_off)] of the motor input as applied."""
    spans, cur = [], None
    for t, drive, _powered, _az in loop.history:
        if cur and drive is not cur[0]:
            spans.append((cur[0], cur[1], t))
            cur = None
        if cur is None and drive is not None:
            cur = (drive, t)
    if cur:
        spans.append((cur[0], cur[1], loop.t))
    return spans


class Base(unittest.TestCase):
    def assertInvariants(self, loop):
        # "the motor runs only while MotorGuard.drive != None" and
        # "never towards an active limit" - checked every step by the loop
        self.assertEqual(loop.check(), [])
        for t, drive, powered, _az in loop.history:
            if powered is not None:
                self.assertIs(drive, powered, t)

    def go(self, loop, compass, max_s=80):
        r = loop.controller.set_target(compass, loop.t)
        self.assertTrue(r.ok, r)
        loop.run_until(lambda: loop.controller.state in DONE, max_s)
        return r


class NormalMoves(Base):
    def test_cw_then_ccw(self):
        loop = make(90)
        c = loop.controller
        self.go(loop, 200)
        self.assertIs(c.state, CtrlState.AT_TARGET, c.events)
        self.assertLessEqual(abs(loop.sim.az - 200), c.config.deadband_deg)
        self.assertEqual({d for d, *_ in drive_spans(loop)}, {Direction.CW})
        n = len(loop.history)
        self.go(loop, 45)
        self.assertIs(c.state, CtrlState.AT_TARGET, c.events)
        self.assertLessEqual(abs(loop.sim.az - 45), c.config.deadband_deg)
        self.assertTrue(all(d in (None, Direction.CCW) for _, d, *_ in loop.history[n:]))
        self.assertIsNone(loop.guard.drive)
        self.assertInvariants(loop)

    def test_no_wrap_through_end_without_overlap(self):
        loop = make(350)          # 0..360 rotor: 350 -> 10 must go the long way, CCW
        self.go(loop, 10)
        self.assertIs(loop.controller.state, CtrlState.AT_TARGET)
        self.assertEqual({d for d, *_ in drive_spans(loop)}, {Direction.CCW})
        self.assertLess(min(az for *_, az in loop.history), 360)
        self.assertInvariants(loop)

    def test_brake_shortens_run_down(self):
        loop = make(90, brake=True)
        self.go(loop, 150)
        self.assertIs(loop.controller.state, CtrlState.AT_TARGET)
        self.assertInvariants(loop)

    def test_deterministic(self):
        runs = []
        for _ in range(2):
            loop = make(90, noise_deg=0.3, seed=7)
            self.go(loop, 250)
            runs.append((loop.t, loop.sim.az, loop.controller.events[-1]))
        self.assertEqual(runs[0], runs[1])


class DeadBand(Base):
    def test_target_inside_deadband_does_not_move(self):
        loop = make(100)
        r = loop.controller.set_target(101, loop.t)
        self.assertTrue(r.ok)
        self.assertIs(loop.controller.state, CtrlState.AT_TARGET)
        loop.run_for(5)
        self.assertEqual(drive_spans(loop), [])
        self.assertFalse(any(e.startswith("enabled->moving") for _, e in loop.guard.events))
        self.assertInvariants(loop)


class Reversal(Base):
    def test_direction_change_goes_through_stop_and_dead_time(self):
        loop = make(100)
        c = loop.controller
        c.set_target(300, loop.t)
        loop.run_for(8)
        self.assertIs(loop.guard.drive, Direction.CW)
        self.assertTrue(c.set_target(50, loop.t).ok)
        self.assertIsNone(loop.guard.drive)          # stop at once, no direct reversal
        loop.run_until(lambda: c.state in DONE, 80)
        self.assertIs(c.state, CtrlState.AT_TARGET, c.events)
        spans = drive_spans(loop)
        self.assertEqual([d for d, *_ in spans[:2]], [Direction.CW, Direction.CCW])
        gap = spans[1][1] - spans[0][2]
        self.assertGreaterEqual(gap + 1e-9, GCFG.reverse_dead_time_s)
        self.assertTrue(any("deny-move" in e for _, e in loop.guard.events))
        self.assertEqual(loop.sim.reversed_while_turning, 0)
        self.assertInvariants(loop)

    def test_dead_time_after_boot(self):
        loop = make(100)
        loop.controller.set_target(120, loop.t)
        loop.run_until(lambda: loop.guard.drive is not None, 5)
        self.assertGreaterEqual(loop.t, GCFG.reverse_dead_time_s)
        self.assertInvariants(loop)


class Limits(Base):
    def test_limit_switch_stops_and_blocks_that_direction(self):
        for cuts in (True, False):   # False: the guard alone must stop at the switch
            with self.subTest(switch_cuts_power=cuts):
                self._limit_scenario(cuts)

    def _limit_scenario(self, cuts):
        # switch misplaced inside the allowed range: CW switch at 350
        loop = make(300, cw_switch_deg=350, switch_cuts_power=cuts)
        c = loop.controller
        self.go(loop, 358)
        self.assertIs(c.state, CtrlState.FAULT)
        self.assertIs(c.fault, Fault.LIMIT)
        self.assertTrue(loop.sim.limit_active(Direction.CW))
        self.assertLess(loop.sim.az, 352)              # switch plus run-down
        self.assertTrue(c.acknowledge(loop.t))
        r = c.set_target(359, loop.t)
        self.assertEqual(r.reason, Reject.LIMIT_ACTIVE.value)
        loop.run_for(3)
        self.assertFalse(any(d is Direction.CW for _, d, *_ in loop.history[-30:]))
        # the other direction is free
        self.go(loop, 320)
        self.assertIs(c.state, CtrlState.AT_TARGET, c.events)
        self.assertInvariants(loop)

    def test_guard_refuses_move_towards_active_limit(self):
        loop = make(364)          # beyond the CW switch (362) after a manual move
        g = loop.guard
        loop.run_for(1.5)
        self.assertFalse(g.move(Direction.CW, "test", loop.t))
        self.assertIsNone(g.drive)
        self.assertInvariants(loop)

    def test_unknown_limits_after_boot_count_as_active(self):
        sim = RotorSim(RotorSimConfig(), az_deg=100)
        g = MotorGuard(GCFG)
        self.assertTrue(all(g.limits.values()))    # before the first input scan
        c = RotorController(g, sim.read_azimuth)
        self.assertFalse(c.set_target(200, 0).ok)  # not enabled, limits unknown
        self.assertIsNone(g.drive)


class EStopAndLink(Base):
    def test_estop_during_move_stops_at_once(self):
        loop = make(90)
        c = loop.controller
        c.set_target(250, loop.t)
        loop.run_for(6)
        self.assertIs(loop.sim.powered, Direction.CW)
        loop.sim.estop_pressed = True
        loop.step()
        self.assertIsNone(loop.guard.drive)
        self.assertIsNone(loop.sim.powered)
        self.assertIs(loop.guard.state, MotorState.LOCKOUT)
        self.assertIs(c.fault, Fault.ESTOP)
        az = loop.sim.az
        loop.run_for(5)
        self.assertLess(loop.sim.az - az, 6.0 * 0.5)   # run-down only
        loop.sim.estop_pressed = False
        loop.run_for(5)
        self.assertIs(loop.guard.state, MotorState.LOCKOUT)   # needs a local clear
        self.assertIsNone(loop.sim.powered)
        self.assertInvariants(loop)

    def test_heartbeat_loss_stops(self):
        loop = make(90)
        c = loop.controller
        c.set_target(250, loop.t)
        loop.run_for(6)
        self.assertIs(loop.sim.powered, Direction.CW)
        lost = loop.t
        loop.controller_alive = False     # controller hangs: no heartbeat
        loop.run_until(lambda: loop.guard.drive is None, 10)
        self.assertLessEqual(loop.t - lost, GCFG.link_timeout_s + 2 * loop.dt)
        self.assertIs(loop.guard.state, MotorState.STOPPED)
        self.assertTrue(any("link-lost" in e for _, e in loop.guard.events))
        loop.run_for(3)
        self.assertIsNone(loop.sim.powered)
        loop.controller_alive = True      # controller comes back: no restart by itself
        loop.run_for(3)
        self.assertIs(c.fault, Fault.GUARD_STOPPED)
        self.assertIsNone(loop.sim.powered)
        self.assertInvariants(loop)


class Sensor(Base):
    def test_frozen_sensor_gives_progress_fault(self):
        loop = make(90)
        c = loop.controller
        c.set_target(250, loop.t)
        loop.run_for(5)
        loop.sim.freeze_sensor()
        loop.run_until(lambda: c.state is CtrlState.FAULT, 10)
        self.assertIs(c.fault, Fault.STALLED, c.events)
        self.assertIsNone(loop.guard.drive)
        self.assertIsNone(loop.sim.powered)
        self.assertInvariants(loop)

    def test_failed_sensor(self):
        loop = make(90)
        c = loop.controller
        c.set_target(250, loop.t)
        loop.run_for(5)
        loop.sim.sensor_failed = True
        loop.step()
        self.assertIs(c.fault, Fault.ENCODER_LOST)
        self.assertIsNone(loop.sim.powered)
        self.assertInvariants(loop)

    def test_jammed_rotor(self):
        loop = make(90)
        loop.sim.rate_scale = 0.0
        loop.controller.set_target(250, loop.t)
        loop.run_until(lambda: loop.controller.state is CtrlState.FAULT, 10)
        self.assertIs(loop.controller.fault, Fault.STALLED)
        self.assertInvariants(loop)

    def test_wrong_direction(self):
        loop = make(200)
        c = loop.controller
        c.set_target(300, loop.t)
        loop.run_for(1.5)
        # sensor wired the wrong way round: reading falls while the rotor turns CW
        loop.sim.read_azimuth = lambda now=None: 400 - loop.sim.az
        c.read_azimuth = loop.sim.read_azimuth
        loop.run_until(lambda: c.state is CtrlState.FAULT, 10)
        self.assertIs(c.fault, Fault.WRONG_DIRECTION, c.events)
        self.assertIsNone(loop.sim.powered)
        self.assertInvariants(loop)


class Timeouts(Base):
    def test_controller_travel_timeout(self):
        loop = make(30)
        c = loop.controller
        loop.sim.rate_scale = 0.3          # heavy rotor: moves, but too slowly
        r = c.set_target(300, loop.t)
        self.assertTrue(r.ok)
        loop.run_until(lambda: c.state is CtrlState.FAULT, 120)
        self.assertIs(c.fault, Fault.MOVE_TIMEOUT, c.events)
        expected = 270 / 6.0 * 1.5 + 3.0
        self.assertAlmostEqual(c.events[-1][0] - 1.0, expected, delta=0.2)  # 1 s boot dead time
        self.assertIsNone(loop.sim.powered)
        self.assertInvariants(loop)

    def test_guard_motion_timeout_is_the_backstop(self):
        gcfg = MotorConfig(enable_timeout_s=300, motion_timeout_s=50, link_timeout_s=2,
                           reverse_dead_time_s=1)
        loop = make(30, gcfg=gcfg, ctrl=ControllerConfig(timeout_factor=5))
        c = loop.controller
        loop.sim.rate_scale = 0.3
        self.assertTrue(c.set_target(300, loop.t).ok)
        loop.run_until(lambda: c.state is CtrlState.FAULT, 120)
        self.assertIs(c.fault, Fault.GUARD_STOPPED, c.events)
        self.assertIn("motion-timeout", c.fault_reason)
        self.assertInvariants(loop)

    def test_move_longer_than_guard_timeout_is_refused(self):
        gcfg = MotorConfig(enable_timeout_s=300, motion_timeout_s=20, link_timeout_s=2,
                           reverse_dead_time_s=1)
        loop = make(10, gcfg=gcfg)
        r = loop.controller.set_target(350, loop.t)
        self.assertEqual(r.reason, Reject.TOO_LONG.value)
        loop.run_for(3)
        self.assertEqual(drive_spans(loop), [])
        self.assertInvariants(loop)


class Overlap(Base):
    def test_resolution_picks_nearest_allowed(self):
        loop = make(400, max_az_deg=450)
        c = loop.controller
        self.assertEqual(c.resolve(30, 400), 390)
        self.assertEqual(c.resolve(80, 400), 440)
        self.assertEqual(c.resolve(20, 50), 20)
        self.assertEqual(c.resolve(100, 440), 100)    # 460 is beyond max_az
        self.assertEqual(c.resolve(350, 10), 350)
        self.assertEqual(c.resolve(0, 300), 360)

    def test_move_through_north_in_overlap(self):
        loop = make(340, max_az_deg=450)
        c = loop.controller
        r = self.go(loop, 30)              # 340 -> 390 CW across north
        self.assertEqual(r.mech_target, 390)
        self.assertIs(c.state, CtrlState.AT_TARGET, c.events)
        self.assertLessEqual(abs(loop.sim.az - 390), c.config.deadband_deg)
        self.assertEqual({d for d, *_ in drive_spans(loop)}, {Direction.CW})
        self.go(loop, 350)                  # back: 390 -> 350 CCW, not 710
        self.assertLessEqual(abs(loop.sim.az - 350), c.config.deadband_deg)
        self.assertInvariants(loop)

    def test_explicit_mechanical_target(self):
        loop = make(100, max_az_deg=450)
        c = loop.controller
        self.assertTrue(c.set_mech_target(420, loop.t).ok)
        loop.run_until(lambda: c.state in DONE, 80)
        self.assertLessEqual(abs(loop.sim.az - 420), c.config.deadband_deg)
        self.assertEqual(c.set_mech_target(455, loop.t).reason, Reject.OUT_OF_RANGE.value)
        self.assertInvariants(loop)


class Rejections(Base):
    def test_targets_outside_are_refused(self):
        loop = make(100)
        c = loop.controller
        for bad, why in ((-5, Reject.OUT_OF_RANGE), (361, Reject.OUT_OF_RANGE),
                         (math.nan, Reject.NOT_A_NUMBER), (math.inf, Reject.NOT_A_NUMBER),
                         ("90", Reject.NOT_A_NUMBER), (True, Reject.NOT_A_NUMBER)):
            r = c.set_target(bad, loop.t)
            self.assertFalse(r.ok)
            self.assertEqual(r.reason, why.value, bad)
        self.assertEqual(c.set_mech_target(-1, loop.t).reason, Reject.OUT_OF_RANGE.value)
        self.assertEqual(c.set_mech_target(361, loop.t).reason, Reject.OUT_OF_RANGE.value)
        loop.run_for(3)
        self.assertIs(c.state, CtrlState.IDLE)
        self.assertEqual(drive_spans(loop), [])
        self.assertInvariants(loop)

    def test_restricted_range_refuses_unreachable_compass(self):
        sim_cfg = dict(min_az_deg=90, max_az_deg=270)
        loop = make(180, **sim_cfg)
        self.assertEqual(loop.controller.set_target(10, loop.t).reason, Reject.OUT_OF_RANGE.value)

    def test_fault_must_be_acknowledged(self):
        loop = make(90)
        c = loop.controller
        c.set_target(250, loop.t)
        loop.run_for(3)
        loop.sim.sensor_failed = True
        loop.step()
        loop.sim.sensor_failed = False
        self.assertEqual(c.set_target(100, loop.t).reason, Reject.FAULT_PENDING.value)
        self.assertTrue(c.acknowledge(loop.t))
        self.assertTrue(c.set_target(100, loop.t).ok)

    def test_not_enabled_refused(self):
        loop = make(90, enable=False)
        self.assertEqual(loop.controller.set_target(200, loop.t).reason, Reject.NOT_ENABLED.value)
        loop.run_for(3)
        self.assertEqual(drive_spans(loop), [])

    def test_operator_stop(self):
        loop = make(90)
        c = loop.controller
        c.set_target(250, loop.t)
        loop.run_for(5)
        self.assertIs(loop.sim.powered, Direction.CW)
        c.stop(loop.t)
        self.assertIsNone(loop.guard.drive)
        loop.step()
        self.assertIsNone(loop.sim.powered)
        loop.run_for(5)
        self.assertIs(c.state, CtrlState.IDLE)
        self.assertEqual(len(drive_spans(loop)), 1)
        self.assertInvariants(loop)


class ResetBoot(Base):
    def test_boot_stands_still(self):
        loop = make(90, enable=False)
        loop.run_for(10)
        self.assertIs(loop.guard.state, MotorState.STOPPED)
        self.assertIs(loop.controller.state, CtrlState.IDLE)
        self.assertEqual(drive_spans(loop), [])
        self.assertEqual(loop.sim.az, 90)
        self.assertInvariants(loop)

    def test_reset_during_move_stops_and_stays(self):
        loop = make(90)
        c = loop.controller
        c.set_target(250, loop.t)
        loop.run_for(6)
        self.assertIs(loop.sim.powered, Direction.CW)
        loop.reset()
        self.assertIsNone(loop.guard.drive)
        self.assertIsNone(loop.sim.powered)
        self.assertIs(loop.guard.state, MotorState.STOPPED)
        self.assertIs(c.state, CtrlState.IDLE)
        self.assertIsNone(c.target)
        loop.run_for(2)
        az = loop.sim.az
        loop.run_for(10)
        self.assertEqual(loop.sim.az, az)
        self.assertEqual(len(drive_spans(loop)), 1)
        self.assertInvariants(loop)


class Configs(unittest.TestCase):
    def test_bad_configs(self):
        for kw in (dict(rate_dps=0), dict(min_az_deg=10, max_az_deg=5), dict(max_az_deg=600),
                   dict(cw_switch_deg=400), dict(noise_deg=-1)):
            with self.assertRaises(ValueError, msg=kw):
                RotorSimConfig(**kw)
        for kw in (dict(deadband_deg=0), dict(rate_dps=math.nan), dict(timeout_factor=0.5),
                   dict(min_az_deg=0, max_az_deg=0)):
            with self.assertRaises(ValueError, msg=kw):
                ControllerConfig(**kw)


if __name__ == "__main__":
    unittest.main()
