import pathlib
import random
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
from borg.guard import (LOCAL, Direction, MotorConfig, MotorGuard, MotorState,  # noqa: E402
                        TxConfig, TxGuard, TxState)

CFG = TxConfig(arm_timeout_s=30, tx_timeout_s=10, link_timeout_s=2)
MCFG = MotorConfig(enable_timeout_s=30, motion_timeout_s=10, link_timeout_s=2, reverse_dead_time_s=1)


def keyed_tx(now=0.0):
    g = TxGuard(CFG, now)
    g.heartbeat(now)
    assert g.authorize(LOCAL, now)
    assert g.request_ptt("net", now)
    return g


def moving_motor(now=0.0, d=Direction.CW, **kw):
    m = MotorGuard(MCFG, now, **kw)
    m.heartbeat(now)
    assert m.enable(LOCAL, now)
    assert m.move(d, "net", now)
    return m


class TxGuardTests(unittest.TestCase):
    def test_boot_default_is_inhibited(self):
        g = TxGuard(CFG)
        self.assertIs(g.state, TxState.INHIBITED)
        self.assertFalse(g.ptt)

    def test_ptt_denied_without_authorization(self):
        g = TxGuard(CFG)
        g.heartbeat(0)
        self.assertFalse(g.request_ptt("net", 0))
        self.assertFalse(g.request_ptt(LOCAL, 0))
        self.assertFalse(g.ptt)

    def test_remote_cannot_authorize(self):
        g = TxGuard(CFG)
        for src in ("net", "mqtt", "api", "Local", ""):
            self.assertFalse(g.authorize(src, 0))
        self.assertIs(g.state, TxState.INHIBITED)

    def test_authorize_arms_but_never_keys(self):
        g = TxGuard(CFG)
        g.heartbeat(0)
        self.assertTrue(g.authorize(LOCAL, 0))
        self.assertIs(g.state, TxState.ARMED)
        self.assertFalse(g.ptt)

    def test_ptt_requires_live_link(self):
        g = TxGuard(CFG)
        self.assertTrue(g.authorize(LOCAL, 0))
        self.assertFalse(g.request_ptt("net", 0))  # never had a heartbeat
        g.heartbeat(0)
        self.assertFalse(g.request_ptt("net", 2.5))  # heartbeat stale

    def test_link_loss_releases_ptt(self):
        g = keyed_tx()
        g.tick(1.9)
        self.assertTrue(g.ptt)
        g.tick(2.1)
        self.assertFalse(g.ptt)
        self.assertIs(g.state, TxState.INHIBITED)
        self.assertFalse(g.request_ptt("net", 2.2))  # re-authorization needed

    def test_tx_timeout_latches_lockout(self):
        g = keyed_tx()
        for t in range(1, 10):
            g.heartbeat(t)
        self.assertTrue(g.ptt)
        g.heartbeat(10)
        self.assertFalse(g.ptt)
        self.assertIs(g.state, TxState.LOCKOUT)
        self.assertFalse(g.authorize(LOCAL, 11))
        self.assertFalse(g.local_clear_lockout("net", 11))
        self.assertTrue(g.local_clear_lockout(LOCAL, 11))
        self.assertIs(g.state, TxState.INHIBITED)

    def test_tx_timeout_without_lockout(self):
        g = TxGuard(TxConfig(tx_timeout_s=5, lockout_on_tx_timeout=False))
        g.heartbeat(0); g.authorize(LOCAL, 0); g.request_ptt("net", 0)
        g.heartbeat(1); g.heartbeat(2); g.heartbeat(3); g.heartbeat(4); g.heartbeat(5)
        self.assertIs(g.state, TxState.INHIBITED)

    def test_arm_timeout(self):
        g = TxGuard(CFG)
        g.authorize(LOCAL, 0)
        g.tick(29.9)
        self.assertIs(g.state, TxState.ARMED)
        g.tick(30)
        self.assertIs(g.state, TxState.INHIBITED)

    def test_hw_inhibit_wins(self):
        g = keyed_tx()
        g.set_hw_inhibit(True, 0.5)
        self.assertFalse(g.ptt)
        self.assertFalse(g.authorize(LOCAL, 0.6))
        g.set_hw_inhibit(False, 0.7)
        self.assertFalse(g.ptt)  # clearing inhibit never re-keys

    def test_reset_releases(self):
        g = keyed_tx()
        g.reset(1)
        self.assertFalse(g.ptt)
        self.assertIs(g.state, TxState.INHIBITED)

    def test_clock_going_backwards_fails_safe(self):
        g = keyed_tx(now=100)
        g.tick(50)
        self.assertFalse(g.ptt)

    def test_release_returns_to_armed(self):
        g = keyed_tx()
        g.release_ptt(1)
        self.assertIs(g.state, TxState.ARMED)
        self.assertFalse(g.ptt)

    def test_invalid_config(self):
        with self.assertRaises(ValueError):
            TxConfig(tx_timeout_s=0)


class MotorGuardTests(unittest.TestCase):
    def test_boot_default_stopped(self):
        m = MotorGuard(MCFG)
        self.assertIs(m.state, MotorState.STOPPED)
        self.assertIsNone(m.drive)

    def test_move_requires_local_enable_and_link(self):
        m = MotorGuard(MCFG)
        m.heartbeat(0)
        self.assertFalse(m.move("cw", "net", 0))
        self.assertFalse(m.enable("net", 0))
        self.assertTrue(m.enable(LOCAL, 0))
        self.assertFalse(m.move("cw", "net", 5))  # link stale
        m.heartbeat(5)
        self.assertTrue(m.move("cw", "net", 5))
        self.assertIs(m.drive, Direction.CW)

    def test_link_loss_stops(self):
        m = moving_motor()
        m.tick(2.1)
        self.assertIsNone(m.drive)
        self.assertIs(m.state, MotorState.STOPPED)

    def test_limit_switch_stops_and_blocks_direction(self):
        m = moving_motor()
        m.set_limit(Direction.CW, True, 0.5)
        self.assertIsNone(m.drive)
        self.assertFalse(m.move("cw", "net", 0.6))
        self.assertTrue(m.move("ccw", "net", 1.6))  # after dead time, away from limit

    def test_reverse_requires_stop_and_dead_time(self):
        m = moving_motor()
        self.assertFalse(m.move("ccw", "net", 0.5))
        self.assertIsNone(m.drive)
        self.assertFalse(m.move("ccw", "net", 1.0))
        m.heartbeat(1.6)
        self.assertTrue(m.move("ccw", "net", 1.6))

    def test_never_both_directions(self):
        m = moving_motor()
        m.move("ccw", "net", 0.1)
        self.assertNotEqual(m.drive, Direction.CCW)

    def test_motion_timeout(self):
        m = moving_motor()
        for t in range(1, 10):
            m.heartbeat(t)
        self.assertIsNotNone(m.drive)
        m.heartbeat(10)
        self.assertIsNone(m.drive)
        self.assertIs(m.state, MotorState.STOPPED)

    def test_estop_latches_until_local_clear(self):
        m = moving_motor()
        m.emergency_stop(0.5)
        self.assertIsNone(m.drive)
        self.assertFalse(m.enable(LOCAL, 1))
        self.assertFalse(m.local_clear_lockout("net", 1))
        self.assertTrue(m.local_clear_lockout(LOCAL, 1))
        self.assertIs(m.state, MotorState.STOPPED)

    def test_tx_interlock(self):
        tx = TxGuard(CFG)
        m = moving_motor(tx_guard=tx)
        tx.heartbeat(0.1); tx.authorize(LOCAL, 0.1); tx.request_ptt("net", 0.1)
        m.tick(0.2)
        self.assertIsNone(m.drive)
        self.assertFalse(m.move("cw", "net", 0.3))
        tx.release_ptt(0.4)
        self.assertTrue(m.move("cw", "net", 0.5))


class PropertyTests(unittest.TestCase):
    """Random input sequences: safety invariants must hold after every step."""

    def test_tx_invariants(self):
        rng = random.Random(20261226)
        for _ in range(300):
            g, t, local_auth, last_hb = TxGuard(CFG), 0.0, None, None
            for _ in range(60):
                t += rng.choice([0.0, 0.1, 0.5, 1.0, 3.0, 12.0])
                op = rng.choice(["hb", "auth_l", "auth_r", "ptt", "rel", "tick", "inh", "uninh", "reset"])
                if op == "hb": g.heartbeat(t); last_hb = t
                elif op == "auth_l":
                    if g.authorize(LOCAL, t): local_auth = t
                elif op == "auth_r": self.assertFalse(g.authorize("net", t))
                elif op == "ptt": g.request_ptt("net", t)
                elif op == "rel": g.release_ptt(t)
                elif op == "tick": g.tick(t)
                elif op == "inh": g.set_hw_inhibit(True, t)
                elif op == "uninh": g.set_hw_inhibit(False, t)
                elif op == "reset": g.reset(t); local_auth = last_hb = None
                if g.ptt:
                    self.assertFalse(g.hw_inhibit)
                    self.assertIsNotNone(local_auth)
                    self.assertLess(t - local_auth, CFG.arm_timeout_s)
                    self.assertLessEqual(t - last_hb, CFG.link_timeout_s)
                    self.assertLess(t - g.keyed_at, CFG.tx_timeout_s)

    def test_motor_invariants(self):
        rng = random.Random(4711)
        for _ in range(300):
            m, t, last_hb = MotorGuard(MCFG), 0.0, None
            for _ in range(60):
                t += rng.choice([0.0, 0.2, 0.5, 1.0, 3.0, 12.0])
                op = rng.choice(["hb", "en", "en_r", "cw", "ccw", "stop", "tick", "lim", "estop", "clr"])
                if op == "hb": m.heartbeat(t); last_hb = t
                elif op == "en": m.enable(LOCAL, t)
                elif op == "en_r": self.assertFalse(m.enable("net", t))
                elif op in ("cw", "ccw"): m.move(op, "net", t)
                elif op == "stop": m.stop(t)
                elif op == "tick": m.tick(t)
                elif op == "lim": m.set_limit(rng.choice(list(Direction)), rng.random() < 0.5, t)
                elif op == "estop": m.emergency_stop(t)
                elif op == "clr": m.local_clear_lockout(LOCAL, t)
                if m.drive is not None:
                    self.assertFalse(m.estop)
                    self.assertFalse(m.limits[m.drive])
                    self.assertLessEqual(t - last_hb, MCFG.link_timeout_s)
                    self.assertLess(t - m.moving_since, MCFG.motion_timeout_s)


if __name__ == "__main__":
    unittest.main()
