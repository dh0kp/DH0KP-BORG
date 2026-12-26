# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""borg.command-envelope v1 (#1, #51, ADR-0008): principal, lease, fencing, seq."""
import json
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg.identity import envelope as ev  # noqa: E402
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


if __name__ == "__main__":
    unittest.main()
