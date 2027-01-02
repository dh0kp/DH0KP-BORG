# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""BORG IDENTITY (#51): RBAC/IDOR, sessions, leases/fencing. Synthetic data only.

Profiles are pseudonymous fixtures. Q0TEST is not a valid ITU prefix; DN0TST
is an obviously synthetic training callsign used only to test the DN sunset.
Band names and the class plan below are test configuration, not law.
"""
import datetime as dt
import pathlib
import sys
import threading
import unittest
from datetime import datetime, timezone

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg import release_gates as rg  # noqa: E402
from borg.guard import TxGuard, TxState  # noqa: E402
from borg.identity import (STATION, AssignmentCheck, CallsignAssignment, Credential,  # noqa: E402
                           IdentityError, IdentityStore, LeaseConflict, LeaseDenied, LeaseError,
                           LeaseManager, LicenceClass, LicenceRecord, Resource, Role, TrainingAuthorization, User, authorize,
                           export_log)
from borg.identity import session as S  # noqa: E402
from borg.logbook import Entry, Kind, Logbook  # noqa: E402

DAY = dt.date(2027, 3, 1)
OP, T1, T2 = "u-station-op", "u-trainee-1", "u-trainee-2"
TEST_PASSWORD = "test-only-password-not-real"
PLAN = S.ClassPlan({LicenceClass.A: {"bands": {"test-hf", "test-vhf"}, "emissions": {"voice", "cw", "digital"}},
                    LicenceClass.E: {"bands": {"test-vhf"}, "emissions": {"voice"}}})


def station(instructor_class=LicenceClass.A, training=True, verified=True):
    st = IdentityStore()
    st.add_user(User(OP, {Role.ADMIN, Role.LICENSED_OPERATOR, Role.INSTRUCTOR}))
    st.add_user(User(T1, {Role.TRAINEE}))
    st.add_user(User(T2, {Role.TRAINEE, Role.OBSERVER}))
    if instructor_class:
        st.set_licence(LicenceRecord(OP, instructor_class, dt.date(2020, 1, 1), None, verified))
    if training:
        st.set_training(TrainingAuthorization(OP, dt.date(2020, 1, 1), None, verified))
    st.add_callsign(CallsignAssignment("Q0TEST", "personal", OP, dt.date(2020, 1, 1), None, True))
    st.add_callsign(CallsignAssignment("DN0TST", "training", OP, dt.date(2026, 1, 1),
                                       dt.date(2030, 6, 30), True))
    return st


def start(st, now=0.0, day=DAY, **kw):
    args = dict(instructor_id=OP, trainee_id=T1, callsign="Q0TEST",
                scope=S.Scope("test-vhf", "voice"), presence=S.Presence.LOCAL_CONFIRMED,
                plan=PLAN, now=now, day=day, config=S.SessionConfig(10.0, 600.0))
    args.update(kw)
    return S.start(st, **args)


class ModelTests(unittest.TestCase):
    def test_roles_combine_and_never_imply_licence(self):
        st = station(instructor_class=None, training=False)
        self.assertTrue(st.user(OP).has(Role.ADMIN) and st.user(OP).has(Role.INSTRUCTOR))
        self.assertIsNone(st.licence(OP, DAY))
        self.assertIsNone(st.training(OP, DAY))

    def test_unverified_licence_does_not_count(self):
        st = station(verified=False)
        self.assertIsNone(st.licence(OP, DAY))

    def test_pseudonymous_ids_only(self):
        for bad in ("Jane Doe", "jane@example.org", "", None):
            with self.assertRaises(IdentityError):
                User(bad)

    def test_dn_training_callsign_sunset(self):
        a = station().callsign("DN0TST")
        self.assertEqual(a.effective_until, dt.date(2028, 12, 31))
        self.assertTrue(a.valid_on(dt.date(2028, 12, 31)))
        self.assertFalse(a.valid_on(dt.date(2029, 1, 1)))

    def test_assignment_validity_window(self):
        # entered end date before the DN sunset wins; no end date is capped at the sunset
        early = CallsignAssignment("DN3TST", "training", OP, dt.date(2026, 1, 1),
                                   dt.date(2027, 6, 30), True)
        self.assertEqual(early.effective_until, dt.date(2027, 6, 30))
        self.assertTrue(early.valid_on(dt.date(2027, 6, 30)))
        self.assertFalse(early.valid_on(dt.date(2027, 7, 1)))
        open_end = CallsignAssignment("DN8ZZZ", "training", OP, dt.date(2026, 1, 1), None, True)
        self.assertEqual(open_end.effective_until, dt.date(2028, 12, 31))
        self.assertFalse(open_end.valid_on(dt.date(2029, 1, 1)))
        self.assertFalse(open_end.valid_on(dt.date(2025, 12, 31)))        # before valid_from
        # the cap applies only to DN0AAA-DN8ZZZ; other assignments keep their own dates
        other = CallsignAssignment("Q0TEST", "personal", OP, dt.date(2020, 1, 1),
                                   dt.date(2030, 6, 30), True)
        self.assertTrue(other.valid_on(dt.date(2030, 6, 30)))
        self.assertFalse(other.valid_on(dt.date(2030, 7, 1)))
        self.assertTrue(CallsignAssignment("Q0TEST", "personal", OP, dt.date(2020, 1, 1), None,
                                           True).valid_on(dt.date(2040, 1, 1)))
        self.assertFalse(other.valid_on("2027-03-01"))                    # not a date: deny

    def test_dn_never_assumed(self):
        self.assertIsNone(IdentityStore().callsign("DN1ABC"))
        unverified = CallsignAssignment("DN2ABC", "training", OP, dt.date(2026, 1, 1))
        self.assertFalse(unverified.valid_on(DAY))


class AuthzTests(unittest.TestCase):
    def setUp(self):
        self.st = station()

    def test_deny_by_default(self):
        u = self.st.user(T1)
        self.assertFalse(authorize(None, "log.read", Resource("log", T1)))
        self.assertFalse(authorize(User("u-noroles"), "log.read", Resource("log", "u-noroles")))
        self.assertFalse(authorize(u, "tx.key", Resource("log", T1)))
        self.assertFalse(authorize(u, "log.read", Resource("radio", T1)))
        self.assertFalse(authorize(u, "log.read", Resource("log", None)))

    def test_idor_profiles(self):
        a, b = self.st.user(T1), self.st.user(T2)
        for action, kind in (("log.read", "log"), ("log.export", "log"),
                             ("workspace.read", "workspace"), ("workspace.write", "workspace")):
            self.assertTrue(authorize(a, action, Resource(kind, T1)), action)
            self.assertFalse(authorize(a, action, Resource(kind, T2)), action)
            self.assertFalse(authorize(b, action, Resource(kind, T1)), action)
            # admin role gives no access to private data
            self.assertFalse(authorize(self.st.user(OP), action, Resource(kind, T1)), action)

    def test_idor_n_users(self):
        users = [User(f"u-gen-{i}", {Role.OBSERVER}) for i in range(40)]
        for u in users:
            for v in users:
                d = authorize(u, "workspace.write", Resource("workspace", v.user_id))
                self.assertEqual(bool(d), u is v)

    def test_station_events_shared_read_export_by_operator(self):
        self.assertTrue(authorize(self.st.user(T1), "log.read", Resource("log", STATION)))
        self.assertFalse(authorize(self.st.user(T1), "log.export", Resource("log", STATION)))
        self.assertTrue(authorize(self.st.user(OP), "log.export", Resource("log", STATION)))

    def test_control_lease_needs_role_not_admin(self):
        self.assertFalse(authorize(User("u-adm", {Role.ADMIN}), "lease.acquire",
                                   Resource("lease", None, "radio:r1", "control")))
        self.assertFalse(authorize(self.st.user(T1), "lease.acquire",
                                   Resource("lease", None, "radio:r1", "control")))
        self.assertTrue(authorize(self.st.user(T1), "lease.acquire",
                                  Resource("lease", None, "radio:r1", "rx")))

    def test_log_export_only_own_entries(self):
        lb = Logbook()
        self.addCleanup(lb.close)
        t0 = datetime(2027, 3, 1, 12, 0, tzinfo=timezone.utc)
        e1 = lb.add(Entry(kind=Kind.SWL, call_raw="Q1TEST", start_utc=t0, rx_mhz=145.5,
                          owner_id=T1))
        e2 = lb.add(Entry(kind=Kind.SWL, call_raw="Q2TEST", start_utc=t0, rx_mhz=145.5,
                          owner_id=T2))
        owners = {e1: T1, e2: T2}
        out = export_log(self.st.user(T1), lb, [e1], owners.get)
        self.assertEqual(out, export_log(self.st.user(T1), lb, [e1]))
        self.assertIn("Q1TEST", out)
        self.assertNotIn("Q2TEST", out)
        with self.assertRaises(PermissionError):
            export_log(self.st.user(T1), lb, [e1, e2], owners.get)
        with self.assertRaises(PermissionError):
            export_log(self.st.user(T1), lb, ["unknown-id"], owners.get)


class PrivacyTests(unittest.TestCase):
    def test_password_hash_scrypt_and_redacted(self):
        st = station()
        st.set_password(T1, TEST_PASSWORD)
        self.assertIsNotNone(st.login(T1, TEST_PASSWORD))
        self.assertIsNone(st.login(T1, "test-wrong-password"))
        self.assertIsNone(st.login(T2, TEST_PASSWORD))
        cred = st._credentials[T1]
        self.assertNotIn(TEST_PASSWORD.encode(), cred.digest)
        self.assertNotIn(cred.digest.hex(), repr(cred))
        self.assertIn("redacted", repr(cred))
        for text in (repr(st), str(st.export_profile(T1))):
            self.assertNotIn(TEST_PASSWORD, text)
            self.assertNotIn(cred.digest.hex(), text)
            self.assertNotIn(repr(cred.digest), text)

    def test_salted(self):
        a, b = Credential.create(T1, TEST_PASSWORD), Credential.create(T1, TEST_PASSWORD)
        self.assertNotEqual(a.digest, b.digest)

    def test_profile_export_has_no_secret_fields(self):
        st = station()
        st.set_password(OP, TEST_PASSWORD)
        p = st.export_profile(OP)
        self.assertEqual(set(p), {"contract", "version", "user_id", "roles", "licence",
                                  "callsigns", "training_authorization"})


class SessionTests(unittest.TestCase):
    def test_start_and_identifier_suffix(self):
        s = start(station())
        self.assertEqual(s.identifier, "Q0TEST/Trainee")
        self.assertEqual(S.suffix_for("cw"), "/T")
        self.assertEqual(S.suffix_for("digital"), "/T")
        self.assertTrue(s.precondition(1.0, DAY)[0])
        self.assertEqual(s.record()["instructor_id"], OP)

    def test_transmission_identity_per_emission(self):
        for emission, expected in (("voice", "Q0TEST/Trainee"), ("cw", "Q0TEST/T"),
                                   ("digital", "Q0TEST/T")):
            with self.subTest(emission):
                s = start(station(), scope=S.Scope("test-hf", emission))
                self.assertEqual(s.transmission_identity(emission, 1.0, DAY), expected)
                ok, why = s.check_identity(expected, emission, 1.0, DAY)
                self.assertTrue(ok, why)
                self.assertIn("not a TX permission", why)

    def test_transmission_identity_refuses_wrong_suffix(self):
        s = start(station())                                     # voice session
        for bad in ("Q0TEST", "Q0TEST/T", "Q0TEST/TRAINEE", "q0test/Trainee", "Q0TEST/Trainee/P",
                    "Q0TEST /Trainee", "DN0TST/Trainee", "", None):
            with self.subTest(bad):
                self.assertFalse(s.check_identity(bad, "voice", 1.0, DAY)[0])
        cw = start(station(), scope=S.Scope("test-hf", "cw"))
        for bad in ("Q0TEST", "Q0TEST/Trainee", "Q0TEST/t"):
            with self.subTest(bad):
                self.assertFalse(cw.check_identity(bad, "cw", 1.0, DAY)[0])
        self.assertEqual(s.state, S.SessionState.ACTIVE)         # a refusal does not lock
        self.assertEqual(cw.state, S.SessionState.ACTIVE)

    def test_transmission_identity_outside_scope_or_locked(self):
        s = start(station())                                     # voice session
        for emission in ("cw", "digital", "phone", ""):
            with self.subTest(emission), self.assertRaises(S.SessionRefused):
                s.transmission_identity(emission, 1.0, DAY)
        self.assertFalse(s.check_identity("Q0TEST/T", "cw", 1.0, DAY)[0])
        s.stop(T1, 2.0)
        with self.assertRaises(S.SessionRefused):
            s.transmission_identity("voice", 2.5, DAY)
        self.assertFalse(s.check_identity("Q0TEST/Trainee", "voice", 2.5, DAY)[0])
        dn = start(station(), callsign="DN0TST", day=dt.date(2028, 12, 31))
        self.assertEqual(dn.transmission_identity("voice", 1.0, dt.date(2028, 12, 31)),
                         "DN0TST/Trainee")
        self.assertFalse(dn.check_identity("DN0TST/Trainee", "voice", 2.0, dt.date(2029, 1, 1))[0])
        self.assertEqual(dn.state, S.SessionState.LOCKED)        # callsign expired

    def test_refusals(self):
        cases = [
            (dict(instructor_class=None), {}),                       # no licence
            (dict(instructor_class=LicenceClass.N), {}),             # class N cannot instruct
            (dict(training=False), {}),                              # no training authorization
            (dict(verified=False), {}),                              # not verified by operator
            ({}, dict(presence=S.Presence.REMOTE)),                  # no remote training
            ({}, dict(presence=S.Presence.UNCONFIRMED)),
            ({}, dict(trainee_id=OP)),
            ({}, dict(instructor_id=T2, trainee_id=T1)),             # trainee is no instructor
            ({}, dict(trainee_id="u-unknown")),
            ({}, dict(callsign="Q9NONE")),                           # not assigned
            ({}, dict(plan=S.ClassPlan())),                          # empty plan: deny all
            ({}, dict(scope=S.Scope("test-uhf", "voice"))),          # band not in plan
        ]
        for st_kw, kw in cases:
            with self.subTest(st=st_kw, kw=kw), self.assertRaises(S.SessionRefused):
                start(station(**st_kw), **kw)
        with self.assertRaises(S.SessionRefused):  # scope beyond class E
            start(station(instructor_class=LicenceClass.E), scope=S.Scope("test-hf", "voice"))
        start(station(instructor_class=LicenceClass.E))  # within class E

    def test_dn_session_expiry(self):
        st = station()
        s = start(st, callsign="DN0TST", day=dt.date(2028, 12, 31))
        self.assertTrue(s.precondition(1.0, dt.date(2028, 12, 31))[0])
        ok, why = s.precondition(2.0, dt.date(2029, 1, 1))
        self.assertFalse(ok)
        self.assertEqual(s.state, S.SessionState.LOCKED)
        with self.assertRaises(S.SessionRefused):
            start(st, callsign="DN0TST", day=dt.date(2029, 1, 1))

    def test_instructor_disconnect_locks_without_auto_resume(self):
        s = start(station())
        self.assertTrue(s.heartbeat(OP, 5.0))
        s.tick(15.1)
        self.assertEqual(s.state, S.SessionState.LOCKED)
        self.assertEqual(s.lock_reason, "instructor-disconnect")
        self.assertFalse(s.heartbeat(OP, 15.2))  # a returning instructor does not resume
        self.assertFalse(s.precondition(15.3, DAY)[0])
        self.assertEqual(s.state, S.SessionState.LOCKED)

    def test_late_heartbeat_cannot_hide_disconnect(self):
        s = start(station())
        self.assertFalse(s.heartbeat(OP, 30.0))
        self.assertEqual(s.state, S.SessionState.LOCKED)

    def test_only_instructor_heartbeat_counts(self):
        s = start(station())
        self.assertFalse(s.heartbeat(T1, 5.0))
        s.tick(10.5)
        self.assertEqual(s.state, S.SessionState.LOCKED)

    def test_stop_revoke_takeover_logout_expiry_rolechange(self):
        actions = {
            "stop-trainee": lambda s, st: s.stop(T1, 1.0),
            "stop-instructor": lambda s, st: s.stop(OP, 1.0),
            "revoke": lambda s, st: s.revoke(OP, 1.0),
            "takeover": lambda s, st: s.takeover(OP, 1.0),
            "logout": lambda s, st: s.logout(T1, 1.0),
            "expiry": lambda s, st: [s.heartbeat(OP, t) for t in range(5, 605, 5)],
            "role-change": lambda s, st: (st.set_roles(OP, {Role.ADMIN}), s.tick(1.0)),
            "trainee-role-change": lambda s, st: (st.set_roles(T1, {Role.OBSERVER}), s.tick(1.0)),
            "licence-removed": lambda s, st: (st.set_licence(None, OP), s.tick(1.0)),
        }
        for name, act in actions.items():
            with self.subTest(name):
                st = station()
                s = start(st)
                act(s, st)
                self.assertEqual(s.state, S.SessionState.LOCKED)
                if name == "expiry":
                    self.assertEqual(s.lock_reason, "expired")
                self.assertFalse(s.precondition(1.5, DAY)[0])

    def test_trainee_cannot_revoke_or_take_over(self):
        s = start(station())
        self.assertFalse(s.revoke(T1, 1.0))
        self.assertFalse(s.takeover(T1, 1.0))
        self.assertFalse(s.stop("u-other", 1.0))
        self.assertEqual(s.state, S.SessionState.ACTIVE)

    def test_session_never_keys_guard_and_gates_stay_closed(self):
        s = start(station())
        self.assertTrue(s.precondition(1.0, DAY)[0])
        tx = TxGuard(now=0.0)
        tx.set_hw_inhibit(False, 0.5)
        tx.heartbeat(1.0)
        for src in ("session", s.session_id, OP, "network"):
            self.assertFalse(tx.request_ptt(src, 1.5))
            self.assertFalse(tx.authorize(src, 1.5))
        self.assertFalse(tx.ptt)
        self.assertIs(tx.state, TxState.INHIBITED)
        for mode in rg.MODES:                       # only the operator's releases (#17) are open
            self.assertEqual(rg.check(mode, "hf-tx").open, mode in ("remote", "assisted-attended"), mode)
        self.assertFalse(any(hasattr(s, n) for n in ("ptt", "key", "authorize", "tx")))


class LeaseTests(unittest.TestCase):
    def setUp(self):
        self.st = station()
        self.lm = LeaseManager(shared_rx={"radio:r1"}, assignments=AssignmentCheck(self.st))

    def test_exclusive_control_and_shared_rx(self):
        a = self.lm.acquire_as(self.st.user(OP), "radio:r1", "control", 0.0, 30)
        with self.assertRaises(LeaseConflict):
            self.lm.acquire("u-other", "radio:r1", "control", 1.0, 30)
        r1 = self.lm.acquire_as(self.st.user(T1), "radio:r1", "rx", 1.0, 30)
        r2 = self.lm.acquire_as(self.st.user(T2), "radio:r1", "rx", 1.0, 30)
        self.assertLess(a.token, r1.token)
        self.assertLess(r1.token, r2.token)
        with self.assertRaises(LeaseConflict):  # shared RX not enabled here
            self.lm.acquire(T1, "rotor:az", "rx", 1.0, 30)
        with self.assertRaises(PermissionError):
            self.lm.acquire_as(self.st.user(T1), "rotor:az", "control", 1.0, 30)

    def test_unknown_resource_and_ttl(self):
        for bad in ("tuner:x", "radio:", "", None):
            with self.assertRaises(LeaseError):
                self.lm.acquire(OP, bad, "control", 0.0, 30)
        with self.assertRaises(LeaseError):
            self.lm.acquire(OP, "radio:r2", "control", 0.0, 10_000)

    def test_expiry_and_stale_token(self):
        a = self.lm.acquire(OP, "rfpath:p1", "control", 0.0, 10)
        self.assertTrue(self.lm.validate("rfpath:p1", a.token, 5.0))
        self.assertFalse(self.lm.validate("rfpath:p1", a.token, 10.0))  # expired
        b = self.lm.acquire(T2, "rfpath:p1", "control", 10.0, 10)
        self.assertGreater(b.token, a.token)
        self.assertFalse(self.lm.validate("rfpath:p1", a.token, 11.0))
        self.assertTrue(self.lm.validate("rfpath:p1", b.token, 11.0))
        with self.assertRaises(LeaseError):
            self.lm.renew(a, 11.0, 10)

    def test_takeover_only_after_safe_stop(self):
        tx = TxGuard(now=0.0)
        a = self.lm.acquire(T1, "radio:r1", "control", 0.0, 60)
        with self.assertRaises(LeaseConflict):
            self.lm.takeover(OP, "radio:r1", 1.0, 60, stop_confirmed=lambda: False)
        self.assertTrue(self.lm.validate("radio:r1", a.token, 1.5))
        b = self.lm.takeover(OP, "radio:r1", 2.0, 60, stop_confirmed=lambda: not tx.ptt)
        self.assertGreater(b.token, a.token)
        self.assertFalse(self.lm.validate("radio:r1", a.token, 2.5))
        self.assertTrue(self.lm.validate("radio:r1", b.token, 2.5))

    def test_callsign_two_sites_refused(self):
        self.lm.acquire(OP, "callsign:Q0TEST", "control", 0.0, 60, site="site-a", day=DAY)
        with self.assertRaisesRegex(LeaseConflict, "another site"):
            self.lm.acquire(OP, "callsign:Q0TEST", "control", 1.0, 60, site="site-b", day=DAY)
        with self.assertRaisesRegex(LeaseConflict, "another site"):
            self.lm.takeover(OP, "callsign:Q0TEST", 1.0, 60, lambda: True, site="site-b", day=DAY)
        with self.assertRaises(LeaseError):
            self.lm.acquire(OP, "callsign:Q0TEST", "control", 1.0, 60)  # no site
        with self.assertRaises(LeaseError):
            self.lm.acquire(OP, "callsign:Q0TEST", "rx", 1.0, 60, site="site-a")

    def test_callsign_lease_canonical_no_suffix_bypass(self):
        a = self.lm.acquire(OP, "callsign:Q0TEST", "control", 0.0, 60, site="site-a", day=DAY)
        self.assertEqual(a.resource, "callsign:Q0TEST")
        for alias in ("callsign:q0test", "callsign:Q0TEST/T", "callsign:Q0TEST/Trainee",
                      "callsign:Q0TEST/P"):
            with self.subTest(alias):
                with self.assertRaisesRegex(LeaseConflict, "another site"):
                    self.lm.acquire(OP, alias, "control", 1.0, 60, site="site-b", day=DAY)
                self.assertTrue(self.lm.validate(alias, a.token, 1.0, DAY))
                self.assertEqual(self.lm.current(alias, 1.0), a)
        for bad in ("callsign:Q0TEST/Q1TEST", "callsign:TRAINEE", "callsign:/T",
                    "callsign:Q0TEST\n", "callsign:Q0TEST/T\n", "callsign:Q0TEST ", "callsign:Q0TEST\t/T"):
            with self.subTest(bad), self.assertRaises(LeaseError):
                self.lm.acquire(OP, bad, "control", 1.0, 60, site="site-b", day=DAY)
            self.assertIsNone(self.lm.current(bad, 1.0))
            self.assertFalse(self.lm.validate(bad, a.token, 1.0, DAY))

    def test_callsign_same_site_second_lease_refused(self):
        self.lm.acquire(OP, "callsign:Q0TEST", "control", 0.0, 60, site="site-a", day=DAY)
        with self.assertRaisesRegex(LeaseConflict, "controlled by"):
            self.lm.acquire(OP, "callsign:Q0TEST", "control", 1.0, 60, site="site-a", day=DAY)

    def test_callsign_release_and_expiry_free_other_site(self):
        a = self.lm.acquire(OP, "callsign:Q0TEST", "control", 0.0, 60, site="site-a", day=DAY)
        self.lm.release(a, 1.0)
        self.assertIsNone(self.lm.current("callsign:Q0TEST", 1.0))
        b = self.lm.acquire(OP, "callsign:Q0TEST", "control", 2.0, 10, site="site-b", day=DAY)
        self.assertFalse(self.lm.validate("callsign:Q0TEST", a.token, 2.0, DAY))     # stale
        with self.assertRaisesRegex(LeaseConflict, "another site"):
            self.lm.acquire(OP, "callsign:Q0TEST", "control", 3.0, 60, site="site-a", day=DAY)
        c = self.lm.acquire(OP, "callsign:Q0TEST", "control", 12.0, 60, site="site-a", day=DAY)  # b expired
        self.assertGreater(c.token, b.token)
        self.assertFalse(self.lm.validate("callsign:Q0TEST", b.token, 12.0, DAY))
        with self.assertRaises(LeaseError):
            self.lm.renew(b, 12.0, 10, DAY)

    def test_race_callsign_two_sites(self):
        for _ in range(20):
            lm = LeaseManager(assignments=AssignmentCheck(self.st))
            barrier = threading.Barrier(16)
            won, lost = [], []

            def worker(i):
                barrier.wait()
                name = ("callsign:Q0TEST", "callsign:q0test/T")[i % 2]
                try:
                    won.append(lm.acquire(OP, name, "control", 0.0, 30, site=f"site-{i % 4}", day=DAY))
                except LeaseConflict:
                    lost.append(i)

            ts = [threading.Thread(target=worker, args=(i,)) for i in range(16)]
            for t in ts:
                t.start()
            for t in ts:
                t.join(5)
            self.assertEqual(len(won), 1)
            self.assertEqual(len(lost), 15)
            live = lm._leases["callsign:Q0TEST"]
            self.assertEqual([l.site for l in live], [won[0].site])
            lm.release(won[0], 1.0)
            other = next(f"site-{k}" for k in range(4) if f"site-{k}" != won[0].site)
            self.assertEqual(lm.acquire(OP, "callsign:Q0TEST", "control", 1.0, 30,
                                        site=other, day=DAY).site, other)

    def test_clock_backwards_drops_leases(self):
        a = self.lm.acquire(OP, "radio:r9", "control", 100.0, 60)
        self.assertFalse(self.lm.validate("radio:r9", a.token, 50.0))
        self.assertIsNone(self.lm.current("radio:r9", 51.0))

    def test_race_exclusive_acquire(self):
        for _ in range(20):
            lm = LeaseManager()
            barrier = threading.Barrier(16)
            won, lost = [], []

            def worker(i):
                barrier.wait()
                try:
                    won.append(lm.acquire(f"u-r{i}", "radio:race", "control", 0.0, 30))
                except LeaseConflict:
                    lost.append(i)

            ts = [threading.Thread(target=worker, args=(i,)) for i in range(16)]
            for t in ts:
                t.start()
            for t in ts:
                t.join(5)
            self.assertEqual(len(won), 1)
            self.assertEqual(len(lost), 15)

    def test_race_takeover_and_stale_commands(self):
        lm = LeaseManager()
        first = lm.acquire("u-r0", "radio:race", "control", 0.0, 60)
        tokens, accepted_stale = [], []
        lock = threading.Lock()

        def taker(i):
            lease = lm.takeover(f"u-t{i}", "radio:race", 1.0, 60, lambda: True)
            with lock:
                tokens.append(lease.token)

        def stale():
            for _ in range(200):
                if lm.validate("radio:race", first.token, 1.0) and lm.current("radio:race", 1.0).token != first.token:
                    accepted_stale.append(1)

        ts = [threading.Thread(target=taker, args=(i,)) for i in range(8)] + [threading.Thread(target=stale)]
        for t in ts:
            t.start()
        for t in ts:
            t.join(5)
        self.assertEqual(len(set(tokens)), 8)
        self.assertTrue(all(t > first.token for t in tokens))
        self.assertEqual(lm.current("radio:race", 1.0).token, max(tokens))
        self.assertFalse(lm.validate("radio:race", first.token, 1.0))
        self.assertEqual(accepted_stale, [])
        live = [l for l in lm._leases["radio:race"] if l.mode == "control"]
        self.assertEqual(len(live), 1)


class CallsignAssignmentLeaseTests(unittest.TestCase):
    """A `callsign:` lease needs a valid assignment for its holder (deny by default)."""

    def setUp(self):
        self.st = station()
        self.check = AssignmentCheck(self.st)
        self.lm = LeaseManager(assignments=self.check)

    def acq(self, holder, call="callsign:Q0TEST", now=0.0, day=DAY, site="site-a", ttl=60):
        return self.lm.acquire(holder, call, "control", now, ttl, site=site, day=day)

    def test_no_lookup_refuses_every_callsign_lease(self):
        lm = LeaseManager()
        with self.assertRaises(LeaseDenied):
            lm.acquire(OP, "callsign:Q0TEST", "control", 0.0, 60, site="site-a", day=DAY)
        with self.assertRaises(LeaseDenied):
            lm.takeover(OP, "callsign:Q0TEST", 0.0, 60, lambda: True, site="site-a", day=DAY)
        self.assertIsNone(lm.current("callsign:Q0TEST", 0.0))
        # radio, rfpath and rotor leases do not use the lookup
        for res in ("radio:r1", "rfpath:p1", "rotor:az"):
            a = lm.acquire(OP, res, "control", 1.0, 60)
            self.assertTrue(lm.validate(res, a.token, 2.0))

    def test_unassigned_refused(self):
        for call in ("callsign:Q9NONE", "callsign:DN1ABC", "callsign:q9none/T"):
            with self.subTest(call), self.assertRaisesRegex(LeaseDenied, "not assigned"):
                self.acq(OP, call)
        self.assertIsNone(self.lm.current("callsign:Q9NONE", 1.0))

    def test_unverified_refused(self):
        self.st.add_callsign(CallsignAssignment("Q1TEST", "personal", OP, dt.date(2020, 1, 1)))
        with self.assertRaisesRegex(LeaseDenied, "not valid"):
            self.acq(OP, "callsign:Q1TEST")

    def test_expired_and_not_yet_valid_refused(self):
        self.st.add_callsign(CallsignAssignment("Q1TEST", "personal", OP, dt.date(2027, 6, 1),
                                                dt.date(2027, 6, 30), True))
        for day in (dt.date(2027, 5, 31), dt.date(2027, 7, 1)):
            with self.subTest(day), self.assertRaisesRegex(LeaseDenied, "not valid"):
                self.acq(OP, "callsign:Q1TEST", day=day)
        a = self.acq(OP, "callsign:Q1TEST", day=dt.date(2027, 6, 30))
        self.assertTrue(self.lm.validate("callsign:Q1TEST", a.token, 1.0, dt.date(2027, 6, 30)))

    def test_missing_or_bad_day_refused(self):
        for day in (None, "2027-03-01", datetime(2027, 3, 1, tzinfo=timezone.utc)):
            with self.subTest(day), self.assertRaises(LeaseDenied):
                self.acq(OP, day=day)
        a = self.acq(OP)
        self.assertFalse(self.lm.validate("callsign:Q0TEST", a.token, 1.0))      # no day
        self.assertTrue(self.lm.validate("callsign:Q0TEST", a.token, 1.0, DAY))  # not voided

    def test_wrong_principal_refused(self):
        for holder in (T1, T2, "u-other"):
            with self.subTest(holder), self.assertRaisesRegex(LeaseDenied, "may not use"):
                self.acq(holder)
        with self.assertRaises(PermissionError):              # role check stays first
            self.lm.acquire_as(self.st.user(T1), "callsign:Q0TEST", "control", 0.0, 60,
                               site="site-a", day=DAY)
        a = self.lm.acquire_as(self.st.user(OP), "callsign:Q0TEST", "control", 0.0, 60,
                               site="site-a", day=DAY)
        self.assertEqual(a.holder_id, OP)
        self.lm.release(a, 1.0)
        b = self.acq(OP, now=2.0)
        with self.assertRaises(LeaseDenied):                  # takeover by a non-holder
            self.lm.takeover(T1, "callsign:Q0TEST", 3.0, 60, lambda: True, site="site-a", day=DAY)
        self.assertTrue(self.lm.validate("callsign:Q0TEST", b.token, 3.0, DAY))

    def test_club_operator_refused_holder_allowed(self):
        # operator decision 2026-12-31: listed club operators get no callsign: lease
        self.st.add_callsign(CallsignAssignment("Q2CLUB", "club", OP, dt.date(2020, 1, 1), None,
                                                True, frozenset({T2})))
        for holder in (T2, T1):
            with self.subTest(holder), self.assertRaisesRegex(LeaseDenied, "may not use"):
                self.acq(holder, "callsign:Q2CLUB")
        self.assertIsNone(self.lm.current("callsign:Q2CLUB", 1.0))
        a = self.acq(OP, "callsign:Q2CLUB", now=1.0)          # the holder still gets it
        self.assertEqual(a.holder_id, OP)
        self.assertTrue(self.lm.validate("callsign:Q2CLUB", a.token, 2.0, DAY))

    def test_trainee_under_club_operator_instructor_refused(self):
        st = station()
        st.add_user(User("u-club-inst", {Role.INSTRUCTOR}))
        st.set_licence(LicenceRecord("u-club-inst", LicenceClass.A, dt.date(2020, 1, 1), None, True))
        st.set_training(TrainingAuthorization("u-club-inst", dt.date(2020, 1, 1), None, True))
        st.add_callsign(CallsignAssignment("Q2CLUB", "club", OP, dt.date(2020, 1, 1), None,
                                           True, frozenset({"u-club-inst"})))
        s = start(st, instructor_id="u-club-inst", callsign="Q2CLUB")
        self.assertTrue(s.precondition(1.0, DAY)[0])          # session itself is unchanged
        check = AssignmentCheck(st, [s])
        lm = LeaseManager(assignments=check)
        with self.assertRaisesRegex(LeaseDenied, "may not use"):
            lm.acquire(T1, "callsign:Q2CLUB", "control", 1.0, 60, site="site-a", day=DAY)
        with self.assertRaisesRegex(LeaseDenied, "may not use"):
            lm.acquire("u-club-inst", "callsign:Q2CLUB", "control", 1.0, 60, site="site-a", day=DAY)
        check.add_session(start(st, trainee_id=T2, callsign="Q2CLUB"))   # holder OP supervises
        self.assertEqual(lm.acquire(T2, "callsign:Q2CLUB", "control", 2.0, 60, site="site-a",
                                    day=DAY).holder_id, T2)

    def test_trainee_under_instructor_assignment(self):
        with self.assertRaises(LeaseDenied):                  # no session yet
            self.acq(T1)
        s = start(self.st)                                    # OP supervises T1 on Q0TEST
        with self.assertRaises(LeaseDenied):                  # not registered with the check
            self.acq(T1)
        self.check.add_session(s)
        a = self.acq(T1, "callsign:Q0TEST/Trainee", now=1.0)
        self.assertEqual((a.resource, a.holder_id), ("callsign:Q0TEST", T1))
        self.assertTrue(self.lm.validate("callsign:Q0TEST", a.token, 2.0, DAY))
        with self.assertRaises(LeaseDenied):                  # T2 is not in the session
            self.acq(T2, site="site-b", now=2.0)
        with self.assertRaises(LeaseDenied):                  # session is for Q0TEST only
            self.acq(T1, "callsign:DN0TST", now=2.0)
        s.stop(T1, 3.0)                                       # session locked: token void
        self.assertFalse(self.lm.validate("callsign:Q0TEST", a.token, 3.5, DAY))
        with self.assertRaises(LeaseDenied):
            self.lm.renew(a, 3.6, 30, DAY)
        self.lm.release(a, 4.0)
        with self.assertRaises(LeaseDenied):
            self.acq(T1, now=5.0)

    def test_trainee_session_under_other_instructor_callsign_refused(self):
        st = station()
        st.add_user(User("u-inst-2", {Role.INSTRUCTOR}))
        st.set_licence(LicenceRecord("u-inst-2", LicenceClass.A, dt.date(2020, 1, 1), None, True))
        st.set_training(TrainingAuthorization("u-inst-2", dt.date(2020, 1, 1), None, True))
        st.add_callsign(CallsignAssignment("Q3TEST", "personal", "u-inst-2", dt.date(2020, 1, 1),
                                           None, True))
        check = AssignmentCheck(st, [start(st, instructor_id="u-inst-2", callsign="Q3TEST")])
        lm = LeaseManager(assignments=check)
        with self.assertRaises(LeaseDenied):                  # OP's callsign, other session
            lm.acquire(T1, "callsign:Q0TEST", "control", 1.0, 60, site="site-a", day=DAY)
        self.assertEqual(lm.acquire(T1, "callsign:Q3TEST", "control", 1.0, 60, site="site-a",
                                    day=DAY).holder_id, T1)

    def test_dn_cutoff(self):
        last, first_after = dt.date(2028, 12, 31), dt.date(2029, 1, 1)
        a = self.acq(OP, "callsign:DN0TST", day=last)         # entered until 2030, capped
        self.assertTrue(self.lm.validate("callsign:DN0TST", a.token, 1.0, last))
        self.assertFalse(self.lm.validate("callsign:DN0TST", a.token, 2.0, first_after))
        self.lm.release(a, 3.0)
        with self.assertRaisesRegex(LeaseDenied, "not valid"):
            self.acq(OP, "callsign:DN0TST", now=4.0, day=first_after)

    def test_expiry_during_lease_voids_token_for_good(self):
        self.st.add_callsign(CallsignAssignment("Q1TEST", "personal", OP, dt.date(2020, 1, 1),
                                                dt.date(2027, 6, 30), True))
        last, after = dt.date(2027, 6, 30), dt.date(2027, 7, 1)
        a = self.acq(OP, "callsign:Q1TEST", day=last, ttl=300)
        self.assertTrue(self.lm.validate("callsign:Q1TEST", a.token, 1.0, last))
        a = self.lm.renew(a, 2.0, 300, last)
        self.assertFalse(self.lm.validate("callsign:Q1TEST", a.token, 3.0, after))
        # an earlier date later on does not bring the token back
        self.assertFalse(self.lm.validate("callsign:Q1TEST", a.token, 4.0, last))
        with self.assertRaises(LeaseDenied):
            self.lm.renew(a, 5.0, 300, last)
        # the lease is not removed: the callsign stays blocked for another site until release
        self.assertEqual(self.lm.current("callsign:Q1TEST", 6.0), a)
        with self.assertRaises(LeaseError):
            self.acq(OP, "callsign:Q1TEST", now=6.0, day=last, site="site-b")
        self.assertTrue(any(e[1].startswith("assignment-lost:callsign:Q1TEST")
                            for e in self.lm.events))

    def test_lookup_error_or_bad_answer_fails_closed(self):
        def boom(*_):
            raise RuntimeError("store down")
        for lookup in (boom, lambda *_: True, lambda *_: (1, "truthy"), lambda *_: None):
            with self.subTest(lookup):
                lm = LeaseManager(assignments=lookup)
                with self.assertRaises(LeaseDenied):
                    lm.acquire(OP, "callsign:Q0TEST", "control", 0.0, 60, site="site-a", day=DAY)


if __name__ == "__main__":
    unittest.main()
