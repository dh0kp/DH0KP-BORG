# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""IDENTITY view of the core (#51): GET /v0/identity, LeaseManager.snapshot.

Stage A (ADR-0016): loopback only, in-memory synthetic profiles, no RF. Q0TEST and
N0CALL are invented fixtures; ids are pseudonymous ``u-…``; bands are ``test-*``.
"""
import copy
import datetime as dt
import http.client
import json
import pathlib
import sys
import threading
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg.core import Registry, identity_view as iv  # noqa: E402
from borg.core.http import CoreServer  # noqa: E402
from borg.identity import (AssignmentCheck, CallsignAssignment, IdentityStore,  # noqa: E402
                           LeaseManager, LicenceClass, LicenceRecord, Role,
                           TrainingAuthorization, User)
from borg.identity import session as S  # noqa: E402

DAY = dt.date(2027, 3, 1)
OP, T1, T2 = "u-station-op", "u-trainee-1", "u-trainee-2"
PLAN = S.ClassPlan({LicenceClass.A: {"bands": {"test-vhf"}, "emissions": {"voice", "cw"}}})
VIEW_KEYS = {"contract", "version", "stage", "read_only", "tx_authority", "available",
             "display_state", "source", "backend", "counts", "truncated", "roles", "leases",
             "sessions", "note", "actions"}
LEASE_KEYS = {"resource", "kind", "mode", "holder_id", "expires_in_s", "assignment_void"}
SESSION_KEYS = {"session_id", "state", "lock_reason", "supervised_now", "instructor_id",
                "trainee_id", "callsign", "identifier", "band", "emission"}


def station():
    st = IdentityStore()
    st.add_user(User(OP, {Role.ADMIN, Role.LICENSED_OPERATOR, Role.INSTRUCTOR}))
    st.add_user(User(T1, {Role.TRAINEE}))
    st.add_user(User(T2, {Role.TRAINEE, Role.OBSERVER}))
    st.set_licence(LicenceRecord(OP, LicenceClass.A, dt.date(2020, 1, 1), None, True))
    st.set_training(TrainingAuthorization(OP, dt.date(2020, 1, 1), None, True))
    st.add_callsign(CallsignAssignment("Q0TEST", "personal", OP, dt.date(2020, 1, 1), None, True))
    st.add_callsign(CallsignAssignment("N0CALL", "personal", OP, dt.date(2020, 1, 1),
                                       dt.date(2027, 3, 31), True))
    return st


class Clock:
    def __init__(self, t=0.0):
        self.t = t

    def __call__(self):
        return self.t


def check_view(tc, d):
    tc.assertEqual(set(d), VIEW_KEYS)
    tc.assertEqual((d["contract"], d["version"], d["stage"]), (iv.CONTRACT, iv.VERSION, "A"))
    tc.assertIs(d["read_only"], True)
    tc.assertIs(d["tx_authority"], False)
    tc.assertIn(d["source"], ("simulation", "none"))  # never "live"
    tc.assertEqual([a["id"] for a in d["actions"]], [a[0] for a in iv.ACTIONS])
    for a in d["actions"]:
        tc.assertIs(a["enabled"], False)
        tc.assertIn("read-only", a["reason"])
    for e in d["leases"]:
        tc.assertEqual(set(e), LEASE_KEYS)
    for e in d["sessions"]:
        tc.assertEqual(set(e), SESSION_KEYS)
    text = json.dumps({k: v for k, v in d.items() if k not in ("note", "actions")})
    for word in ("token", "site", "digest", "salt", "password", "licence", "verified"):
        tc.assertNotIn(word, text)
    return d


def assert_unavailable(tc, d):
    check_view(tc, d)
    tc.assertIs(d["available"], False)
    tc.assertEqual((d["display_state"], d["source"]), ("UNAVAILABLE/RX", "none"))
    tc.assertEqual((d["roles"], d["leases"], d["sessions"]), ([], [], []))
    tc.assertEqual(d["counts"], {"users": 0, "leases": 0, "sessions": 0})
    tc.assertIsNotNone(d["backend"]["error"])


class _Fixture(unittest.TestCase):
    def setUp(self):
        self.st = station()
        self.check = AssignmentCheck(self.st)
        self.lm = LeaseManager(assignments=self.check)
        self.clock = Clock(0.0)
        self.src = iv.IdentitySource(self.st, self.lm, self.check.sessions, self.clock)

    def state(self):
        return copy.deepcopy(self.lm._leases), list(self.lm.events), set(self.lm._void), \
            self.lm._last_now, self.lm._token


class ViewTests(_Fixture):
    def test_no_source_is_unavailable(self):
        assert_unavailable(self, iv.view(None))
        self.assertEqual(iv.view(None)["backend"]["status"], "none")

    def test_roles_are_counted_without_user_data(self):
        d = check_view(self, iv.view(self.src))
        self.assertEqual((d["available"], d["display_state"], d["source"]),
                         (True, "SIMULATION", "simulation"))
        self.assertEqual({r["role"]: r["users"] for r in d["roles"]},
                         {"admin": 1, "licensed-operator": 1, "instructor": 1, "trainee": 2,
                          "observer": 1})
        self.assertEqual(d["counts"], {"users": 3, "leases": 0, "sessions": 0})
        self.assertNotIn("Q0TEST", json.dumps(d))  # assignments are not listed

    def test_n_users(self):
        for i in range(25):
            self.st.add_user(User(f"u-gen-{i}", {Role.OBSERVER} if i % 2 else {Role.TRAINEE}))
        d = iv.view(self.src)
        roles = {r["role"]: r["users"] for r in d["roles"]}
        self.assertEqual((roles["observer"], roles["trainee"], d["counts"]["users"]), (13, 15, 28))

    def test_live_leases_shown_without_token_or_site(self):
        self.lm.acquire(OP, "radio:r1", "control", 0.0, 60)
        self.lm.acquire(OP, "callsign:q0test/T", "control", 0.0, 30, site="site-a", day=DAY)
        self.lm.acquire(OP, "rotor:az", "control", 0.0, 5)
        self.clock.t = 10.0
        before = self.state()
        d = check_view(self, iv.view(self.src))
        self.assertEqual(self.state(), before)  # nothing changed, expired lease not removed
        self.assertEqual(d["leases"], [
            {"resource": "callsign:Q0TEST", "kind": "callsign", "mode": "control",
             "holder_id": OP, "expires_in_s": 20.0, "assignment_void": False},
            {"resource": "radio:r1", "kind": "radio", "mode": "control", "holder_id": OP,
             "expires_in_s": 50.0, "assignment_void": None}])
        self.assertEqual(d["counts"]["leases"], 2)

    def test_void_callsign_token_is_shown(self):
        a = self.lm.acquire(OP, "callsign:N0CALL", "control", 0.0, 60, site="site-a", day=DAY)
        self.assertFalse(self.lm.validate("callsign:N0CALL", a.token, 1.0, dt.date(2027, 4, 1)))
        self.clock.t = 2.0
        (e,) = iv.view(self.src)["leases"]
        self.assertEqual((e["resource"], e["assignment_void"]), ("callsign:N0CALL", True))

    def test_view_asks_no_assignment_lookup(self):
        self.lm.acquire(OP, "callsign:Q0TEST", "control", 0.0, 60, site="site-a", day=DAY)
        with mock.patch.object(self.lm, "_assignments", side_effect=AssertionError("asked")):
            self.assertTrue(iv.view(self.src)["available"])

    def test_clock_behind_lease_table_is_unavailable(self):
        self.lm.acquire(OP, "radio:r1", "control", 50.0, 60)
        self.clock.t = 49.0
        before = self.state()
        d = iv.view(self.src)
        assert_unavailable(self, d)
        self.assertIn("clock", d["backend"]["error"])
        self.assertEqual(self.state(), before)  # the view drops nothing itself
        self.assertIsNone(self.lm.snapshot(49.0))

    def test_sessions_shown_and_never_locked_by_the_view(self):
        s = S.start(self.st, instructor_id=OP, trainee_id=T1, callsign="Q0TEST",
                    scope=S.Scope("test-vhf", "voice"), presence=S.Presence.LOCAL_CONFIRMED,
                    plan=PLAN, now=0.0, day=DAY, config=S.SessionConfig(10.0, 600.0))
        self.check.add_session(s)
        self.clock.t = 5.0
        (e,) = check_view(self, iv.view(self.src))["sessions"]
        self.assertEqual(e, {"session_id": s.session_id, "state": "active", "lock_reason": None,
                             "supervised_now": True, "instructor_id": OP, "trainee_id": T1,
                             "callsign": "Q0TEST", "identifier": "Q0TEST/Trainee",
                             "band": "test-vhf", "emission": "voice"})
        # Heartbeat timed out: not supervised now, but the view records no lock itself.
        self.clock.t = 11.0
        events = list(s.events)
        (e,) = iv.view(self.src)["sessions"]
        self.assertEqual((e["state"], e["supervised_now"]), ("active", False))
        self.assertEqual((s.state, s.events), (S.SessionState.ACTIVE, events))
        # The next real check locks it; the view then shows the reason.
        self.assertFalse(s.precondition(11.0, DAY)[0])
        (e,) = iv.view(self.src)["sessions"]
        self.assertEqual((e["state"], e["lock_reason"], e["supervised_now"]),
                         ("locked", "instructor-disconnect", False))

    def test_no_session_lookup_gives_empty_sessions(self):
        d = iv.view(iv.IdentitySource(self.st, self.lm, None, self.clock))
        self.assertEqual((d["available"], d["sessions"]), (True, []))

    def test_any_error_is_unavailable(self):
        self.lm.acquire(OP, "radio:r1", "control", 0.0, 60)
        for bad in (lambda: 1 / 0, lambda: [object()], lambda: None):
            with self.subTest(bad=bad):
                assert_unavailable(self, iv.view(iv.IdentitySource(self.st, self.lm, bad,
                                                                   self.clock)))
        broken = iv.IdentitySource(self.st, self.lm, None, lambda: 1 / 0)
        self.assertEqual(iv.view(broken)["backend"]["error"], "ZeroDivisionError")

    def test_source_types_checked(self):
        with self.assertRaises(TypeError):
            iv.IdentitySource(object(), self.lm)
        with self.assertRaises(TypeError):
            iv.IdentitySource(self.st, object())
        with self.assertRaises(TypeError):
            iv.IdentitySource(self.st, self.lm, sessions=[])

    def test_truncated(self):
        for i in range(4):
            self.lm.acquire(OP, f"radio:r{i}", "control", 0.0, 60)
        with mock.patch.object(iv, "MAX_ITEMS", 3):
            d = iv.view(self.src)
        self.assertEqual((len(d["leases"]), d["counts"]["leases"], d["truncated"]), (3, 4, True))


class HttpTests(_Fixture):
    def server(self, **kw):
        lock = threading.Lock()
        srv = CoreServer(Registry(heartbeat_ttl_s=5), host="127.0.0.1", clock=lambda: 0.0,
                         lock=lock, **kw).start(poll_interval_s=0.02)
        self.addCleanup(srv.stop)
        return srv

    @staticmethod
    def get(srv, path, method="GET"):
        h, port = srv.address
        conn = http.client.HTTPConnection(h, port, timeout=10)
        try:
            conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            conn.putheader("Host", f"127.0.0.1:{port}")
            conn.putheader("Content-Length", "0")
            conn.endheaders()
            r = conn.getresponse()
            return r.status, r.read()
        finally:
            conn.close()

    def test_served_read_only(self):
        self.lm.acquire(OP, "radio:r1", "control", 0.0, 60)
        srv = self.server(identity=self.src)
        before = self.state()
        code, body = self.get(srv, "/v0/identity")
        self.assertEqual(code, 200, body)
        d = check_view(self, json.loads(body))
        self.assertEqual([e["resource"] for e in d["leases"]], ["radio:r1"])
        self.assertEqual(self.state(), before)
        for q in ("?token=1", "?x=1"):
            self.assertEqual(self.get(srv, "/v0/identity" + q)[0], 400)
        for m in ("POST", "PUT", "DELETE"):
            self.assertEqual(self.get(srv, "/v0/identity", m)[0], 405)
        self.assertEqual(self.get(srv, "/v0/identity/")[0], 404)
        self.assertEqual(self.get(srv, "/v0/deck/modules")[0], 200)

    def test_without_source_unavailable(self):
        code, body = self.get(self.server(), "/v0/identity")
        self.assertEqual(code, 200)
        assert_unavailable(self, json.loads(body))

    def test_wrong_identity_type_refused(self):
        with self.assertRaises(TypeError):
            CoreServer(Registry(), host="127.0.0.1", identity=self.lm)


if __name__ == "__main__":
    unittest.main()
