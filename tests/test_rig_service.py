# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""RigCommandService: envelope-gated rigctld adapter (#46, #1). Fake rigctld only."""
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))
from borg.adapters.hamlib import RigctldClient  # noqa: E402
from borg.adapters.rig_service import RigCommandService  # noqa: E402
from borg.identity import envelope as ev  # noqa: E402
from borg.identity.lease import LeaseManager  # noqa: E402
from fake_rigctld import FakeDaemon  # noqa: E402

A, B, RES = "u-station-op", "u-trainee-1", "radio:r1"


class Clock:
    def __init__(self, t=100.0):
        self.t = t

    def __call__(self):
        return self.t


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.fake = FakeDaemon().__enter__()
        self.addCleanup(self.fake.__exit__)
        self.clock = Clock()
        self.lm = LeaseManager()
        self.lease = self.lm.acquire(A, RES, "control", self.clock.t, 60)
        self.seq = 0

    def svc(self, allow_tune=False):
        c = RigctldClient("127.0.0.1", self.fake.port, timeout=1.0, allow_tune=allow_tune)
        self.addCleanup(c.close)
        return RigCommandService(c, self.lm, RES, clock=self.clock)

    def env(self, op, who=A, token=None, resource=RES, **args):
        self.seq += 1
        return ev.make(who, resource, token or self.lease.token, op, self.clock.t, self.seq,
                       args=args)

    def test_reads_with_valid_envelope(self):
        s = self.svc()
        self.assertEqual(s.handle(self.env("get_freq")), {"ok": True, "result": 145000000})
        self.assertEqual(s.handle(self.env("get_mode"))["result"],
                         {"mode": "FM", "passband_hz": 15000})
        self.assertEqual(s.handle(self.env("get_ptt"))["result"], False)

    def test_tune_refused_without_allow_tune_and_rig_untouched(self):
        s = self.svc()
        self.assertEqual(s.allowed_ops, frozenset({"get_freq", "get_mode", "get_ptt"}))
        r = s.handle(self.env("set_freq", hz=144800000))
        self.assertFalse(r["ok"])
        self.assertIn("not offered", r["reason"])  # refused by the service, before the client
        self.assertEqual(self.fake.freq, 145000000)
        self.assertFalse(any(x.startswith(("F", "+F", "\\set_freq")) for x in self.fake.received))

    def test_tune_with_allow_tune(self):
        s = self.svc(allow_tune=True)
        self.assertTrue(s.handle(self.env("set_freq", hz=144800000))["ok"])
        self.assertEqual(self.fake.freq, 144800000)
        self.assertFalse(s.handle(self.env("set_freq", hz=-1))["ok"])

    def test_ptt_and_keying_never_reach_rig(self):
        s = self.svc(allow_tune=True)
        for op in ("ptt", "set_ptt", "send_morse", "send_cw", "transmit", "tune"):
            with self.subTest(op=op):
                self.assertFalse(s.handle(self.env(op))["ok"])
        self.assertEqual(self.fake.ptt, 0)
        self.assertFalse(any("T" == x.split()[0].lstrip("+\\") or "ptt" in x.lower()
                             for x in self.fake.received if x.split()))

    def test_stale_token_and_foreign_principal_refused(self):
        s = self.svc()
        old = self.env("get_freq")
        self.lm.takeover(B, RES, self.clock.t, 60, stop_confirmed=lambda: True)
        self.assertFalse(s.handle(old)["ok"])
        self.assertFalse(s.handle(self.env("get_freq", who=A))["ok"])
        new = self.lm.current(RES, self.clock.t)
        self.assertTrue(s.handle(self.env("get_freq", who=B, token=new.token))["ok"])

    def test_replay_refused(self):
        s = self.svc()
        e = self.env("get_freq")
        self.assertTrue(s.handle(e)["ok"])
        self.assertFalse(s.handle(e)["ok"])

    def test_other_resource_refused(self):
        s = self.svc()
        other = self.lm.acquire(A, "radio:r2", "control", self.clock.t, 60)
        r = s.handle(self.env("get_freq", token=other.token, resource="radio:r2"))
        self.assertFalse(r["ok"])
        self.assertIn("another resource", r["reason"])
        # the refused foreign envelope did not use up a seq on this service
        self.assertEqual(s.replay._last, {})

    def test_journal_is_bounded(self):
        c = RigctldClient("127.0.0.1", self.fake.port)
        self.addCleanup(c.close)
        s = RigCommandService(c, self.lm, RES, clock=self.clock, journal_max=3)
        for _ in range(5):
            s.handle(None)
        self.assertEqual(len(s.journal), 3)

    def test_stop_always_accepted_without_lease(self):
        s = self.svc()
        self.lm.release(self.lease, self.clock.t)
        r = s.handle(ev.make(B, RES, 999, "stop", self.clock.t, 1))
        self.assertTrue(r["ok"])
        self.assertEqual(self.fake.received, [])

    def test_malformed_and_journal(self):
        s = self.svc()
        self.assertFalse(s.handle({"op": "get_freq"})["ok"])
        self.assertFalse(s.handle(None)["ok"])
        s.handle(self.env("get_freq"))
        self.assertEqual([j[3] for j in s.journal], ["refused", "refused", "ok"])
        self.assertEqual(s.journal.maxlen, 1000)

    def test_constructor_checks(self):
        c = RigctldClient("127.0.0.1", self.fake.port)
        self.addCleanup(c.close)
        with self.assertRaises(ValueError):
            RigCommandService(c, self.lm, "rotor:x")
        with self.assertRaises(TypeError):
            RigCommandService(object(), self.lm, RES)

class TrainingIdentityTests(unittest.TestCase):
    """#51: check_identity() on the rig command path. Synthetic Q0TEST data, fake rigctld."""

    def setUp(self):
        import datetime as dt
        from borg.identity import (AssignmentCheck, CallsignAssignment, IdentityStore,
                                   LicenceClass, LicenceRecord, Role, TrainingAuthorization, User)
        from borg.identity import session as S
        self.S = S
        self.fake = FakeDaemon().__enter__()
        self.addCleanup(self.fake.__exit__)
        # Wall clock on 2027-03-01 UTC: leases, sessions and the UTC date share this clock.
        self.clock = Clock(dt.datetime(2027, 3, 1, 12, tzinfo=dt.timezone.utc).timestamp())
        st = IdentityStore()
        st.add_user(User(A, {Role.LICENSED_OPERATOR, Role.INSTRUCTOR}))
        st.add_user(User(B, {Role.TRAINEE}))
        st.set_licence(LicenceRecord(A, LicenceClass.A, dt.date(2020, 1, 1), None, True))
        st.set_training(TrainingAuthorization(A, dt.date(2020, 1, 1), None, True))
        st.add_callsign(CallsignAssignment("Q0TEST", "personal", A, dt.date(2020, 1, 1), None, True))
        plan = S.ClassPlan({LicenceClass.A: {"bands": {"test-vhf"},
                                             "emissions": {"voice", "cw", "digital"}}})
        self.session = S.start(st, instructor_id=A, trainee_id=B, callsign="Q0TEST",
                               scope=S.Scope("test-vhf", "voice"),
                               presence=S.Presence.LOCAL_CONFIRMED, plan=plan, now=self.clock.t,
                               day=dt.date(2027, 3, 1), config=S.SessionConfig(10.0, 600.0))
        self.check = AssignmentCheck(st)
        self.check.add_session(self.session)
        self.lm = LeaseManager()
        self.seq = 0
        c = RigctldClient("127.0.0.1", self.fake.port, timeout=1.0, allow_tune=True)
        self.addCleanup(c.close)
        self.svc = RigCommandService(c, self.lm, RES, clock=self.clock,
                                     sessions=self.check.sessions)

    def env(self, op, who, lease, session_id=None, **args):
        self.seq += 1
        return ev.make(who, RES, lease.token, op, self.clock.t, self.seq,
                       session_id=session_id, args=args)

    def trainee_lease(self):
        return self.lm.acquire(B, RES, "control", self.clock.t, 60)

    def assert_rig_untouched(self):
        self.assertEqual(self.fake.received, [])
        self.assertEqual(self.fake.ptt, 0)
        self.assertEqual(self.fake.freq, 145000000)

    def test_trainee_without_suffix_refused_rig_untouched(self):
        lease = self.trainee_lease()
        sid = self.session.session_id
        for env in (self.env("set_freq", B, lease, hz=144800000),                    # no session
                    self.env("set_freq", B, lease, sid, hz=144800000),               # no identity
                    self.env("set_freq", B, lease, sid, identity="Q0TEST", hz=144800000),
                    self.env("get_freq", B, lease, identity="Q0TEST/Trainee")):      # no session_id
            with self.subTest(env=env):
                r = self.svc.handle(env)
                self.assertFalse(r["ok"])
                self.assertIn("identity", r["reason"])
        self.assert_rig_untouched()
        self.assertEqual({j[3] for j in self.svc.journal}, {"refused"})

    def test_right_suffix_passes(self):
        lease = self.trainee_lease()
        r = self.svc.handle(self.env("set_freq", B, lease, self.session.session_id,
                                     identity="Q0TEST/Trainee", emission="voice", hz=144800000))
        self.assertTrue(r["ok"], r)
        self.assertEqual(self.fake.freq, 144800000)
        r = self.svc.handle(self.env("get_freq", B, lease, self.session.session_id,
                                     identity="Q0TEST/Trainee"))       # emission from the scope
        self.assertEqual(r, {"ok": True, "result": 144800000})

    def test_wrong_suffix_variants_refused(self):
        lease = self.trainee_lease()
        sid = self.session.session_id
        for bad, emission in (("Q0TEST/TR", "voice"), ("Q0TEST/T", "voice"),
                              ("Q0TEST/trainee", "voice"), ("q0test/Trainee", "voice"),
                              ("Q0TEST/Trainee ", "voice"), ("Q0TEST/Trainee\n", "voice"),
                              (" Q0TEST/Trainee", "voice"), ("Q1TEST/Trainee", "voice"),
                              ("Q0TEST/T", "cw"), ("Q0TEST/Trainee", "Voice")):
            with self.subTest(identity=bad, emission=emission):
                r = self.svc.handle(self.env("set_freq", B, lease, sid, identity=bad,
                                             emission=emission, hz=144800000))
                self.assertFalse(r["ok"])
                self.assertIn("refused", r["reason"])
        for bad in (None, 7, ["Q0TEST/Trainee"]):
            with self.subTest(identity=bad):
                self.assertFalse(self.svc.handle(self.env("get_freq", B, lease, sid,
                                                          identity=bad))["ok"])
        self.assert_rig_untouched()
        self.assertEqual(self.session.state, self.S.SessionState.ACTIVE)  # refusal does not lock

    def test_foreign_or_unknown_session_refused(self):
        lease = self.trainee_lease()
        self.assertFalse(self.svc.handle(self.env("get_freq", B, lease, "s-unknown",
                                                  identity="Q0TEST/Trainee"))["ok"])
        self.lm.release(lease, self.clock.t)
        own = self.lm.acquire(A, RES, "control", self.clock.t, 60)
        r = self.svc.handle(self.env("get_freq", A, own, self.session.session_id,
                                     identity="Q0TEST/Trainee"))
        self.assertFalse(r["ok"])
        self.assertIn("not the trainee", r["reason"])
        self.assert_rig_untouched()

    def test_holder_own_command_unaffected(self):
        own = self.lm.acquire(A, RES, "control", self.clock.t, 60)
        self.assertEqual(self.svc.handle(self.env("get_freq", A, own)),
                         {"ok": True, "result": 145000000})
        self.assertTrue(self.svc.handle(self.env("set_freq", A, own, hz=144800000))["ok"])
        self.assertEqual(self.fake.freq, 144800000)
        self.session.stop(A, self.clock.t)                   # unaffected by the session state too
        self.assertTrue(self.svc.handle(self.env("get_freq", A, own))["ok"])

    def test_identity_without_session_refused(self):
        own = self.lm.acquire(A, RES, "control", self.clock.t, 60)
        r = self.svc.handle(self.env("get_freq", A, own, identity="Q0TEST"))
        self.assertFalse(r["ok"])
        self.assertIn("session_id", r["reason"])
        self.assertEqual(self.fake.received, [])

    def test_expired_or_locked_session_refused(self):
        lease = self.trainee_lease()
        sid = self.session.session_id
        self.clock.t += 5
        self.session.heartbeat(A, self.clock.t)
        self.assertTrue(self.svc.handle(self.env("get_freq", B, lease, sid,
                                                 identity="Q0TEST/Trainee"))["ok"])
        self.clock.t += 11                                   # instructor heartbeat timeout
        r = self.svc.handle(self.env("get_freq", B, self.lm.renew(lease, self.clock.t, 60), sid,
                                     identity="Q0TEST/Trainee"))
        self.assertFalse(r["ok"])
        self.assertIn("locked", r["reason"])
        self.assertEqual(self.session.state, self.S.SessionState.LOCKED)
        # without session_id or identity the trainee stays refused
        self.assertFalse(self.svc.handle(self.env("get_freq", B, lease))["ok"])
        self.assertEqual(len(self.fake.received), 1)         # only the one accepted read

    def test_max_duration_expiry_refused(self):
        lease = self.trainee_lease()
        for _ in range(61):                                  # heartbeats up to 610 s > 600 s
            self.clock.t += 10
            self.session.heartbeat(A, self.clock.t)
        lease = self.lm.acquire(B, RES, "control", self.clock.t, 60)
        r = self.svc.handle(self.env("get_freq", B, lease, self.session.session_id,
                                     identity="Q0TEST/Trainee"))
        self.assertFalse(r["ok"])
        self.assertIn("expired", r["reason"])
        self.assert_rig_untouched()

    def test_no_lookup_or_failing_lookup_denies(self):
        c = RigctldClient("127.0.0.1", self.fake.port, timeout=1.0)
        self.addCleanup(c.close)
        lease = self.trainee_lease()

        def broken():
            raise RuntimeError("lookup down")
        for sessions in (None, broken):
            with self.subTest(sessions=sessions):
                svc = RigCommandService(c, self.lm, RES, clock=self.clock, sessions=sessions)
                self.assertFalse(svc.handle(self.env("get_freq", B, lease, self.session.session_id,
                                                     identity="Q0TEST/Trainee"))["ok"])
        self.assertFalse(RigCommandService(c, self.lm, RES, clock=self.clock, sessions=broken)
                         .handle(self.env("get_freq", B, lease))["ok"])
        with self.assertRaises(TypeError):
            RigCommandService(c, self.lm, RES, sessions=[self.session])
        self.assert_rig_untouched()

    def test_stop_never_blocked_by_identity(self):
        lease = self.trainee_lease()
        self.session.stop(B, self.clock.t)
        r = self.svc.handle(self.env("stop", B, lease, self.session.session_id))
        self.assertTrue(r["ok"])
        self.assertEqual(self.fake.received, [])


class RotServiceTests(unittest.TestCase):
    def setUp(self):
        from borg.adapters.hamlib import RotctldClient
        from borg.adapters.rig_service import RotCommandService
        self.fake = FakeDaemon().__enter__()
        self.addCleanup(self.fake.__exit__)
        self.clock = Clock()
        self.lm = LeaseManager()
        self.res = "rotor:main"
        self.lease = self.lm.acquire(A, self.res, "control", self.clock.t, 60)
        c = RotctldClient("127.0.0.1", self.fake.port, timeout=1.0)
        self.addCleanup(c.close)
        self.svc = RotCommandService(c, self.lm, self.res, clock=self.clock)
        self.seq = 0

    def env(self, op, **args):
        self.seq += 1
        return ev.make(A, self.res, self.lease.token, op, self.clock.t, self.seq, args=args)

    def test_position_read(self):
        self.assertEqual(self.svc.handle(self.env("get_position")),
                         {"ok": True, "result": {"azimuth_deg": 0.0, "elevation_deg": 0.0}})
        self.assertEqual(self.svc.allowed_ops, frozenset({"get_position"}))

    def test_motion_never_reaches_rotor(self):
        for op in ("move", "set_position", "set_pos", "park", "goto", "rotate", "set_azimuth"):
            with self.subTest(op=op):
                self.assertFalse(self.svc.handle(self.env(op, azimuth=90))["ok"])
        self.assertTrue(all(x.split()[0].lstrip("+\\") == "p" for x in self.fake.received
                            if x.split()), self.fake.received)

    def test_stop_is_safe_noop(self):
        r = self.svc.handle(ev.make(B, self.res, 999, "stop", self.clock.t, 1))
        self.assertTrue(r["ok"])
        self.assertIn("never moves", r["result"])
        self.assertEqual(self.fake.received, [])

    def test_constructor_checks(self):
        from borg.adapters.rig_service import RotCommandService
        with self.assertRaises(ValueError):
            RotCommandService(self.svc.client, self.lm, "radio:r1")
        with self.assertRaises(TypeError):
            RotCommandService(object(), self.lm, self.res)
        with self.assertRaises(TypeError):
            RigCommandService(self.svc.client, self.lm, RES)  # a rotor client is no rig client


if __name__ == "__main__":
    unittest.main()
