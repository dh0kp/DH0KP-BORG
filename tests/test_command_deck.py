# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""COMMAND DECK prototype (#49): static UI, /v0/gates, /v0/upstream. Loopback only,
simulated nodes, no hardware, no RF."""
import http.client
import json
import pathlib
import re
import sys
import tempfile
import threading
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg import release_gates, upstream  # noqa: E402
from borg.core import Registry  # noqa: E402
from borg.core.http import CSP, CoreServer  # noqa: E402
from borg.core.sim import SimulatedNodes, load_manifests  # noqa: E402

UI = ROOT / "src" / "borg" / "core" / "ui"
EXPECTED_CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
                "img-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


class DeckServerTests(unittest.TestCase):
    def setUp(self):
        self.lock = threading.Lock()
        self.reg = Registry(heartbeat_ttl_s=5)
        self.clock = lambda: 100.0
        SimulatedNodes(self.reg, load_manifests(ROOT / "contracts" / "examples"), self.clock, self.lock)
        self.srv = self._server()

    def _server(self, **kw):
        srv = CoreServer(self.reg, clock=self.clock, lock=self.lock, **kw).start(poll_interval_s=0.02)
        self.addCleanup(srv.stop)
        return srv

    def raw(self, path, method="GET", host=None, srv=None):
        """Send the path byte-for-byte (no client-side normalisation)."""
        h, port = (srv or self.srv).address
        conn = http.client.HTTPConnection(h, port, timeout=5)
        try:
            conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            conn.putheader("Host", host or f"127.0.0.1:{port}")
            conn.endheaders()
            r = conn.getresponse()
            return r.status, dict(r.getheaders()), r.read()
        finally:
            conn.close()

    def test_ui_files_with_security_headers(self):
        for path, ctype, marker in (("/ui/", "text/html", b"BORG COMMAND DECK"),
                                    ("/ui/index.html", "text/html", b"<!DOCTYPE html>"),
                                    ("/ui/deck.css", "text/css", b"--accent"),
                                    ("/ui/deck.js", "text/javascript", b"use strict")):
            with self.subTest(path=path):
                code, hdr, body = self.raw(path)
                self.assertEqual(code, 200)
                self.assertTrue(hdr["Content-Type"].startswith(ctype), hdr["Content-Type"])
                self.assertEqual(hdr.get("Content-Security-Policy"), EXPECTED_CSP)
                self.assertEqual(hdr.get("X-Content-Type-Options"), "nosniff")
                self.assertEqual(hdr.get("Referrer-Policy"), "no-referrer")
                self.assertIn(marker, body)
        self.assertEqual(CSP, EXPECTED_CSP)

    def test_unknown_and_traversal_paths_are_404(self):
        for path in ("/ui", "/ui/x.js", "/ui/../http.py", "/ui/%2e%2e/http.py", "/ui/..%2fhttp.py",
                     "/ui/%2e%2e%2f%2e%2e%2frelease_gates.py", "/ui//deck.js", "/ui/./deck.js",
                     "/ui/deck.js/", "/ui/DECK.JS", "/ui/../../../../etc/hostname",
                     "/ui/..\\http.py", "/ui/deck.js%00.css", "/ui/registry.py", "/ui/__init__.py"):
            with self.subTest(path=path):
                code, hdr, body = self.raw(path)
                self.assertEqual(code, 404)
                self.assertNotIn(b"SPDX", body)

    def test_foreign_host_and_methods_refused_for_ui(self):
        port = self.srv.address[1]
        for host in ("evil.example", f"evil.example:{port}", "127.0.0.1.evil.example"):
            for path in ("/ui/", "/ui/deck.js", "/v0/gates", "/v0/upstream"):
                with self.subTest(host=host, path=path):
                    self.assertEqual(self.raw(path, host=host)[0], 421)
        for m in ("POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"):
            for path in ("/ui/", "/v0/gates", "/v0/upstream"):
                with self.subTest(method=m, path=path):
                    self.assertEqual(self.raw(path, method=m)[0], 405)

    def test_gates_view_shows_the_shipped_register(self):
        code, hdr, body = self.raw("/v0/gates")
        d = json.loads(body)
        self.assertEqual(code, 200)
        self.assertEqual(d["contract"], "borg.core.gates-view")
        self.assertTrue(d["register_valid"])
        self.assertFalse(d["all_closed"])   # remote/hf-tx and assisted-attended/hf-tx released by the operator (#17)
        self.assertEqual(len(d["gates"]), len(release_gates.MODES) * len(release_gates.PURPOSES))
        for g in d["gates"]:
            if (g["mode"], g["purpose"]) in (("remote", "hf-tx"), ("assisted-attended", "hf-tx")):
                self.assertEqual((g["status"], g["open"]), ("released", True))
            else:
                self.assertEqual((g["status"], g["open"], g["reason"]), ("closed", False, "gate closed"))

    def test_gates_missing_register_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            srv = self._server(gates_path=pathlib.Path(tmp) / "missing.json")
            d = json.loads(self.raw("/v0/gates", srv=srv)[2])
        self.assertFalse(d["register_valid"])
        self.assertTrue(d["all_closed"])
        self.assertTrue(all(g["reason"] == "register missing or unreadable" for g in d["gates"]))

    def test_upstream_entries(self):
        code, hdr, body = self.raw("/v0/upstream")
        d = json.loads(body)
        self.assertEqual(code, 200)
        reg = upstream.load()
        self.assertEqual([e["id"] for e in d["entries"]], [e["id"] for e in reg["entries"]])
        self.assertEqual(d["problems"], [])
        e = d["entries"][0]
        for k in ("id", "status", "license", "license_verified", "gpl3_compatible", "integration",
                  "evidence", "may_integrate", "issues"):
            self.assertIn(k, e)
        self.assertEqual([x["id"] for x in d["entries"] if x["may_integrate"]],
                         [x["id"] for x in reg["entries"] if upstream.may_integrate(x)])

    def test_upstream_unreadable_is_503(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = pathlib.Path(tmp) / "bad.json"
            p.write_text("{not json", encoding="utf-8")
            srv = self._server(upstream_path=p)
            self.assertEqual(self.raw("/v0/upstream", srv=srv)[0], 503)


class DeckStaticTests(unittest.TestCase):
    """The prototype must stay dependency-free, read-only and XSS-safe."""

    def setUp(self):
        self.js = (UI / "deck.js").read_text(encoding="utf-8")
        self.html = (UI / "index.html").read_text(encoding="utf-8")
        self.css = (UI / "deck.css").read_text(encoding="utf-8")

    def test_only_whitelisted_files(self):
        self.assertEqual(sorted(p.name for p in UI.iterdir()), ["deck.css", "deck.js", "index.html"])
        for t in (self.js, self.html, self.css):
            self.assertIn("SPDX-License-Identifier: GPL-3.0-or-later", t)

    def test_js_has_no_dangerous_sinks(self):
        for bad in ("innerHTML", "outerHTML", "insertAdjacentHTML", "eval(", "new Function",
                    "document.write", "setAttribute(\"style", "javascript:", "import(",
                    "localStorage", "WebSocket", "XMLHttpRequest", "sendBeacon"):
            with self.subTest(bad=bad):
                self.assertNotIn(bad, self.js)
        self.assertIsNone(re.search(r"set(?:Timeout|Interval)\(\s*[\"'`]", self.js))

    def test_js_only_reads_same_origin_endpoints(self):
        self.assertIsNone(re.search(r"(?:https?:|wss?:)?//[A-Za-z0-9]", self.js.replace("// ", "")))
        self.assertNotRegex(self.js, r"\b(?:POST|PUT|PATCH|DELETE)\b")
        paths = set(re.findall(r"path: \"([^\"]+)\"", self.js))
        self.assertEqual(paths, {"v0/snapshot", "v0/gates", "v0/upstream", "v0/deck/modules",
                                 "v0/radio", "v0/deck/workspaces/radio", "v0/log",
                                 "v0/deck/workspaces/log", "v0/spectrum",
                                 "v0/deck/workspaces/spectrum", "v0/academy",
                                 "v0/deck/workspaces/academy", "v0/identity",
                                 "v0/deck/workspaces/identity"})
        self.assertEqual(self.js.count("fetch("), 1)
        self.assertIn('fetch(API_BASE + f.path + (f.query ? f.query() : ""),', self.js)  # relative, never absolute
        self.assertEqual(self.js.count(" query: "), 1)             # only the LOG feed adds a search query

    def test_html_and_css_load_nothing_external(self):
        for t in (self.html, self.css):
            self.assertIsNone(re.search(r"(?:https?:)?//[A-Za-z0-9]", t.replace("/* ", "")))
            self.assertNotIn("@import", t)
            self.assertNotIn("url(", t)
        self.assertNotIn(" style=", self.html)
        self.assertNotIn("<style", self.html)
        self.assertNotRegex(self.html, r"<script(?![^>]*\bsrc=\"deck\.js\")")
        self.assertNotRegex(self.html, r"\son[a-z]+=")
        self.assertNotIn("<form", self.html)
        self.assertNotIn("<input", self.html)
        # The only buttons are the nine view tabs; nothing in the page triggers an action.
        self.assertEqual(self.html.count("<button"), 9)
        self.assertEqual(self.html.count('role="tab"'), 9)


if __name__ == "__main__":
    unittest.main()
