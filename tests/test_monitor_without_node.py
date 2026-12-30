# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""The monitor page runs without the node (--reconnect) and keys nothing until it is back."""
import http.client
import json
import pathlib
import socket
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
WRAP = """
import sys, importlib.util
sys.path.insert(0, sys.argv[1] + "/src")
from borg.node import link
start = link.NodeFinder.start
link.NodeFinder.start = lambda self, bind=None: start(self, ("127.0.0.1", 0))   # no real telemetry port
spec = importlib.util.spec_from_file_location("rx_monitor", sys.argv[1] + "/tools/rx_monitor.py")
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
sys.exit(m.main(sys.argv[2:]))
"""


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class WithoutNode(unittest.TestCase):
    def run_monitor(self, *extra):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        key = pathlib.Path(d.name) / "node.key"
        key.write_text("11" * 32)
        port = free_port()
        p = subprocess.Popen([sys.executable, "-I", "-c", WRAP, str(ROOT), "--node", "borg-000000",
                              "--key-file", str(key), "--port", str(port), "--node-wait", "0.3", *extra],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(lambda: (p.kill(), p.wait(), p.stdout.close(), p.stderr.close()))
        return p, port

    def req(self, port, method, path, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
        c.request(method, path, body=b"" if method == "POST" else None, headers=headers or {})
        r = c.getresponse()
        body = r.read()
        c.close()
        return r.status, body

    def wait_up(self, port, p):
        for _ in range(100):
            if p.poll() is not None:
                return False
            try:
                return self.req(port, "GET", "/")[0] == 200
            except OSError:
                time.sleep(0.1)
        return False

    def test_page_runs_and_tx_is_refused(self):
        p, port = self.run_monitor("--reconnect", "--tx-node", "--k1-clone")
        self.assertTrue(self.wait_up(port, p), "page did not come up without the node")
        st = json.loads(self.req(port, "GET", "/tx/status")[1])
        self.assertTrue(st["enabled"])
        self.assertIs(st["link_alive"], False)
        self.assertIsNone(st["mode"])
        self.assertNotEqual(self.req(port, "POST", "/tx/tone", {"X-BORG-TX": "1"})[0], 200)
        self.assertNotEqual(self.req(port, "POST", "/radio/ident", {"X-BORG-TX": "1"})[0], 200)
        st = json.loads(self.req(port, "GET", "/tx/status")[1])
        self.assertIsNone(st["mode"])                       # nothing started

    def test_without_reconnect_it_still_exits(self):
        p, _ = self.run_monitor()
        self.assertEqual(p.wait(timeout=10), 2)
        self.assertIn("no telemetry", p.stderr.read())


if __name__ == "__main__":
    unittest.main()
