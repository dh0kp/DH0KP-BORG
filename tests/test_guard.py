# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
import pathlib
import random
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
from borg.guard import (LOCAL, Direction, MotorConfig, MotorGuard, MotorState,  # noqa: E402
                        TxConfig, TxGuard, TxState, couple)

CFG = TxConfig(arm_timeout_s=30, tx_timeout_s=10, link_timeout_s=2)
MCFG = MotorConfig(enable_timeout_s=30, motion_timeout_s=10, link_timeout_s=2, reverse_dead_time_s=1)


def ready_tx(now=0.0, **kw):
    g = TxGuard(CFG, now, **kw)
    g.set_hw_inhibit(False, now)
    g.heartbeat(now)
    return g


def keyed_tx(now=0.0, **kw):
    g = ready_tx(now, **kw)
    assert g.authorize(LOCAL, now)
    assert g.request_ptt("net", now)
    return g


def read_motor_inputs(m, now):
    m.set_estop(False, now)
    m.set_limit("cw", False, now)
    m.set_limit("ccw", False, now)


def ready_motor(now=0.0, **kw):
    m = MotorGuard(MCFG, now, **kw)
    read_motor_inputs(m, now)
    m.heartbeat(now)
    return m


def moving_motor(now=0.0, d=Direction.CW, **kw):
    m = ready_motor(now, **kw)
    assert m.enable(LOCAL, now)
    now += MCFG.reverse_dead_time_s  # dead time after boot
    m.heartbeat(now)
    assert m.move(d, "net", now)
    return m


class TxGuardTests(unittest.TestCase):
    def test_boot_default_is_inhibited(self):
        g = TxGuard(CFG)
        self.assertIs(g.state, TxState.INHIBITED)
        self.assertFalse(g.ptt)
        self.assertTrue(g.hw_inhibit)  # unknown counts as active

    def test_inhibit_unknown_until_read(self):
        g = TxGuard(CFG)
        g.heartbeat(0)
        self.assertFalse(g.authorize(LOCAL, 0))
        g.set_hw_inhibit(False, 0)
        self.assertTrue(g.authorize(LOCAL, 0))

    def test_ptt_denied_without_authorization(self):
        g = ready_tx()
        self.assertFalse(g.request_ptt("net", 0))
        self.assertFalse(g.request_ptt(LOCAL, 0))
        self.assertFalse(g.ptt)

    def test_remote_cannot_authorize(self):
        g = ready_tx()
        for src in ("net", "mqtt", "api", "Local", ""):
            self.assertFalse(g.authorize(src, 0))
        self.assertIs(g.state, TxState.INHIBITED)

    def test_authorize_arms_but_never_keys(self):
        g = ready_tx()
        self.assertTrue(g.authorize(LOCAL, 0))
        self.assertIs(g.state, TxState.ARMED)
        self.assertFalse(g.ptt)

    def test_ptt_requires_live_link(self):
        g = TxGuard(CFG)
        g.set_hw_inhibit(False, 0)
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
        g.set_hw_inhibit(False, 0); g.heartbeat(0); g.authorize(LOCAL, 0); g.request_ptt("net", 0)
        for t in range(1, 6):
            g.heartbeat(t)
        self.assertIs(g.state, TxState.INHIBITED)

    def test_arm_timeout_and_revoke_drop_keyed(self):
        g = ready_tx()
        g.authorize(LOCAL, 0)
        g.tick(29.9)
        self.assertIs(g.state, TxState.ARMED)
        g.tick(30)
        self.assertIs(g.state, TxState.INHIBITED)
        g = keyed_tx()
        g.revoke(0.5)
        self.assertFalse(g.ptt)
        self.assertIs(g.state, TxState.INHIBITED)

    def test_hw_inhibit_wins(self):
        g = keyed_tx()
        g.set_hw_inhibit(True, 0.5)
        self.assertFalse(g.ptt)
        self.assertFalse(g.authorize(LOCAL, 0.6))
        g.set_hw_inhibit(False, 0.7)
        self.assertFalse(g.ptt)  # clearing inhibit never re-keys

    def test_reset_releases_and_forgets_inhibit_level(self):
        g = keyed_tx()
        g.set_hw_inhibit(True, 1)
        g.reset(2)
        g.heartbeat(2)
        self.assertFalse(g.ptt)
        self.assertFalse(g.authorize(LOCAL, 2))  # inhibit still assumed active
        self.assertFalse(g.request_ptt("net", 2))

    def test_lockout_survives_reset(self):
        g = keyed_tx()
        for t in range(1, 11):
            g.heartbeat(t)
        self.assertIs(g.state, TxState.LOCKOUT)
        g.reset(12)
        self.assertIs(g.state, TxState.LOCKOUT)
        g.set_hw_inhibit(False, 12)
        self.assertFalse(g.authorize(LOCAL, 12))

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
        with self.assertRaises(ValueError):
            MotorConfig(reverse_dead_time_s=-1)


class MotorGuardTests(unittest.TestCase):
    def test_boot_default_stopped_and_inputs_unknown(self):
        m = MotorGuard(MCFG)
        self.assertIs(m.state, MotorState.STOPPED)
        self.assertIsNone(m.drive)
        self.assertTrue(m.estop)
        self.assertTrue(all(m.limits.values()))
        m.heartbeat(0)
        self.assertFalse(m.enable(LOCAL, 0))  # e-stop not yet read

    def test_move_requires_local_enable_link_and_boot_dead_time(self):
        m = ready_motor()
        self.assertFalse(m.move("cw", "net", 0))
        self.assertFalse(m.enable("net", 0))
        self.assertTrue(m.enable(LOCAL, 0))
        self.assertFalse(m.move("cw", "net", 0.5))  # dead time after boot
        self.assertFalse(m.move("cw", "net", 5))  # link stale
        m.heartbeat(5)
        self.assertTrue(m.move("cw", "net", 5))
        self.assertIs(m.drive, Direction.CW)

    def test_limits_unknown_after_reset(self):
        m = moving_motor()
        m.reset(2)
        m.set_estop(False, 2)
        m.heartbeat(5)
        self.assertTrue(m.enable(LOCAL, 5))
        self.assertFalse(m.move("cw", "net", 5))  # limit level not yet read
        m.set_limit("cw", False, 5)
        self.assertTrue(m.move("cw", "net", 5))

    def test_link_loss_stops(self):
        m = moving_motor()
        m.tick(1 + 2.1)
        self.assertIsNone(m.drive)
        self.assertIs(m.state, MotorState.STOPPED)

    def test_limit_switch_stops_and_blocks_direction(self):
        m = moving_motor()
        m.set_limit(Direction.CW, True, 1.5)
        self.assertIsNone(m.drive)
        self.assertFalse(m.move("cw", "net", 1.6))
        self.assertTrue(m.move("ccw", "net", 2.6))  # after dead time, away from limit

    def test_reverse_requires_stop_and_dead_time(self):
        m = moving_motor()
        self.assertFalse(m.move("ccw", "net", 1.5))
        self.assertIsNone(m.drive)
        self.assertFalse(m.move("ccw", "net", 2.0))
        m.heartbeat(2.6)
        self.assertTrue(m.move("ccw", "net", 2.6))

    def test_never_both_directions(self):
        m = moving_motor()
        m.move("ccw", "net", 1.1)
        self.assertNotEqual(m.drive, Direction.CCW)

    def test_motion_timeout(self):
        m = moving_motor()
        for t in range(2, 11):
            m.heartbeat(t)
        self.assertIsNotNone(m.drive)
        m.heartbeat(11)
        self.assertIsNone(m.drive)
        self.assertIs(m.state, MotorState.STOPPED)

    def test_estop_latches_until_released_and_locally_cleared(self):
        m = moving_motor()
        m.set_estop(True, 1.5)
        self.assertIsNone(m.drive)
        self.assertFalse(m.local_clear_lockout(LOCAL, 2))  # still pressed
        m.set_estop(False, 2.5)
        self.assertIs(m.state, MotorState.LOCKOUT)  # release alone does not clear
        self.assertFalse(m.enable(LOCAL, 3))
        self.assertFalse(m.local_clear_lockout("net", 3))
        self.assertTrue(m.local_clear_lockout(LOCAL, 3))
        self.assertIs(m.state, MotorState.STOPPED)

    def test_software_estop_and_lockout_survives_reset(self):
        m = moving_motor()
        m.emergency_stop(1.5)
        self.assertIs(m.state, MotorState.LOCKOUT)
        m.reset(2)
        read_motor_inputs(m, 2)
        self.assertIs(m.state, MotorState.LOCKOUT)
        self.assertFalse(m.enable(LOCAL, 2))

    def test_mutual_interlock_is_immediate(self):
        tx, m = ready_tx(), moving_motor()
        couple(tx, m)
        tx.authorize(LOCAL, 1.2); tx.heartbeat(1.2)
        self.assertFalse(tx.request_ptt("net", 1.2))  # motor moving -> no keying
        m.stop(1.3)
        self.assertTrue(tx.request_ptt("net", 1.3))
        self.assertIsNone(m.drive)
        m.heartbeat(1.4)
        self.assertFalse(m.move("cw", "net", 1.4))  # keyed -> no motion
        tx.release_ptt(1.5)
        self.assertTrue(m.move("cw", "net", 1.5))

    def test_interlock_output_reads_off_without_tick(self):
        flag = {"on": False}
        m = moving_motor(interlock=lambda: flag["on"])
        flag["on"] = True
        self.assertIsNone(m.drive)  # no tick needed
        flag["on"] = False
        g = keyed_tx(interlock=lambda: flag["on"])
        self.assertTrue(g.ptt)
        flag["on"] = True
        self.assertFalse(g.ptt)


class LateHeartbeatTests(unittest.TestCase):
    """Review #27: a heartbeat arriving after the link timeout must not hide the loss."""

    def test_tx_late_heartbeat_releases(self):
        g = keyed_tx()
        g.heartbeat(3.0)  # no tick in between, link timeout 2 s
        self.assertFalse(g.ptt)
        self.assertIs(g.state, TxState.INHIBITED)
        self.assertFalse(g.request_ptt("net", 3.0))  # re-authorization needed

    def test_motor_late_heartbeat_stops(self):
        m = moving_motor()  # moving since t=1, last heartbeat t=1
        m.heartbeat(3.5)
        self.assertIsNone(m.drive)
        self.assertIs(m.state, MotorState.STOPPED)

    def test_timely_heartbeat_keeps_link(self):
        g = keyed_tx()
        g.heartbeat(1.9)
        g.heartbeat(3.8)
        self.assertTrue(g.ptt)

    def test_couple_keeps_existing_interlocks(self):
        flag = {"on": False}
        tx = ready_tx(interlock=lambda: flag["on"])
        m = ready_motor()
        couple(tx, m)
        tx.authorize(LOCAL, 0)
        flag["on"] = True
        self.assertFalse(tx.request_ptt("net", 0))
        flag["on"] = False
        self.assertTrue(tx.request_ptt("net", 0))


class PropertyTests(unittest.TestCase):
    """Random sequences. The physical world is modelled separately from what the
    guard was told; resets make the guard forget. Safety must hold after every step."""

    def test_tx_invariants(self):
        rng = random.Random(20261226)
        for _ in range(300):
            g, t = TxGuard(CFG), 0.0
            phys_inhibit = rng.random() < 0.5
            local_auth = last_hb = None
            for _ in range(80):
                t += rng.choice([0.0, 0.1, 0.5, 1.0, 3.0, 12.0])
                op = rng.choice(["hb", "auth_l", "auth_r", "ptt", "rel", "tick", "flip", "read",
                                 "reset", "clr", "revoke"])
                if op == "hb":
                    link_was_lost = last_hb is None or t - last_hb > CFG.link_timeout_s
                    g.heartbeat(t)
                    if link_was_lost:
                        self.assertFalse(g.ptt)  # a late heartbeat never revives keying
                    last_hb = t
                elif op == "auth_l":
                    if g.authorize(LOCAL, t): local_auth = t
                elif op == "auth_r": self.assertFalse(g.authorize("net", t))
                elif op == "ptt": g.request_ptt("net", t)
                elif op == "rel": g.release_ptt(t)
                elif op == "tick": g.tick(t)
                elif op == "flip":  # physical change, reported immediately
                    phys_inhibit = not phys_inhibit; g.set_hw_inhibit(phys_inhibit, t)
                elif op == "read": g.set_hw_inhibit(phys_inhibit, t)
                elif op == "reset": g.reset(t); local_auth = last_hb = None
                elif op == "clr": g.local_clear_lockout(LOCAL, t)
                elif op == "revoke": g.revoke(t)
                if g.ptt:
                    self.assertFalse(phys_inhibit)
                    self.assertIsNotNone(local_auth)
                    self.assertLess(t - local_auth, CFG.arm_timeout_s)
                    self.assertLessEqual(t - last_hb, CFG.link_timeout_s)
                    self.assertLess(t - g.keyed_at, CFG.tx_timeout_s)

    def test_motor_invariants(self):
        rng = random.Random(4711)
        for _ in range(300):
            m, t = MotorGuard(MCFG), 0.0
            phys = {"estop": rng.random() < 0.3, "cw": rng.random() < 0.3, "ccw": rng.random() < 0.3}
            last_hb = None
            reset_at = 0.0
            for _ in range(80):
                t += rng.choice([0.0, 0.2, 0.5, 1.0, 3.0, 12.0])
                op = rng.choice(["hb", "en", "en_r", "cw", "ccw", "stop", "tick", "flip", "read",
                                 "reset", "clr", "swstop"])
                if op == "hb":
                    link_was_lost = last_hb is None or t - last_hb > MCFG.link_timeout_s
                    m.heartbeat(t)
                    if link_was_lost:
                        self.assertIsNone(m.drive)
                    last_hb = t
                elif op == "en": m.enable(LOCAL, t)
                elif op == "en_r": self.assertFalse(m.enable("net", t))
                elif op in ("cw", "ccw"): m.move(op, "net", t)
                elif op == "stop": m.stop(t)
                elif op == "tick": m.tick(t)
                elif op == "flip":
                    k = rng.choice(list(phys)); phys[k] = not phys[k]
                    if k == "estop": m.set_estop(phys[k], t)
                    else: m.set_limit(k, phys[k], t)
                elif op == "read":
                    m.set_estop(phys["estop"], t)
                    m.set_limit("cw", phys["cw"], t); m.set_limit("ccw", phys["ccw"], t)
                elif op == "reset": m.reset(t); last_hb = None; reset_at = t
                elif op == "clr": m.local_clear_lockout(LOCAL, t)
                elif op == "swstop": m.emergency_stop(t)
                d = m.drive
                if d is not None:
                    self.assertFalse(phys["estop"])
                    self.assertFalse(phys[d.value])
                    self.assertLessEqual(t - last_hb, MCFG.link_timeout_s)
                    self.assertLess(t - m.moving_since, MCFG.motion_timeout_s)
                    self.assertGreaterEqual(m.moving_since - reset_at, MCFG.reverse_dead_time_s)

    def test_coupled_never_both_active(self):
        rng = random.Random(99)
        for _ in range(200):
            tx, m, t = TxGuard(CFG), MotorGuard(MCFG), 0.0
            couple(tx, m)
            tx.set_hw_inhibit(False, 0); read_motor_inputs(m, 0)
            for _ in range(60):
                t += rng.choice([0.0, 0.3, 1.0, 2.5])
                op = rng.choice(["hb", "auth", "ptt", "rel", "en", "cw", "ccw", "stop",
                                 "inh", "uninh", "estop", "unestop", "reset_tx", "reset_m", "read"])
                if op == "hb": tx.heartbeat(t); m.heartbeat(t)
                elif op == "auth": tx.authorize(LOCAL, t)
                elif op == "ptt": tx.request_ptt("net", t)
                elif op == "rel": tx.release_ptt(t)
                elif op == "en": m.enable(LOCAL, t)
                elif op in ("cw", "ccw"): m.move(op, "net", t)
                elif op == "stop": m.stop(t)
                elif op == "inh": tx.set_hw_inhibit(True, t)
                elif op == "uninh": tx.set_hw_inhibit(False, t)
                elif op == "estop": m.set_estop(True, t)
                elif op == "unestop": m.set_estop(False, t); m.local_clear_lockout(LOCAL, t)
                elif op == "reset_tx": tx.reset(t)
                elif op == "reset_m": m.reset(t)
                elif op == "read": tx.set_hw_inhibit(False, t); read_motor_inputs(m, t)
                self.assertFalse(tx.ptt and m.drive is not None)


if __name__ == "__main__":
    unittest.main()
