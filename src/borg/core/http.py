# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Read-only HTTP API for the core registry (#2). Standard library only.

GET /health            -> {"status": "ok"|"degraded", "problems": [...]}
GET /v0/snapshot       -> registry snapshot (borg.core.registry-snapshot 0.1)
GET /v0/capabilities   -> discovery; query: interface, status, available=1

Safety and exposure:
  * Read-only. There are no endpoints that register, change or command
    anything; every other method or path is answered 405/404.
  * Binds to loopback only. A non-loopback address is refused, because the
    API has no authentication yet (docs/CORE.md, open points).
"""
from __future__ import annotations

import ipaddress
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from .registry import Registry

API_VERSION = "0"


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class _Handler(BaseHTTPRequestHandler):
    server_version = "borg-core"
    sys_version = ""

    def log_message(self, fmt, *args):  # no request logging to stderr by default
        pass

    def _send(self, code: int, body: dict) -> None:
        data = json.dumps(body, sort_keys=True).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):  # noqa: N802
        url = urlsplit(self.path)
        q = {k: v[-1] for k, v in parse_qs(url.query).items()}
        reg: Registry = self.server.registry
        now = self.server.clock()
        with self.server.lock:
            if url.path == "/health":
                problems = reg.problems(now)
                return self._send(200, {"status": "degraded" if problems else "ok",
                                        "problems": problems, "api": API_VERSION})
            if url.path == "/v0/snapshot":
                return self._send(200, reg.snapshot(now))
            if url.path == "/v0/capabilities":
                unknown = set(q) - {"interface", "status", "available"}
                if unknown:
                    return self._send(400, {"error": f"unknown query: {', '.join(sorted(unknown))}"})
                if q.get("available", "0") not in ("0", "1"):
                    return self._send(400, {"error": "available must be 0 or 1"})
                return self._send(200, {"capabilities": reg.capabilities(
                    now, interface=q.get("interface"), status=q.get("status"),
                    available_only=q.get("available") == "1")})
        return self._send(404, {"error": "not found"})

    def _method_not_allowed(self):
        self._send(405, {"error": "read-only API"})

    do_POST = do_PUT = do_PATCH = do_DELETE = _method_not_allowed  # noqa: N815


class CoreServer:
    """Serve a registry read-only on loopback. `lock` must guard registry writes too."""

    def __init__(self, registry: Registry, host: str = "127.0.0.1", port: int = 0,
                 clock=time.monotonic, lock: threading.Lock | None = None):
        if not _is_loopback(host):
            raise ValueError(f"refusing to bind {host!r}: the core API is loopback-only "
                             "until authenticated access exists")
        self.httpd = ThreadingHTTPServer((host, port), _Handler)
        self.httpd.daemon_threads = True
        self.httpd.registry = registry
        self.httpd.clock = clock
        self.httpd.lock = lock or threading.Lock()
        self.lock = self.httpd.lock
        self._thread: threading.Thread | None = None

    @property
    def address(self) -> tuple[str, int]:
        return self.httpd.server_address[:2]

    def start(self) -> "CoreServer":
        self._thread = threading.Thread(target=self.httpd.serve_forever, name="borg-core-http",
                                        daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        if self._thread:
            self._thread.join(timeout=5)
