# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
import copy
import json
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg.core import Health, Registry, RegistryError  # noqa: E402

EX = {p.stem: json.loads(p.read_text()) for p in (ROOT / "contracts" / "examples").glob("*.json")}
NODE = EX["borg-01-radio-interface"]   # BORG-01, ptt guarded by BORG-GUARD-01
GUARD = EX["borg-guard-sim"]           # BORG-GUARD-01
CORE = EX["borg-core-sim"]             # BORG-CORE-01


def ptt(rows):
    return next(r for r in rows if r["capability"] == "ptt")


class RegistryTests(unittest.TestCase):
    def setUp(self):
        self.r = Registry(heartbeat_ttl_s=5)

    def test_examples_register(self):
        for m in (NODE, GUARD, CORE):
            self.r.register(m, 0)
        self.assertEqual([m["id"] for m in self.r.snapshot(0)["modules"]],
                         ["BORG-01", "BORG-CORE-01", "BORG-GUARD-01"])

    def test_invalid_manifest_rejected_with_errors(self):
        bad = copy.deepcopy(NODE)
        bad["capabilities"][1]["safety_class"] = "none"  # PTT declared harmless
        with self.assertRaises(RegistryError) as cm:
            self.r.register(bad, 0)
        self.assertTrue(any("(S3)" in e for e in cm.exception.errors))
        self.assertIs(self.r.health("BORG-01", 0), Health.UNKNOWN)

    def test_guard_resolution(self):
        self.r.register(NODE, 0)
        self.assertEqual(ptt(self.r.capabilities(0))["guard"], "missing")
        self.assertFalse(ptt(self.r.capabilities(0))["available"])
        fake = copy.deepcopy(CORE)
        fake["module"]["id"] = "BORG-GUARD-01"  # right id, wrong role
        self.r.register(fake, 0)
        self.assertEqual(ptt(self.r.capabilities(0))["guard"], "not-a-guard")
        self.r.unregister("BORG-GUARD-01")
        self.r.register(GUARD, 0)
        row = ptt(self.r.capabilities(0))
        self.assertEqual((row["guard"], row["available"]), ("ok", True))

    def test_stale_guard_makes_tx_unavailable(self):
        self.r.register(NODE, 0)
        self.r.register(GUARD, 0)
        self.r.heartbeat("BORG-01", 6)
        row = ptt(self.r.capabilities(6))
        self.assertEqual((row["health"], row["guard"], row["available"]), ("ok", "stale", False))
        self.assertIn("BORG-GUARD-01: heartbeat overdue", self.r.problems(6))

    def test_health_ttl_and_backwards_clock(self):
        self.r.register(CORE, 10)
        self.assertIs(self.r.health("BORG-CORE-01", 15), Health.OK)
        self.assertIs(self.r.health("BORG-CORE-01", 15.1), Health.STALE)
        self.assertIs(self.r.health("BORG-CORE-01", 9), Health.STALE)  # time before last_seen
        self.r.heartbeat("BORG-CORE-01", 3)  # ignored
        self.assertIs(self.r.health("BORG-CORE-01", 15.1), Health.STALE)
        with self.assertRaises(RegistryError):
            self.r.heartbeat("BORG-NOPE", 1)

    def test_reregistration_with_older_time_stays_stale(self):
        self.r.register(CORE, 10)
        self.r.register(CORE, 2)  # clock went backwards
        self.assertIs(self.r.health("BORG-CORE-01", 15.1), Health.STALE)

    def test_role_cannot_change(self):
        self.r.register(GUARD, 0)
        fake = copy.deepcopy(CORE)
        fake["module"]["id"] = "BORG-GUARD-01"
        with self.assertRaises(RegistryError):
            self.r.register(fake, 1)
        self.r.register(GUARD, 2)  # same role: re-registration is fine

    def test_discovery_filters(self):
        for m in (NODE, GUARD, CORE):
            self.r.register(m, 0)
        self.assertEqual([c["capability"] for c in self.r.capabilities(0, interface="borg.radio.ptt")], ["ptt"])
        self.assertEqual({c["status"] for c in self.r.capabilities(0, status="planned")}, {"planned"})
        avail = self.r.capabilities(0, available_only=True)
        self.assertTrue(avail)
        self.assertIn("ptt", [c["capability"] for c in avail])
        self.assertTrue(all(c["available"] for c in avail))
        self.r.unregister("BORG-GUARD-01")
        self.assertNotIn("ptt", [c["capability"] for c in self.r.capabilities(0, available_only=True)])

    def test_registry_keeps_own_copy(self):
        m = copy.deepcopy(CORE)
        self.r.register(m, 0)
        m["capabilities"][0]["safety_class"] = "tx"
        self.assertEqual(self.r.manifest("BORG-CORE-01")["capabilities"][0]["safety_class"], "none")
        got = self.r.manifest("BORG-CORE-01")
        got["module"]["role"] = "guard"
        self.assertEqual(self.r.manifest("BORG-CORE-01")["module"]["role"], "core")

    def test_snapshot_is_json(self):
        for m in (NODE, GUARD, CORE):
            self.r.register(m, 0)
        snap = json.loads(json.dumps(self.r.snapshot(0)))
        self.assertEqual(snap["contract"], "borg.core.registry-snapshot")
        self.assertEqual(snap["problems"], [])

    def test_invalid_ttl(self):
        with self.assertRaises(ValueError):
            Registry(heartbeat_ttl_s=0)


if __name__ == "__main__":
    unittest.main()
