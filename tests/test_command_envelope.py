# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""borg.command-envelope v1 (#1, #51, ADR-0008): principal, lease, fencing, seq."""
import datetime as dt
import json
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg.identity import envelope as ev  # noqa: E402
from borg.identity import AssignmentCheck, CallsignAssignment, IdentityStore, LeaseDenied  # noqa: E402,E501
from borg.identity import Role, User  # noqa: E402
from borg.identity.lease import LeaseManager  # noqa: E402
from borg.node.agent import LOCAL_ONLY_OPS  # noqa: E402

A, B = "u-station-op", "u-trainee-1"
RES = "radio:r1"
OPS = frozenset({"get_freq", "set_mode"})


class EnvelopeTests(unittest.TestCase):
    def setUp(self):
        self.lm = LeaseManager()
        self.rg = ev.ReplayGuard()
        self.lease = self.lm.acquire(A, RES, "control", 10.0, 60)
        self.seq = 0

    def env(self, **kw):
        self.seq += 1
        base = dict(principal_id=A, resource=RES, token=self.lease.token, op="get_freq",
                    issued_at=10.0, seq=self.seq)
        base.update(kw)
        return ev.make(**base)

    def check(self, env, now=11.0, **kw):
        kw.setdefault("allowed_ops", OPS)
        kw.setdefault("replay", self.rg)
        return ev.check(env, self.lm, now, **kw)

    def test_schema_file_matches_fields(self):
        schema = json.loads((ROOT / "contracts/command-envelope.v1.schema.json").read_text())
        self.assertEqual(set(schema["properties"]), ev._FIELDS)
        self.assertEqual(set(schema["required"]),
                         {"contract", "version", "principal_id", "lease", "seq", "issued_at",
                          "op"})
        self.assertFalse(schema["additionalProperties"])
        self.assertEqual(schema["properties"]["session_id"]["minLength"], 1)

    def test_valid_command_accepted(self):
        self.assertTrue(self.check(self.env()))

    def test_allowlist_is_mandatory(self):
        e = self.env()
        for bad in (None, frozenset(), {"get_freq"}, ["get_freq"]):
            with self.subTest(allowed_ops=bad):
                self.assertFalse(ev.check(e, self.lm, 11.0, allowed_ops=bad, replay=self.rg))
        self.assertFalse(ev.check(e, self.lm, 11.0, allowed_ops=OPS, replay=None))
        with self.assertRaises(TypeError):
            ev.check(e, self.lm, 11.0)  # keyword-only, no defaults

    def test_unlisted_op_refused(self):
        self.assertFalse(self.check(self.env(op="get_level")))

    def test_trailing_newline_cannot_bypass(self):
        for field, value in (("op", "ptt\n"), ("op", "get_freq\n"), ("principal_id", A + "\n")):
            with self.subTest(field=field):
                with self.assertRaises(ValueError):
                    self.env(**{field: value})
                raw = ev.make(A, RES, self.lease.token, "get_freq", 10.0, 99)
                raw[field] = value
                self.assertTrue(ev.validate(raw))
                self.assertFalse(self.check(raw, allowed_ops=OPS | {"ptt"}))
        raw = ev.make(A, RES, self.lease.token, "get_freq", 10.0, 98)
        raw["lease"] = {"resource": RES + "\n", "token": self.lease.token}
        self.assertTrue(ev.validate(raw))

    def test_local_only_and_keying_ops_never_pass(self):
        dangerous = sorted(LOCAL_ONLY_OPS | ev.KEYING_OPS | {
            "send_morse", "send_cw", "tune", "start_tune", "rotate", "set_pos", "goto",
            "ota_begin", "ota_write", "set_tx_power", "flash_firmware", "relay_on"})
        for op in dangerous:
            with self.subTest(op=op):
                self.assertTrue(ev.forbidden(op))
                v = self.check(self.env(op=op), allowed_ops=frozenset({op}))
                self.assertFalse(v)

    def test_read_ops_may_name_what_they_read(self):
        for op in sorted(ev.READ_EXEMPT_OPS):
            with self.subTest(op=op):
                self.assertFalse(ev.forbidden(op))
                self.assertTrue(self.check(self.env(op=op), allowed_ops=frozenset({op})))
        for op in ("set_ptt", "ptt_get", "getptt", "tx_get", "setptt", "sendmorse", "dorotate",
                   "flashfw", "setcarrier", "get_set_ptt", "read_then_transmit",
                   "get_and_key_tx", "read_flash_firmware", "get_ptt_and_key", "dotune",
                   "get_tx_power_set"):
            with self.subTest(op=op):
                self.assertTrue(ev.forbidden(op))

    def test_forbidden_op_in_receiver_allowlist_is_config_error(self):
        v = self.check(self.env(), allowed_ops=OPS | {"send_cw"})
        self.assertFalse(v)
        self.assertIn("configuration error", v.reason)

    def test_safe_ops_never_blocked_by_lease_state(self):
        lm = LeaseManager()  # no lease at all
        for op in sorted(ev.SAFE_OPS):
            with self.subTest(op=op):
                e = ev.make(B, RES, 7, op, 10.0, 1)
                self.assertTrue(ev.check(e, lm, 11.0, allowed_ops=OPS, replay=ev.ReplayGuard()))
        # even after the clock ran backwards and all leases were dropped
        self.lm.current(RES, 30.0)
        self.assertTrue(self.check(self.env(op="stop"), now=11.0))
        self.assertFalse(ev.forbidden("release_ptt"))

    def test_stale_token_after_takeover_refused(self):
        old = self.env()
        self.lm.takeover(B, RES, 12.0, 60, stop_confirmed=lambda: True)
        self.assertFalse(self.check(old, now=12.5))
        new = self.lm.current(RES, 12.5)
        self.assertTrue(self.check(ev.make(B, RES, new.token, "get_freq", 12.5, 1), now=12.6))

    def test_stale_token_same_principal_refused(self):
        old = self.env()
        self.lm.release(self.lease, 11.0)
        fresh = self.lm.acquire(A, RES, "control", 11.5, 60)
        self.assertNotEqual(fresh.token, self.lease.token)
        v = self.check(old, now=12.0)
        self.assertFalse(v)
        self.assertIn("stale fencing token", v.reason)
        self.assertTrue(self.check(self.env(token=fresh.token, issued_at=12.0), now=12.1))

    def test_token_of_other_principal_refused(self):
        v = self.check(ev.make(B, RES, self.lease.token, "get_freq", 10.0, 1))
        self.assertFalse(v)
        self.assertIn("no live control lease", v.reason)

    def test_replay_and_out_of_order_refused(self):
        e1, e2 = self.env(), self.env()
        self.assertTrue(self.check(e2))
        v = self.check(e2)
        self.assertFalse(v)
        self.assertIn("replayed", v.reason)
        self.assertFalse(self.check(e1))
        self.assertTrue(self.check(self.env()))

    def test_refused_command_does_not_consume_seq(self):
        e = self.env(op="get_level")
        self.assertFalse(self.check(e))
        self.assertTrue(self.check(ev.make(A, RES, self.lease.token, "get_freq", 10.0, e["seq"])))

    def test_expired_lease_and_no_lease_refused(self):
        self.assertFalse(self.check(self.env(issued_at=70.5), now=71.0))
        self.assertFalse(ev.check(self.env(), LeaseManager(), 11.0, allowed_ops=OPS,
                                  replay=self.rg))

    def test_age_and_skew(self):
        self.assertFalse(self.check(self.env(issued_at=1.0)))
        self.assertFalse(self.check(self.env(issued_at=20.0)))
        self.assertTrue(self.check(self.env(issued_at=11.5)))  # within forward skew

    def test_malformed_refused(self):
        good = self.env()
        bad = [None, [], {**good, "extra": 1}, {**good, "version": 2},
               {**good, "version": True}, {**good, "principal_id": "alice"},
               {**good, "session_id": ""},
               {**good, "lease": {"resource": "toaster:1", "token": 1}},
               {**good, "lease": {"resource": RES, "token": True}},
               {**good, "lease": {"resource": RES, "token": 0}},
               {**good, "lease": {"resource": RES}},
               {**good, "seq": 0}, {**good, "seq": True}, {**good, "seq": 1.0},
               {**good, "issued_at": "now"}, {**good, "issued_at": float("nan")},
               {**good, "issued_at": float("inf")},
               {**good, "op": "Get Freq"}, {**good, "args": []},
               {k: v for k, v in good.items() if k != "seq"},
               {k: v for k, v in good.items() if k != "lease"}]
        for b in bad:
            with self.subTest(b=b):
                self.assertTrue(ev.validate(b))
                self.assertFalse(self.check(b))
        with self.assertRaises(ValueError):
            ev.make("alice", RES, 1, "get_freq", 1.0, 1)

    def test_clock_backwards_refuses_control(self):
        self.lm.current(RES, 30.0)
        self.assertFalse(self.check(self.env(issued_at=11.0)))


class CallsignEnvelopeDayTests(unittest.TestCase):
    """`callsign:` envelopes need the receiver's UTC date (#51); other resources ignore it."""

    DAY = dt.date(2027, 3, 1)
    CALL = "callsign:Q0TEST"

    def setUp(self):
        self.st = IdentityStore()
        self.st.add_user(User(A, {Role.LICENSED_OPERATOR}))
        self.st.add_user(User(B, {Role.TRAINEE}))
        self.st.add_callsign(CallsignAssignment("Q0TEST", "personal", A, dt.date(2020, 1, 1),
                                                None, True))
        self.st.add_callsign(CallsignAssignment("Q1TEST", "personal", A, dt.date(2027, 1, 1),
                                                dt.date(2027, 3, 1), True))
        self.lm = LeaseManager(assignments=AssignmentCheck(self.st))
        self.rg = ev.ReplayGuard()
        self.seq = 0

    def lease(self, res=CALL, day=DAY):
        return self.lm.acquire(A, res, "control", 10.0, 60, site="site-a", day=day)

    def env(self, lease, principal=A, res=None):
        self.seq += 1
        return ev.make(principal, res or lease.resource, lease.token, "get_freq", 10.0, self.seq)

    def check(self, env, now=11.0, **kw):
        return ev.check(env, self.lm, now, allowed_ops=OPS, replay=self.rg, **kw)

    def test_accepted_with_valid_assignment_and_day(self):
        a = self.lease()
        self.assertTrue(self.check(self.env(a), day=self.DAY))
        aware = dt.datetime(2027, 3, 1, 23, 30, tzinfo=dt.timezone.utc)
        self.assertTrue(self.check(self.env(a), day=aware))
        # 2027-03-02 00:30 at UTC+2 is 2027-03-01 22:30 UTC
        east = dt.datetime(2027, 3, 2, 0, 30, tzinfo=dt.timezone(dt.timedelta(hours=2)))
        self.assertTrue(self.check(self.env(a), day=east))
        ts = dt.datetime(2027, 3, 1, 12, tzinfo=dt.timezone.utc).timestamp()
        self.assertTrue(self.check(self.env(a), day=ts))

    def test_refused_without_usable_day(self):
        a = self.lease()
        for bad in (None, "2027-03-01", dt.datetime(2027, 3, 1, 12), True, float("nan"),
                    float("inf"), [self.DAY]):
            with self.subTest(day=bad):
                v = self.check(self.env(a), day=bad)
                self.assertFalse(v)
                self.assertIn("UTC date", v.reason)
        v = self.check(self.env(a))                          # day omitted
        self.assertFalse(v)
        self.assertIn("UTC date", v.reason)
        # a missing day does not void the lease and does not use up a seq
        e = self.env(a)
        self.assertFalse(self.check(e))
        self.assertTrue(self.check(e, day=self.DAY))

    def test_refused_with_expired_assignment(self):
        a = self.lease("callsign:Q1TEST", day=dt.date(2027, 3, 1))
        self.assertTrue(self.check(self.env(a), day=dt.date(2027, 3, 1)))
        v = self.check(self.env(a), day=dt.date(2027, 3, 2))
        self.assertFalse(v)
        self.assertIn("no valid callsign assignment on 2027-03-02", v.reason)
        # the token stays void, even with an earlier date again
        self.assertFalse(self.check(self.env(a), day=dt.date(2027, 3, 1)))
        # a day after midnight UTC counts as the next day
        b = self.lm.takeover(A, "callsign:Q1TEST", 12.0, 60, lambda: True, site="site-a",
                             day=dt.date(2027, 3, 1))
        late = dt.datetime(2027, 3, 1, 23, 30, tzinfo=dt.timezone(dt.timedelta(hours=-1)))
        self.assertFalse(self.check(self.env(b), now=12.5, day=late))

    def test_refused_for_wrong_principal(self):
        a = self.lease()
        v = self.check(self.env(a, principal=B), day=self.DAY)
        self.assertFalse(v)
        self.assertIn("no live control lease", v.reason)
        with self.assertRaises(LeaseDenied):                 # B cannot get the lease at all
            self.lm.takeover(B, self.CALL, 12.0, 60, lambda: True, site="site-a", day=self.DAY)
        self.assertTrue(self.check(self.env(a), now=12.5, day=self.DAY))

    def test_safe_ops_need_no_day(self):
        for op in sorted(ev.SAFE_OPS):
            with self.subTest(op=op):
                e = ev.make(B, self.CALL, 7, op, 10.0, 1)
                self.assertTrue(ev.check(e, self.lm, 11.0, allowed_ops=OPS,
                                         replay=ev.ReplayGuard()))

    def test_other_resources_ignore_day(self):
        for res in ("radio:r1", "rfpath:p1", "rotor:az"):
            a = self.lm.acquire(A, res, "control", 10.0, 60)
            for day in (None, self.DAY, "junk", dt.datetime(2027, 3, 1)):
                with self.subTest(res=res, day=day):
                    self.assertTrue(self.check(self.env(a), day=day))
            self.lm.release(a, 11.0)
            v = self.check(self.env(a), day=self.DAY)
            self.assertFalse(v)
            self.assertIn("no live control lease", v.reason)
            fresh = self.lm.acquire(A, res, "control", 11.0, 60)
            self.lm.release(fresh, 11.0)
            again = self.lm.acquire(A, res, "control", 11.0, 60)
            stale = ev.make(A, res, fresh.token, "get_freq", 10.0, 999)
            v = self.check(stale)
            self.assertFalse(v)
            self.assertEqual(v.reason, "stale fencing token")
            self.lm.release(again, 11.0)

    def test_utc_day(self):
        self.assertEqual(ev.utc_day(self.DAY), self.DAY)
        self.assertEqual(ev.utc_day(0), dt.date(1970, 1, 1))
        self.assertEqual(ev.utc_day(dt.datetime(2027, 3, 1, 1, tzinfo=dt.timezone(
            dt.timedelta(hours=3)))), dt.date(2027, 2, 28))
        for bad in (None, True, "2027-03-01", dt.datetime(2027, 3, 1), float("nan"), 1e300):
            with self.subTest(bad=bad):
                self.assertIsNone(ev.utc_day(bad))


if __name__ == "__main__":
    unittest.main()
