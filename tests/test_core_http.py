# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Read-only core API on loopback with simulated nodes (#2). No hardware, no RF."""
import json
import os
import pathlib
import signal
import subprocess
import sys
import threading
import unittest
import urllib.error
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg.core import Registry  # noqa: E402
from borg.core.http import CoreServer  # noqa: E402
from borg.core.sim import SimulatedNodes, load_manifests  # noqa: E402


class FakeClock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


class CoreHttpTests(unittest.TestCase):
    def setUp(self):
        self.clock, self.lock = FakeClock(), threading.Lock()
        self.reg = Registry(heartbeat_ttl_s=5)
        self.sim = SimulatedNodes(self.reg, load_manifests(ROOT / "contracts" / "examples"),
                                  self.clock, self.lock)
        self.srv = CoreServer(self.reg, clock=self.clock, lock=self.lock).start(poll_interval_s=0.02)
        host, port = self.srv.address
        self.base = f"http://{host}:{port}"

    def tearDown(self):
        self.srv.stop()

    def get(self, path, method="GET", headers=None):
        req = urllib.request.Request(self.base + path, method=method, headers=headers or {},
                                     data=b"" if method in ("POST", "PUT", "PATCH") else None)
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_health_ok_then_degraded_when_guard_silent(self):
        self.assertEqual(self.get("/health"), (200, {"status": "ok", "problems": [], "api": "0"}))
        self.sim.silence("BORG-GUARD-01")
        self.clock.t += 6
        self.sim.beat()
        code, body = self.get("/health")
        self.assertEqual((code, body["status"]), (200, "degraded"))
        self.assertIn("BORG-GUARD-01: heartbeat overdue", body["problems"])
        code, body = self.get("/v0/capabilities?interface=borg.radio.ptt")
        self.assertEqual([(c["guard"], c["available"]) for c in body["capabilities"]], [("stale", False)])
        self.assertEqual(self.get("/v0/capabilities?available=1")[1]["capabilities"].__len__(),
                         len([c for c in self.reg.capabilities(self.clock()) if c["available"]]))

    def test_snapshot(self):
        code, body = self.get("/v0/snapshot")
        self.assertEqual(code, 200)
        self.assertEqual(body["contract"], "borg.core.registry-snapshot")
        self.assertEqual(len(body["modules"]), 3)

    def test_read_only_and_errors(self):
        for m in ("POST", "PUT", "PATCH", "DELETE", "OPTIONS"):
            with self.subTest(method=m):
                self.assertEqual(self.get("/v0/snapshot", method=m)[0], 405)
        req = urllib.request.Request(self.base + "/v0/snapshot", method="HEAD")
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(req, timeout=5)
        self.assertEqual(cm.exception.code, 405)
        self.assertEqual(self.get("/v0/register")[0], 404)
        self.assertEqual(self.get("/v0/capabilities?colour=red")[0], 400)
        self.assertEqual(self.get("/v0/capabilities?available=yes")[0], 400)

    def test_rejects_foreign_host_header(self):
        port = self.srv.address[1]
        for host in ("evil.example", f"evil.example:{port}", "127.0.0.1.evil.example"):
            with self.subTest(host=host):
                self.assertEqual(self.get("/health", headers={"Host": host})[0], 421)
        for host in ("127.0.0.1", f"127.0.0.1:{port}", f"localhost:{port}"):
            with self.subTest(host=host):
                self.assertEqual(self.get("/health", headers={"Host": host})[0], 200)

    def test_refuses_non_loopback_bind(self):
        for host in ("0.0.0.0", "::", "example.invalid", ""):
            with self.subTest(host=host), self.assertRaises(ValueError):
                CoreServer(self.reg, host=host)

    def test_poll_interval_default_is_unchanged(self):
        # #302: tests pass a short poll interval; the service keeps serve_forever's 0.5 s
        import inspect
        self.assertEqual(inspect.signature(CoreServer.start).parameters["poll_interval_s"].default, 0.5)


class CliSmokeTest(unittest.TestCase):
    def test_cli_starts_serves_and_stops(self):
        env = dict(os.environ, PYTHONPATH=str(ROOT / "src"))
        p = subprocess.Popen([sys.executable, "-m", "borg.core", "--manifests",
                              str(ROOT / "contracts" / "examples"), "--beat", "0.2"],
                             stdout=subprocess.PIPE, text=True, env=env, cwd=str(ROOT))
        try:
            import selectors
            sel = selectors.DefaultSelector()
            sel.register(p.stdout, selectors.EVENT_READ)
            self.assertTrue(sel.select(timeout=10), "CLI printed nothing within 10 s")
            line = p.stdout.readline()
            self.assertIn("http://127.0.0.1:", line)
            url = line.split()[4]
            with urllib.request.urlopen(url, timeout=5) as r:
                self.assertEqual(json.loads(r.read())["status"], "ok")
        finally:
            p.send_signal(signal.SIGINT)
            self.assertEqual(p.wait(timeout=10), 0)
            p.stdout.close()


if __name__ == "__main__":
    unittest.main()
