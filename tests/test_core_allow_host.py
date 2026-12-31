# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""#24: one extra Host name for a local reverse proxy (stage A, loopback only).

The core still binds loopback. With `allow_host` exactly one extra Host header
is accepted for GET; everything else keeps the DNS-rebinding refusal (421),
and node POSTs keep requiring a loopback Host. Names are invented (.test)."""
import contextlib
import http.client
import io
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg.core import Registry  # noqa: E402
from borg.core import __main__ as core_main  # noqa: E402
from borg.core.http import CoreServer, check_allow_host  # noqa: E402

NAME = "deck.example.test"


def req(addr, path, host, method="GET"):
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
        r.read()
        return r.status
    finally:
        conn.close()


class CheckAllowHost(unittest.TestCase):
    def test_accepts_dns_names_with_optional_port(self):
        self.assertEqual(check_allow_host(NAME), NAME)
        self.assertEqual(check_allow_host("Deck.Example.TEST:8443"), "deck.example.test:8443")

    def test_refuses_everything_else(self):
        for bad in ["", " deck.example.test", "deck", "localhost", "a.localhost", "*.example.test",
                    "192.0.2.1", "[::1]", "deck.example.test:0", "deck.example.test:65536",
                    "deck.example.test:08443", "deck.example.test:x", "-a.example.test",
                    "deck_1.example.test", "deck.example.test/ui", "user@deck.example.test",
                    "a" * 64 + ".test", None]:
            with self.subTest(value=bad), self.assertRaises(ValueError):
                check_allow_host(bad)

    def test_bind_stays_loopback(self):
        with self.assertRaises(ValueError):
            CoreServer(Registry(), host="0.0.0.0", allow_host=NAME)

    def test_cli_refuses_a_bad_name_before_start(self):
        with self.assertRaises(SystemExit) as cm, contextlib.redirect_stderr(io.StringIO()):
            core_main.main(["--manifests", "unused", "--allow-host", "192.0.2.1"])
        self.assertEqual(cm.exception.code, 2)


class HostHeader(unittest.TestCase):
    def serve(self, **kw):
        srv = CoreServer(Registry(), **kw).start(poll_interval_s=0.02)
        self.addCleanup(srv.stop)
        return srv.address

    def test_default_refuses_any_foreign_name(self):
        addr = self.serve()
        self.assertEqual(req(addr, "/health", NAME), 421)
        self.assertEqual(req(addr, "/health", "127.0.0.1"), 200)

    def test_exactly_the_configured_name(self):
        addr = self.serve(allow_host=NAME)
        for path in ("/health", "/ui/", "/ui/deck.js", "/v0/snapshot", "/v0/deck/modules"):
            with self.subTest(path=path):
                self.assertEqual(req(addr, path, NAME), 200)
                self.assertEqual(req(addr, path, NAME.upper()), 200)
        for other in ("other.example.test", NAME + ":8443", "evil." + NAME, NAME + ".evil.test",
                      "deck.example.tes"):
            with self.subTest(host=other):
                self.assertEqual(req(addr, "/health", other), 421)
        self.assertEqual(req(addr, "/health", "localhost"), 200)  # loopback unchanged

    def test_configured_port_must_match(self):
        addr = self.serve(allow_host=NAME + ":8443")
        self.assertEqual(req(addr, "/health", NAME + ":8443"), 200)
        self.assertEqual(req(addr, "/health", NAME), 421)
        self.assertEqual(req(addr, "/health", NAME + ":443"), 421)

    def test_writes_stay_refused(self):
        addr = self.serve(allow_host=NAME)
        for m in ("POST", "PUT", "DELETE", "PATCH"):
            with self.subTest(method=m):
                self.assertEqual(req(addr, "/v0/snapshot", NAME, method=m), 405)


if __name__ == "__main__":
    unittest.main()
