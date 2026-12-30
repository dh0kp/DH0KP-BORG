# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Azimuth search scenarios (#14, stage A). Simulation only, no hardware."""
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
from borg.contest.locator import LocatorError  # noqa: E402
from borg.guard import LOCAL, MotorConfig, MotorGuard, MotorState  # noqa: E402
from borg.rotor.controller import ControllerConfig, CtrlState, Fault, RotorController  # noqa: E402
from borg.rotor.loop import SimLoop  # noqa: E402
from borg.rotor.search import (AntennaPattern, RotorSearch, SearchConfig,  # noqa: E402
                               SearchState, SimSignal, locator_heading, run, wrap180)
from borg.rotor.sim import RotorSim, RotorSimConfig  # noqa: E402

GCFG = MotorConfig(enable_timeout_s=300, motion_timeout_s=90, link_timeout_s=2,
                   reverse_dead_time_s=1)
TOL_DEG = 4.0   # controller dead band (2) + estimate error; a voluntary test tolerance


def make(az, start, source, max_az=360.0, seed=1, scfg=None, enable=True, sim_kw=None, **sig_kw):
    sk = dict(max_az_deg=max_az, noise_deg=0.1)
    sk.update(sim_kw or {})
    sim = RotorSim(RotorSimConfig(**sk), az_deg=az)
    guard = MotorGuard(GCFG)
    ctrl = RotorController(guard, sim.read_azimuth, ControllerConfig(max_az_deg=max_az))
    loop = SimLoop(sim, guard, ctrl)
    if enable:
        guard.heartbeat(loop.t)
        assert guard.enable(LOCAL, loop.t)     # the operator's local guard enable
    signal = SimSignal(source, seed=seed, **sig_kw)
    search = RotorSearch(ctrl, signal.measure_fn(sim), start, scfg or SearchConfig())
    return loop, search


def started(*a, **kw):
    loop, search = make(*a, **kw)
    assert search.release(LOCAL, loop.t)
    assert search.start(loop.t), search.events
    return loop, search


def moved(loop, since=0):
    return any(d is not None for _, d, *_ in loop.history[since:])


class Base(unittest.TestCase):
    def assertInvariants(self, loop):
        # same invariants as tests/test_rotor_sim.py: motor only while drive != None
        # and in that direction, never against an active limit, never a hard stop
        self.assertEqual(loop.check(), [])
        for t, drive, powered, _az in loop.history:
            if powered is not None:
                self.assertIs(drive, powered, t)

    def assertStandsStill(self, loop, seconds=5):
        loop.run_for(2)                           # run-down
        az, n = loop.sim.az, len(loop.history)
        loop.run_for(seconds)
        self.assertEqual(loop.sim.az, az)
        self.assertFalse(moved(loop, n))
        self.assertIsNone(loop.guard.drive)


class Heading(unittest.TestCase):
    # Reference values (computed on a sphere, centres of the locators differ from
    # the reference coordinates by less than 2.5'):
    #  - Ed Williams, Aviation Formulary, worked example LAX (33d57'N 118d24'W) ->
    #    JFK (40d38'N 73d47'W): initial course 66 deg, distance 2144 nm (3971 km).
    #  - Wikipedia "Great-circle navigation", example Valparaiso (33S 71.6W) ->
    #    Shanghai (31.4N 121.8E): alpha1 = -94.41 deg (265.59), sigma = 168.56 deg
    #    (18743 km at R = 6371 km).
    VECTORS = (("DM03TW", "FN30CP", 66.0, 3971.0),
               ("FF47EA", "PM01VJ", 265.59, 18743.0),
               ("JO40", "JO41", 0.0, 111.2),          # same meridian: north
               ("JO41", "JO40", 180.0, 111.2),        # and back: south
               ("JJ00", "KJ00", 90.0, 2224.0))        # near the equator: east

    def test_known_pairs(self):
        for a, b, az, km in self.VECTORS:
            got_az, got_km = locator_heading(a, b)
            self.assertLessEqual(abs(wrap180(got_az - az)), 1.0, (a, b, got_az))
            self.assertLessEqual(abs(got_km - km) / km, 0.01, (a, b, got_km))

    def test_lower_case_and_errors(self):
        self.assertEqual(locator_heading("dm03tw", "fn30cp"), locator_heading("DM03TW", "FN30CP"))
        for bad in ("JO4", "ZZ00", "", None):
            with self.assertRaises(LocatorError):
                locator_heading(bad, "JO41")
        with self.assertRaises(ValueError):
            locator_heading("JO40", "JO40")


class Pattern(unittest.TestCase):
    def test_pattern_shape(self):
        p = AntennaPattern()
        self.assertEqual(p.gain_db(0), 0)
        self.assertAlmostEqual(p.gain_db(15), -3.0)        # half power at hpbw/2
        self.assertEqual(p.gain_db(370), p.gain_db(10))
        self.assertEqual(p.gain_db(-40), p.gain_db(40))
        self.assertAlmostEqual(p.gain_db(180), -25.0)      # front/back
        self.assertAlmostEqual(p.gain_db(45), -18.0)       # first side lobe
        self.assertTrue(all(p.gain_db(x) >= -40 for x in range(0, 360)))
        with self.assertRaises(ValueError):
            AntennaPattern(hpbw_deg=0)

    def test_signal_is_seeded(self):
        a = [SimSignal(100, seed=5).snr_db(100, t * 0.2) for t in range(20)]
        b = [SimSignal(100, seed=5).snr_db(100, t * 0.2) for t in range(20)]
        c = [SimSignal(100, seed=6).snr_db(100, t * 0.2) for t in range(20)]
        self.assertEqual(a, b)
        self.assertNotEqual(a, c)


class Finds(Base):
    def check_found(self, loop, search, source):
        self.assertIs(search.state, SearchState.FOUND, (search.reason, search.events[-5:]))
        self.assertLessEqual(abs(wrap180(search.best_compass - source)), TOL_DEG)
        self.assertLessEqual(abs(wrap180(loop.sim.az - source)), TOL_DEG)
        self.assertIsNone(loop.guard.drive)
        self.assertEqual(search.protocol[-1].phase, "final")
        self.assertInvariants(loop)

    def test_finds_source_for_several_seeds_and_positions(self):
        n = 0
        for az, start, source in ((90, 100, 120), (90, 100, 80), (200, 150, 170),
                                  (100, 30, 40), (10, 60, 22)):
            for seed in (1, 2, 3):
                with self.subTest(az=az, start=start, source=source, seed=seed):
                    loop, search = started(az, start, source, seed=seed)
                    self.assertTrue(run(loop, search, 300))
                    self.check_found(loop, search, source)
                    self.assertLessEqual(search.moves, search.config.max_moves)
                    lo, hi = search.window
                    t0 = search.protocol[0].t_start      # from the first measurement on,
                    self.assertTrue(all(lo - 3 <= a <= hi + 3   # the rotor stays in the window
                                        for t, *_, a in loop.history if t >= t0))
                    n += 1
        self.assertEqual(n, 15)

    def test_across_north_with_overlap(self):
        for seed in (1, 2, 3):
            loop, search = started(300, 350, 15, max_az=450, seed=seed)
            self.assertEqual(search.window, (290, 410))
            self.assertTrue(run(loop, search, 300))
            self.check_found(loop, search, 15)
            self.assertGreater(loop.sim.az, 360)       # mechanical 375, not 15 the long way

    def test_window_clipped_at_end_without_overlap(self):
        loop, search = started(10, 10, 8)
        self.assertEqual(search.window, (0, 70))
        self.assertTrue(run(loop, search, 300))
        self.check_found(loop, search, 8)
        self.assertGreaterEqual(min(a for *_, a in loop.history), -1)

    def test_fading_and_outliers_with_median(self):
        for seed in (1, 2, 3, 4):
            loop, search = started(90, 100, 125, seed=seed, fade_db=2.0, fade_period_s=30,
                                   outlier_prob=0.1, outlier_db=15)
            self.assertTrue(run(loop, search, 300))
            self.check_found(loop, search, 125)

    def test_mean_statistic(self):
        loop, search = started(90, 100, 110, scfg=SearchConfig(statistic="mean"))
        self.assertTrue(run(loop, search, 300))
        self.check_found(loop, search, 110)

    def test_protocol(self):
        loop, search = started(90, 100, 120)
        run(loop, search, 300)
        cfg = search.config
        phases = [m.phase for m in search.protocol]
        self.assertEqual(phases[0], "coarse")
        self.assertEqual(search.protocol[0].target_mech, 100)       # starts at the locator direction
        self.assertEqual(phases.count("coarse"), 9)                 # 100 +- 60 in 15 deg steps
        self.assertEqual(phases.count("fine"), 4)
        for m in search.protocol:
            self.assertEqual(len(m.samples), cfg.samples)
            self.assertAlmostEqual(m.t_end - m.t_start, (cfg.samples - 1) * cfg.sample_interval_s)
            self.assertLessEqual(abs(m.position - m.target_mech), 2.5)
        coarse = sorted(m.target_mech for m in search.protocol if m.phase == "coarse")
        self.assertEqual(coarse, [40, 55, 70, 85, 100, 115, 130, 145, 160])

    def test_reproducible(self):
        runs = []
        for _ in range(2):
            loop, search = started(90, 100, 120, seed=7, fade_db=1.0, outlier_prob=0.05)
            run(loop, search, 300)
            runs.append((search.protocol, search.events, search.best_mech, loop.sim.az, loop.t))
        self.assertEqual(runs[0], runs[1])
        loop, search = started(90, 100, 120, seed=8, fade_db=1.0, outlier_prob=0.05)
        run(loop, search, 300)
        self.assertNotEqual([m.samples for m in search.protocol], [m.samples for m in runs[0][0]])


class NotFound(Base):
    def check_not_found(self, loop, search, why):
        self.assertIs(search.state, SearchState.NOT_FOUND, search.events[-5:])
        self.assertTrue(search.reason.startswith(why), search.reason)
        self.assertIsNone(search.best_mech)
        self.assertLessEqual(abs(loop.sim.az - search.center_mech), 2.0)   # back at the start
        self.assertStandsStill(loop)
        self.assertInvariants(loop)

    def test_source_behind_window(self):
        loop, search = started(90, 90, 240)
        self.assertTrue(run(loop, search, 300))
        self.check_not_found(loop, search, "below-min-level")

    def test_source_just_outside_window(self):
        loop, search = started(90, 90, 165)
        self.assertTrue(run(loop, search, 300))
        self.check_not_found(loop, search, "peak-at-window-edge")

    def test_weak_source(self):
        loop, search = started(90, 90, 100, source_dbm=-125)
        self.assertTrue(run(loop, search, 300))
        self.check_not_found(loop, search, "below-min-level")

    def test_flat_signal_has_no_peak(self):
        loop, search = started(90, 90, 100, pattern=AntennaPattern(hpbw_deg=2000),
                               scfg=SearchConfig(min_level=None))
        self.assertTrue(run(loop, search, 300))
        self.check_not_found(loop, search, "no-peak")

    def test_no_crossing_of_the_end_without_overlap(self):
        loop, search = started(20, 5, 355)          # 0..360 rotor: 355 is behind the CCW end
        self.assertEqual(search.window, (0, 65))
        self.assertTrue(run(loop, search, 300))
        self.check_not_found(loop, search, "peak-at-window-edge")
        self.assertLess(max(a for *_, a in loop.history), 70)


class Release(Base):
    def test_no_release_no_motion(self):
        loop, search = make(90, 100, 120)
        self.assertFalse(search.start(loop.t))
        self.assertIn("deny-start:no-local-release", search.events[-1][1])
        run(loop, search, 30)
        loop.run_for(10)
        self.assertFalse(moved(loop))
        self.assertIs(search.state, SearchState.IDLE)
        self.assertEqual(search.protocol, [])

    def test_network_cannot_release(self):
        loop, search = make(90, 100, 120)
        for src in ("network", "rotor-controller", "api", "mqtt"):
            self.assertFalse(search.release(src, loop.t))
        self.assertFalse(search.start(loop.t))
        loop.run_for(5)
        self.assertFalse(moved(loop))

    def test_release_expires_and_is_used_once(self):
        loop, search = make(90, 100, 120)
        search.release(LOCAL, loop.t)
        loop.run_for(search.config.release_timeout_s + 1)
        self.assertFalse(search.start(loop.t))
        self.assertIn("release-expired", search.events[-1][1])
        self.assertFalse(search.start(loop.t))                     # dropped, not kept
        self.assertIn("no-local-release", search.events[-1][1])
        self.assertFalse(moved(loop))

    def test_release_does_not_enable_guard(self):
        loop, search = make(90, 100, 120, enable=False)
        self.assertTrue(search.release(LOCAL, loop.t))
        self.assertFalse(search.start(loop.t))
        self.assertIn("guard-stopped", search.events[-1][1])
        self.assertIs(loop.guard.state, MotorState.STOPPED)
        loop.run_for(5)
        self.assertFalse(moved(loop))

    def test_no_restart_by_itself(self):
        loop, search = started(90, 100, 120)
        run(loop, search, 300)
        self.assertIs(search.state, SearchState.FOUND)
        self.assertFalse(search.start(loop.t))                     # the release was used
        n = len(loop.history)
        run(loop, search, 20)
        loop.run_for(10)
        self.assertFalse(moved(loop, n))


class Override(Base):
    def mid_search(self, seconds=25):
        loop, search = started(90, 100, 120)
        for _ in range(int(seconds / loop.dt)):
            search.update(loop.t)
            loop.step()
        self.assertFalse(search.done)
        return loop, search

    def test_operator_stop_on_the_search(self):
        loop, search = self.mid_search()
        while loop.guard.drive is None:              # wait for a move
            search.update(loop.t)
            loop.step()
        search.stop(loop.t)
        self.assertIsNone(loop.guard.drive)          # in the same period
        self.assertIs(search.state, SearchState.ABORTED)
        self.assertTrue(search.reason.startswith("operator-stop"))
        loop.step()
        self.assertIsNone(loop.sim.powered)
        run(loop, search, 10)
        self.assertStandsStill(loop)
        self.assertInvariants(loop)

    def test_operator_stop_on_the_controller(self):
        loop, search = self.mid_search()
        loop.controller.stop(loop.t)
        search.update(loop.t)
        self.assertIs(search.state, SearchState.ABORTED)
        self.assertTrue(search.reason.startswith("operator-stop"))
        self.assertStandsStill(loop)
        self.assertInvariants(loop)

    def test_manual_target_wins(self):
        loop, search = self.mid_search()
        self.assertTrue(loop.controller.set_target(250, loop.t).ok)    # the operator's target
        n = len(search.events)
        search.update(loop.t)
        self.assertIs(search.state, SearchState.ABORTED)
        self.assertTrue(search.reason.startswith("manual-override"))
        run(loop, search, 5)
        loop.run_until(lambda: loop.controller.state is CtrlState.AT_TARGET, 80)
        self.assertLessEqual(abs(loop.sim.az - 250), 2.0)   # the manual move, not the search
        self.assertEqual(loop.controller.target, 250)
        self.assertEqual(len(search.events), n + 1)          # the search issued nothing more
        self.assertInvariants(loop)

    def test_manual_target_during_measurement(self):
        loop, search = started(90, 100, 120)
        while search.state is not SearchState.MEASURING:
            search.update(loop.t)
            loop.step()
        loop.controller.set_target(200, loop.t)
        search.update(loop.t)
        self.assertIs(search.state, SearchState.ABORTED)
        self.assertTrue(search.reason.startswith("manual-override"))


class GuardFaults(Base):
    def run_into_move(self, loop, search):
        while loop.guard.drive is None:
            search.update(loop.t)
            loop.step()
        for _ in range(5):
            search.update(loop.t)
            loop.step()

    def test_estop(self):
        loop, search = started(90, 100, 120)
        self.run_into_move(loop, search)
        loop.sim.estop_pressed = True
        run(loop, search, 5)
        self.assertIs(search.state, SearchState.ABORTED)
        self.assertTrue(search.reason.startswith(("controller-fault:e-stop", "guard-not-enabled")),
                        search.reason)
        self.assertIs(loop.guard.state, MotorState.LOCKOUT)
        self.assertStandsStill(loop)
        self.assertInvariants(loop)

    def test_limit_switch_inside_the_window(self):
        loop, search = started(90, 100, 120, sim_kw=dict(cw_switch_deg=125))
        run(loop, search, 300)
        self.assertIs(search.state, SearchState.ABORTED)
        self.assertEqual(search.reason.split(":")[:2], ["controller-fault", Fault.LIMIT.value])
        self.assertLess(loop.sim.az, 130)
        self.assertStandsStill(loop)
        self.assertInvariants(loop)

    def test_heartbeat_loss(self):
        loop, search = started(90, 100, 120)
        self.run_into_move(loop, search)
        loop.controller_alive = False            # controller hangs: no heartbeat
        run(loop, search, 5)
        self.assertIs(search.state, SearchState.ABORTED)
        self.assertTrue(search.reason.startswith("guard-not-enabled:stopped"), search.reason)
        self.assertTrue(any("link-lost" in e for _, e in loop.guard.events))
        loop.controller_alive = True
        run(loop, search, 10)
        self.assertStandsStill(loop)             # no restart when the controller returns
        self.assertInvariants(loop)

    def test_sensor_failure(self):
        loop, search = started(90, 100, 120)
        self.run_into_move(loop, search)
        loop.sim.sensor_failed = True
        run(loop, search, 5)
        self.assertIs(search.state, SearchState.ABORTED)
        self.assertTrue(search.reason.startswith(("controller-fault:encoder-lost", "no-position")))
        self.assertStandsStill(loop)

    def test_signal_reading_lost(self):
        loop, search = make(90, 100, 120)
        search.measure = lambda now: None
        search.release(LOCAL, loop.t)
        search.start(loop.t)
        run(loop, search, 60)
        self.assertIs(search.state, SearchState.ABORTED)
        self.assertTrue(search.reason.startswith("no-signal-reading"))
        self.assertStandsStill(loop)


class Limits(Base):
    def test_move_limit(self):
        loop, search = started(90, 100, 120, scfg=SearchConfig(max_moves=3))
        run(loop, search, 300)
        self.assertIs(search.state, SearchState.ABORTED)
        self.assertTrue(search.reason.startswith("move-limit"))
        self.assertEqual(search.moves, 3)
        self.assertStandsStill(loop)
        self.assertInvariants(loop)

    def test_time_limit_stops_mid_move(self):
        loop, search = started(90, 100, 120, scfg=SearchConfig(max_duration_s=20))
        run(loop, search, 300)
        self.assertIs(search.state, SearchState.ABORTED)
        self.assertTrue(search.reason.startswith("time-limit"))
        self.assertLessEqual(search.ended_at - search.started_at, 20 + loop.dt)
        self.assertStandsStill(loop)
        self.assertInvariants(loop)

    def test_bad_configs(self):
        for kw in (dict(window_deg=0), dict(fine_step_deg=15), dict(samples=0), dict(max_moves=0),
                   dict(statistic="max"), dict(window_deg=200), dict(settle_s=-1)):
            with self.assertRaises(ValueError, msg=kw):
                SearchConfig(**kw)
        loop, _ = make(90, 100, 120)
        for bad in (-1, 361, float("nan"), "90", True):
            with self.assertRaises(ValueError):
                RotorSearch(loop.controller, lambda now: 0.0, bad)


if __name__ == "__main__":
    unittest.main()
