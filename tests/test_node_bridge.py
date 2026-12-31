# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Telemetry bridge to the core registry (#22, ADR-0017)."""
import copy
import json
import os
import pathlib
import sys
import tempfile
import threading
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg.core import Registry  # noqa: E402
from borg.core.auth import NodeClient, NodeKeyring  # noqa: E402
from borg.core.http import CoreServer  # noqa: E402
from borg.core.registry import Health  # noqa: E402
from borg.node.bridge import Bridge, BridgeError, check_manifest  # noqa: E402

EX = ROOT / "contracts/examples"
WIFI = json.loads((ROOT / "contracts/nodes/borg-01-wifi-telemetry.json").read_text())
KEY = b"test-only-key-not-a-secret"
NODE = "borg-a1b2c3"


def hb(seq, node=NODE, boot="0a0b0c0d"):
    return {"node": node, "boot": boot, "seq": seq, "payload": f"BORG HB n={seq} up_ms=1 heap=1 rxd_bytes=0"}


class Clock:
    def __init__(self, t=0.0):
        self.t = t

    def __call__(self):
        return self.t


class FakeClient:
    def __init__(self, answers=None):
        self.sent, self.answers = [], list(answers or [])

    def post(self, body):
        self.sent.append(body)
        return (self.answers.pop(0) if self.answers else 200), {}


class ManifestRules(unittest.TestCase):
    def test_only_telemetry_manifests(self):
        self.assertEqual(check_manifest(WIFI), "BORG-01-WIFI")
        for f in ("borg-01-radio-interface.json", "borg-guard-sim.json"):
            with self.subTest(f), self.assertRaises(BridgeError):
                check_manifest(json.loads((EX / f).read_text()))
        bad = copy.deepcopy(WIFI)
        bad["capabilities"][0]["safety_class"] = "actuator"
        with self.assertRaises(BridgeError):
            check_manifest(bad)
        with self.assertRaises(BridgeError):
            check_manifest({"contract": "x"})


class BridgeLogic(unittest.TestCase):
    def test_register_once_then_rate_limited_heartbeats(self):
        c, clk = FakeClient(), Clock()
        b = Bridge(c, NODE, WIFI, clk, min_interval_s=10)
        self.assertEqual(b.handle(hb(1)), "heartbeat")
        self.assertEqual([m["type"] for m in c.sent], ["register", "heartbeat"])
        clk.t = 5
        self.assertIsNone(b.handle(hb(2)))
        clk.t = 10
        self.assertEqual(b.handle(hb(3)), "heartbeat")
        self.assertEqual(c.sent[-1]["module_ids"], ["BORG-01-WIFI"])
        self.assertEqual(len(c.sent), 3)

    def test_other_nodes_and_lines_are_ignored(self):
        c = FakeClient()
        b = Bridge(c, NODE, WIFI, Clock())
        self.assertIsNone(b.handle(hb(1, node="borg-ffffff")))
        self.assertIsNone(b.handle({"node": NODE, "boot": "0a", "seq": 1, "payload": "BORG RXD up_ms=1 len=1 hex=00"}))
        self.assertEqual(c.sent, [])

    def test_failed_register_retries_and_core_restart_reregisters(self):
        c, clk = FakeClient([503]), Clock()
        b = Bridge(c, NODE, WIFI, clk)
        self.assertIsNone(b.handle(hb(1)))              # register failed, no heartbeat
        self.assertEqual(b.handle(hb(2)), "heartbeat")  # register again, then heartbeat
        c.answers = [409]                                # core forgot the module
        clk.t = 100
        self.assertIsNone(b.handle(hb(3)))
        self.assertFalse(b.registered)
        self.assertEqual(b.handle(hb(4)), "heartbeat")
        self.assertEqual([m["type"] for m in c.sent],
                         ["register", "register", "heartbeat", "heartbeat", "register", "heartbeat"])


class BridgeAgainstCore(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        p = pathlib.Path(d.name) / "node-keys.json"
        p.write_text(json.dumps({"format": "borg.core.node-keys", "version": "0.1",
                                 "nodes": {"BORG-01": {"key_hex": KEY.hex(), "modules": ["BORG-01-WIFI"]}}}))
        os.chmod(p, 0o600)
        self.clock = Clock(100.0)
        self.reg = Registry(heartbeat_ttl_s=30)
        self.srv = CoreServer(self.reg, clock=self.clock, lock=threading.Lock(),
                              keyring=NodeKeyring.load(p)).start(poll_interval_s=0.02)
        self.addCleanup(self.srv.stop)
        host, port = self.srv.address
        self.client = NodeClient("BORG-01", KEY, f"http://{host}:{port}")

    def test_heartbeat_keeps_the_module_ok(self):
        b = Bridge(self.client, NODE, WIFI, Clock())
        self.assertEqual(b.handle(hb(1)), "heartbeat")
        self.assertEqual(b.log, [("register", 200), ("heartbeat", 200)])
        self.assertIs(self.reg.health("BORG-01-WIFI", 100.0), Health.OK)
        self.assertIs(self.reg.health("BORG-01-WIFI", 200.0), Health.STALE)   # no telemetry, goes stale

    def test_defaults_keep_the_module_ok_with_the_default_ttl(self):
        reg = Registry()                                    # default TTL of the core
        clk = Clock(0.0)
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        p = pathlib.Path(d.name) / "k.json"
        p.write_text(json.dumps({"format": "borg.core.node-keys", "version": "0.1",
                                 "nodes": {"BORG-01": {"key_hex": KEY.hex(), "modules": ["BORG-01-WIFI"]}}}))
        os.chmod(p, 0o600)
        srv = CoreServer(reg, clock=clk, lock=threading.Lock(), keyring=NodeKeyring.load(p)).start(poll_interval_s=0.02)
        self.addCleanup(srv.stop)
        host, port = srv.address
        b = Bridge(NodeClient("BORG-01", KEY, f"http://{host}:{port}"), NODE, WIFI, clk)   # default interval
        lost = {7, 19, 20}                                  # also two datagrams in a row
        for seq in range(1, 40):
            clk.t = seq * 2.0
            if seq not in lost:
                b.handle(hb(seq))
            if seq > 1:
                self.assertIs(reg.health("BORG-01-WIFI", clk.t), Health.OK, seq)

    def test_foreign_module_is_refused_by_the_core(self):
        other = copy.deepcopy(WIFI)
        other["module"]["id"] = "BORG-99"
        b = Bridge(self.client, NODE, other, Clock())
        self.assertIsNone(b.handle(hb(1)))
        self.assertEqual(b.log, [("register", 403)])


class ToolRules(unittest.TestCase):
    def test_tool_is_receive_only_and_loopback(self):
        src = (ROOT / "tools/node_bridge.py").read_text()
        self.assertNotIn("sendto", src)
        self.assertIn("NodeClient(", src)            # NodeClient refuses non-loopback URLs
        self.assertIn("_read_private(", src)         # key files: mode 600, outside the repo
        self.assertIn("must differ", src)


if __name__ == "__main__":
    unittest.main()
