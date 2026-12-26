# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""borg.command-envelope v1 (#1, #51): principal, lease, fencing on every command."""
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


class EnvelopeTests(unittest.TestCase):
    def setUp(self):
        self.lm = LeaseManager()
        self.lease = self.lm.acquire(A, RES, "control", 10.0, 60)

    def env(self, **kw):
        base = dict(principal_id=A, resource=RES, token=self.lease.token, op="get_freq",
                    issued_at=10.0)
        base.update(kw)
        return ev.make(**base)

    def test_schema_file_matches_fields(self):
        schema = json.loads((ROOT / "contracts/command-envelope.v1.schema.json").read_text())
        self.assertEqual(set(schema["properties"]), ev._FIELDS)
        self.assertEqual(set(schema["required"]),
                         {"contract", "version", "principal_id", "lease", "issued_at", "op"})
        self.assertFalse(schema["additionalProperties"])

    def test_valid_command_accepted(self):
        self.assertTrue(ev.check(self.env(), self.lm, 11.0))

    def test_stale_token_after_takeover_refused(self):
        old = self.env()
        self.lm.takeover(B, RES, 12.0, 60, stop_confirmed=lambda: True)
        v = ev.check(old, self.lm, 12.5)
        self.assertFalse(v)
        # the new holder with the new token passes
        new = self.lm.current(RES, 12.5)
        self.assertTrue(ev.check(ev.make(B, RES, new.token, "get_freq", 12.5), self.lm, 12.6))

    def test_stale_token_same_principal_refused(self):
        old = self.env()
        self.lm.release(self.lease, 11.0)
        fresh = self.lm.acquire(A, RES, "control", 11.5, 60)
        self.assertNotEqual(fresh.token, self.lease.token)
        v = ev.check(old, self.lm, 12.0)
        self.assertFalse(v)
        self.assertIn("stale fencing token", v.reason)
        self.assertTrue(ev.check(self.env(token=fresh.token, issued_at=12.0), self.lm, 12.1))

    def test_token_of_other_principal_refused(self):
        forged = ev.make(B, RES, self.lease.token, "get_freq", 10.0)
        v = ev.check(forged, self.lm, 11.0)
        self.assertFalse(v)
        self.assertIn("no live control lease", v.reason)

    def test_expired_lease_refused(self):
        self.assertFalse(ev.check(self.env(issued_at=70.5), self.lm, 71.0))

    def test_no_lease_refused(self):
        lm = LeaseManager()
        self.assertFalse(ev.check(self.env(), lm, 11.0))

    def test_old_or_future_envelope_refused(self):
        self.assertFalse(ev.check(self.env(issued_at=1.0), self.lm, 11.0))
        self.assertFalse(ev.check(self.env(issued_at=20.0), self.lm, 11.0))

    def test_local_only_and_keying_ops_never_pass(self):
        for op in sorted(LOCAL_ONLY_OPS | ev.KEYING_OPS):
            with self.subTest(op=op):
                v = ev.check(self.env(op=op), self.lm, 11.0)
                self.assertFalse(v)
                self.assertIn("never via envelope", v.reason)

    def test_receiver_allowlist(self):
        self.assertFalse(ev.check(self.env(op="set_freq"), self.lm, 11.0,
                                  allowed_ops=frozenset({"get_freq"})))

    def test_malformed_refused(self):
        good = self.env()
        bad = [None, [], {**good, "extra": 1}, {**good, "version": 2},
               {**good, "principal_id": "alice"},
               {**good, "lease": {"resource": "toaster:1", "token": 1}},
               {**good, "lease": {"resource": RES, "token": True}},
               {**good, "lease": {"resource": RES, "token": 0}},
               {**good, "lease": {"resource": RES}},
               {**good, "issued_at": "now"}, {**good, "issued_at": float("nan")},
               {**good, "op": "Get Freq"}, {**good, "args": []},
               {k: v for k, v in good.items() if k != "lease"}]
        for b in bad:
            with self.subTest(b=b):
                self.assertTrue(ev.validate(b))
                self.assertFalse(ev.check(b, self.lm, 11.0))
        with self.assertRaises(ValueError):
            ev.make("alice", RES, 1, "get_freq", 1.0)

    def test_clock_backwards_refuses(self):
        self.lm.current(RES, 30.0)
        self.assertFalse(ev.check(self.env(issued_at=11.0), self.lm, 11.0))


if __name__ == "__main__":
    unittest.main()
