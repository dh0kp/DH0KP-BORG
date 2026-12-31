# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""COMMAND DECK behind a reverse proxy with a path prefix (#49), and the
borg.deck-modules contract. A small reference integrator (http.server +
http.client) forwards <PREFIX>... to the simulated core on loopback and strips
the prefix. Stage A (ADR-0016): loopback only, simulated nodes, no hardware."""
import http.client
import json
import pathlib
import re
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urljoin, urlsplit

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg.core import Registry  # noqa: E402
from borg.core import deck  # noqa: E402
from borg.core.http import CSP, CoreServer  # noqa: E402
from borg.core.sim import SimulatedNodes, load_manifests  # noqa: E402

PREFIX = "/borg/deck/"
UI = ROOT / "src" / "borg" / "core" / "ui"
DECK_JS = (UI / "deck.js").read_text(encoding="utf-8")
DOC = (ROOT / "docs" / "COMMAND_DECK.md").read_text(encoding="utf-8")
HOP_BY_HOP = {"connection", "keep-alive", "proxy-connection", "transfer-encoding", "te",
              "trailer", "upgrade", "proxy-authenticate", "proxy-authorization"}


def _proxy_handler(upstream, host_mode):
    """Reference integrator. host_mode 'core' sets Host to the core's loopback
    address (the documented configuration); 'passthrough' forwards the client's
    Host header unchanged (the configuration the core refuses with 421)."""

    class Proxy(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def _forward(self):
            if not self.path.startswith(PREFIX):
                return self._plain(404, b"not under the deck prefix")
            target = "/" + self.path[len(PREFIX):]
            h, port = upstream()
            body = None
            n = int(self.headers.get("Content-Length") or 0)
            if n:
                body = self.rfile.read(n)
            headers = {"Host": f"127.0.0.1:{port}" if host_mode == "core" else self.headers["Host"]}
            if self.headers.get("Content-Type"):
                headers["Content-Type"] = self.headers["Content-Type"]
            conn = http.client.HTTPConnection(h, port, timeout=5)
            try:
                conn.request(self.command, target, body=body, headers=headers)
                r = conn.getresponse()
                data = r.read()
            except OSError:
                return self._plain(502, b"core unreachable")
            finally:
                conn.close()
            self.send_response(r.status)
            for k, v in r.getheaders():
                if k.lower() not in HOP_BY_HOP and k.lower() not in ("server", "date"):
                    self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def _plain(self, code, msg):
            self.send_response(code)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(msg)))
            self.end_headers()
            self.wfile.write(msg)

        do_GET = do_POST = do_PUT = do_DELETE = _forward  # noqa: N815

    return Proxy


class _Base(unittest.TestCase):
    def setUp(self):
        self.lock = threading.Lock()
        self.reg = Registry(heartbeat_ttl_s=5)
        self.clock = lambda: 100.0
        SimulatedNodes(self.reg, load_manifests(ROOT / "contracts" / "examples"), self.clock, self.lock)
        self.core = self._core()

    def _core(self, **kw):
        srv = CoreServer(self.reg, clock=self.clock, lock=self.lock, **kw).start(poll_interval_s=0.02)
        self.addCleanup(srv.stop)
        return srv

    def _proxy(self, host_mode="core", core=None):
        core = core or self.core
        addr = core.address  # captured: the proxy keeps the address after the core stops
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), _proxy_handler(lambda: addr, host_mode))
        httpd.daemon_threads = True
        t = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        t.start()
        self.addCleanup(t.join, 5)
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        return httpd.server_address[:2]

    @staticmethod
    def get(addr, path, method="GET", host="deck-portal.test"):
        """Request `path` byte for byte from addr; Host simulates the portal name."""
        conn = http.client.HTTPConnection(*addr, timeout=5)
        try:
            conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            conn.putheader("Host", host)
            if method == "POST":
                conn.putheader("Content-Type", "application/json")
                conn.putheader("Content-Length", "2")
                conn.endheaders(b"{}")
            else:
                conn.endheaders()
            r = conn.getresponse()
            return r.status, {k.lower(): v for k, v in r.getheaders()}, r.read()
        finally:
            conn.close()

    def direct(self, path):
        return self.get(self.core.address, path, host=f"127.0.0.1:{self.core.address[1]}")


def _js_api():
    base = re.search(r'const API_BASE = "([^"]*)";', DECK_JS).group(1)
    paths = re.findall(r'path: "([^"]+)"', DECK_JS)
    hashes = json.loads(re.search(r"const HASHES = (\[[^\]]*\]);", DECK_JS).group(1))
    return base, paths, hashes


CONTRACTS = {"v0/snapshot": None, "v0/gates": "borg.core.gates-view",
             "v0/upstream": "borg.core.upstream-view", "v0/deck/modules": "borg.deck-modules",
             "v0/radio": "borg.core.radio-view", "v0/deck/workspaces/radio": "borg.deck-workspace",
             "v0/log": "borg.core.log-view", "v0/deck/workspaces/log": "borg.deck-workspace",
             "v0/spectrum": "borg.core.spectrum-view",
             "v0/deck/workspaces/spectrum": "borg.deck-workspace",
             "v0/academy": "borg.core.academy-view",
             "v0/deck/workspaces/academy": "borg.deck-workspace",
             "v0/identity": "borg.core.identity-view",
             "v0/deck/workspaces/identity": "borg.deck-workspace"}


class ProxyPrefixTests(_Base):
    def _page_and_api(self, addr, page, host):
        code, hdr, html = self.get(addr, page, host=host)
        self.assertEqual(code, 200)
        self.assertEqual(hdr["content-security-policy"], CSP)  # passed through unchanged
        refs = re.findall(r'(?:href|src)="([^"#]+)"', html.decode())
        self.assertEqual(sorted(refs), ["deck.css", "deck.js"])
        for ref, ctype in (("deck.css", "text/css"), ("deck.js", "text/javascript")):
            url = urljoin(page, ref)
            self.assertTrue(url.startswith(urljoin(page, "./")), url)
            code, hdr, _ = self.get(addr, url, host=host)
            self.assertEqual(code, 200, url)
            self.assertTrue(hdr["content-type"].startswith(ctype))
        base, paths, _ = _js_api()
        self.assertEqual(sorted(paths), sorted(CONTRACTS))
        for p in paths:
            url = urljoin(page, base + p)  # what the browser does with fetch(API_BASE + path)
            with self.subTest(page=page, path=p):
                code, hdr, body = self.get(addr, url, host=host)
                self.assertEqual(code, 200, url)
                self.assertTrue(hdr["content-type"].startswith("application/json"))
                d = json.loads(body)
                if CONTRACTS[p]:
                    self.assertEqual(d["contract"], CONTRACTS[p])
                else:
                    self.assertIn("modules", d)
        return base, paths

    def test_deck_works_under_prefix(self):
        addr = self._proxy()
        for page in (PREFIX + "ui/", PREFIX + "ui/index.html"):
            base, paths = self._page_and_api(addr, page, "deck-portal.test")
            for p in paths:
                self.assertTrue(urljoin(page, base + p).startswith(PREFIX))

    def test_deck_still_works_directly(self):
        host = f"127.0.0.1:{self.core.address[1]}"
        for page in ("/ui/", "/ui/index.html"):
            base, paths = self._page_and_api(self.core.address, page, host)
            for p in paths:
                self.assertEqual(urljoin(page, base + p), "/" + p)

    def test_manifest_references_resolve_under_prefix(self):
        addr = self._proxy()
        murl = PREFIX + "v0/deck/modules"
        d = json.loads(self.get(addr, murl)[2])
        root = urljoin(murl, "../../")  # core root, see "relative_to"
        self.assertEqual(root, PREFIX)
        _, _, hashes = _js_api()
        # Implemented modules: available, or offline (RADIO, LOG, SPECTRUM and IDENTITY here:
        # no rig backend, no logbook, no spectrum and no identity source in this core).
        available = [m for m in d["modules"] if m["state"] != "planned"]
        self.assertEqual(len(available), 7)
        states = {m["id"]: m["state"] for m in available}
        self.assertEqual((states["radio"], states["log"], states["spectrum-dsp"],
                          states["identity"]), ("offline", "offline", "offline", "offline"))
        for m in available:
            with self.subTest(module=m["id"]):
                route = urlsplit(urljoin(root, m["route"]))
                self.assertIn("#" + route.fragment, hashes)  # the deck opens that view
                code, hdr, body = self.get(addr, route.path)
                self.assertEqual((code, hdr["content-type"].split(";")[0]), (200, "text/html"))
                for ref in [m["health"]] + m["sources"]:
                    code, _, body = self.get(addr, urljoin(root, ref))
                    self.assertEqual(code, 200, ref)
                    json.loads(body)

    def test_proxy_must_set_a_loopback_host(self):
        """The Host check is not relaxed: a proxy that forwards the portal's Host
        header gets 421 for the page, the assets and every API path."""
        addr = self._proxy(host_mode="passthrough")
        _, paths, _ = _js_api()
        for p in ["ui/", "ui/deck.js", "health"] + paths:
            with self.subTest(path=p):
                self.assertEqual(self.get(addr, PREFIX + p)[0], 421)

    def test_write_methods_stay_refused_through_proxy(self):
        addr = self._proxy()
        for m in ("POST", "PUT", "DELETE"):
            for p in ("ui/", "v0/snapshot", "v0/deck/modules", "v0/nodes/register"):
                with self.subTest(method=m, path=p):
                    self.assertEqual(self.get(addr, PREFIX + p, method=m)[0], 405)

    def test_core_down_is_an_error_not_old_data(self):
        core = self._core()
        addr = self._proxy(core=core)
        self.assertEqual(self.get(addr, PREFIX + "v0/snapshot")[0], 200)
        core.stop()
        self.assertEqual(self.get(addr, PREFIX + "v0/snapshot")[0], 502)
        # The deck turns every non-OK answer into DISCONNECTED and withholds values.
        self.assertIn('if (!r.ok) throw new Error("HTTP " + r.status);', DECK_JS)
        self.assertIn('redirect: "error"', DECK_JS)


def _roadmap():
    """Rows of the workspace roadmap table in docs/COMMAND_DECK.md."""
    section = DOC.split("## Workspace roadmap", 1)[1]
    rows = []
    for line in section.splitlines():
        if not line.startswith("| ") or line.startswith("| Workspace") or set(line) <= set("|- "):
            continue
        name, deps, notes = [c.strip() for c in line.strip("|").split("|")]
        rows.append((re.sub(r"\s*\(.*\)$", "", name), [int(i) for i in re.findall(r"#(\d+)", deps)],
                     "Read-only view done" in notes))
    return rows


class ManifestContractTests(_Base):
    def test_contract_shape(self):
        code, hdr, body = self.direct("/v0/deck/modules")
        self.assertEqual(code, 200)
        self.assertEqual(hdr["content-security-policy"], CSP)
        d = json.loads(body)
        self.assertEqual(deck.validate_manifest(d), [])
        # Every version 1 field keeps its value: no rig backend, no logbook, no spectrum or
        # identity source.
        v1 = ("id", "title", "state", "route", "version", "health", "sources", "issues", "role")
        self.assertEqual([{k: m[k] for k in v1} for m in d["modules"]],
                         [{k: m[k] for k in v1}
                          for m in deck.manifest({"radio", "log", "spectrum-dsp", "identity"})["modules"]])
        self.assertEqual((d["contract"], d["version"], d["relative_to"], d["read_only"]),
                         ("borg.deck-modules", 2, "core-root", True))
        ids = [m["id"] for m in d["modules"]]
        self.assertEqual(len(ids), len(set(ids)))
        for m in d["modules"]:
            with self.subTest(module=m["id"]):
                self.assertEqual(set(m), {"id", "title", "state", "route", "version", "health",
                                          "sources", "issues", "role", "data", "contract",
                                          "health_state", "stale", "what", "missing", "evidence"})
                self.assertRegex(m["id"], r"^[a-z][a-z0-9-]*$")
                self.assertIn(m["state"], deck.STATES)
                self.assertIsNone(m["role"])  # no deck role mapping in docs/IDENTITY.md yet
                implemented = m["state"] != "planned"
                self.assertEqual(m["route"] is not None, implemented)
                self.assertEqual(m["health"] is not None, implemented)
                self.assertEqual(m["version"] is not None, implemented)
                self.assertEqual(bool(m["sources"]), implemented)
                for ref in [m["route"], m["health"]] + m["sources"]:
                    if ref is None:
                        continue
                    self.assertFalse(ref.startswith("/") or ".." in ref or urlsplit(ref).scheme
                                     or urlsplit(ref).netloc, ref)

    def test_every_roadmap_workspace_is_listed_and_nothing_else(self):
        d = deck.manifest()
        rows = _roadmap()
        self.assertEqual(len(rows), 13)
        self.assertEqual([m["title"] for m in d["modules"]], [r[0] for r in rows])
        for m, (title, deps, done) in zip(d["modules"], rows):
            with self.subTest(module=m["id"]):
                self.assertEqual(m["issues"], deps)
                self.assertEqual(m["state"] != "planned", done)

    def test_unreadable_source_reports_module_offline(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = pathlib.Path(tmp) / "bad.json"
            p.write_text("{not json", encoding="utf-8")
            srv = self._core(upstream_path=p)
            d = json.loads(self.get(srv.address, "/v0/deck/modules",
                                    host=f"127.0.0.1:{srv.address[1]}")[2])
        states = {m["id"]: m["state"] for m in d["modules"]}
        self.assertEqual(states["assimilation"], "offline")
        self.assertEqual(states["nodes-system"], "available")
        self.assertEqual(states["release-gates"], "available")
        self.assertEqual(states["radio"], "offline")  # no rig backend configured
        self.assertEqual(states["log"], "offline")  # no logbook configured
        self.assertEqual(states["spectrum-dsp"], "offline")  # no spectrum source configured

    def test_foreign_host_refused(self):
        self.assertEqual(self.get(self.core.address, "/v0/deck/modules")[0], 421)


if __name__ == "__main__":
    unittest.main()
