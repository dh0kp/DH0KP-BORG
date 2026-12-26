# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Read-only HTTP API for the core registry (#2). Standard library only.

GET /health            -> {"status": "ok"|"degraded", "problems": [...]}
GET /v0/snapshot       -> registry snapshot (borg.core.registry-snapshot 0.1)
GET /v0/capabilities   -> discovery; query: interface, status, available=1
GET /v0/gates          -> release-gate register (#17) and check() per gate
GET /v0/upstream       -> upstream registry (#46), compact
GET /ui/               -> read-only COMMAND DECK prototype (#49): exactly
                          index.html, deck.css and deck.js from the package
Requests whose Host header is not a loopback name get 421 (DNS rebinding).

Safety and exposure:
  * Read-only. There are no endpoints that register, change or command
    anything; every other method or path is answered 405/404.
  * Binds to loopback only. A non-loopback address is refused, because the
    API has no authentication yet (docs/CORE.md, open points).
"""
from __future__ import annotations

import ipaddress
import json
import pathlib
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from borg import release_gates, upstream

from .registry import Registry

API_VERSION = "0"
UI_DIR = pathlib.Path(__file__).resolve().parent / "ui"
# Whitelist: URL path -> (file name in UI_DIR, Content-Type). No part of the URL
# is ever used to build a file-system path.
_UI_FILES = {
    "/ui/": ("index.html", "text/html; charset=utf-8"),
    "/ui/index.html": ("index.html", "text/html; charset=utf-8"),
    "/ui/deck.css": ("deck.css", "text/css; charset=utf-8"),
    "/ui/deck.js": ("deck.js", "text/javascript; charset=utf-8"),
}
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
       "img-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
_SECURITY_HEADERS = (("Content-Security-Policy", CSP), ("X-Content-Type-Options", "nosniff"),
                     ("Referrer-Policy", "no-referrer"), ("Cache-Control", "no-store"))


def _is_loopback(host: str) -> bool:
    """True only for loopback addresses; a name counts only if every address
    it resolves to is loopback (guards against a tampered hosts file)."""
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        pass
    if host != "localhost":
        return False
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return False
    return bool(infos) and all(ipaddress.ip_address(i[4][0]).is_loopback for i in infos)


def _host_header_ok(value: str | None, port: int) -> bool:
    """Accept only loopback Host headers (DNS-rebinding protection)."""
    if not value:
        return False
    allowed = {"127.0.0.1", "localhost", "[::1]"}
    return value in allowed or value in {f"{h}:{port}" for h in allowed}


class _Handler(BaseHTTPRequestHandler):
    server_version = "borg-core"
    sys_version = ""

    def log_message(self, fmt, *args):  # no request logging to stderr by default
        pass

    def _send(self, code: int, body: dict) -> None:
        self._send_bytes(code, "application/json", json.dumps(body, sort_keys=True).encode())

    def _send_bytes(self, code: int, ctype: str, data: bytes) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        for k, v in _SECURITY_HEADERS:
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass  # client went away; nothing to clean up

    def _route(self) -> tuple[int, dict]:
        """Build the response under the lock; sending happens outside it, so a
        slow client cannot block heartbeats."""
        url = urlsplit(self.path)
        q = {k: v[-1] for k, v in parse_qs(url.query).items()}
        # Repository files, not registry state: built without the registry lock.
        if url.path == "/v0/gates":
            return 200, _gates_view(self.server.gates_path)
        if url.path == "/v0/upstream":
            return _upstream_view(self.server.upstream_path)
        reg: Registry = self.server.registry
        with self.server.lock:
            now = self.server.clock()
            if url.path == "/health":
                problems = reg.problems(now)
                return 200, {"status": "degraded" if problems else "ok",
                             "problems": problems, "api": API_VERSION}
            if url.path == "/v0/snapshot":
                return 200, reg.snapshot(now)
            if url.path == "/v0/capabilities":
                unknown = set(q) - {"interface", "status", "available"}
                if unknown:
                    return 400, {"error": f"unknown query: {', '.join(sorted(unknown))}"}
                if q.get("available", "0") not in ("0", "1"):
                    return 400, {"error": "available must be 0 or 1"}
                return 200, {"capabilities": reg.capabilities(
                    now, interface=q.get("interface"), status=q.get("status"),
                    available_only=q.get("available") == "1")}
        return 404, {"error": "not found"}

    def do_GET(self):  # noqa: N802
        if not _host_header_ok(self.headers.get("Host"), self.server.server_address[1]):
            return self._send(421, {"error": "Host header must be a loopback name"})
        path = urlsplit(self.path).path
        if path == "/ui" or path.startswith("/ui/"):
            return self._send_ui(path)
        self._send(*self._route())

    def _send_ui(self, path: str) -> None:
        entry = _UI_FILES.get(path)
        if entry is None:
            return self._send(404, {"error": "not found"})
        name, ctype = entry
        try:
            data = (UI_DIR / name).read_bytes()
        except OSError:
            return self._send(404, {"error": "not found"})
        self._send_bytes(200, ctype, data)

    def _method_not_allowed(self):
        self._send(405, {"error": "read-only API"})

    # Every method except GET is refused with 405, including HEAD and OPTIONS.
    do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = do_OPTIONS = do_TRACE = \
        do_CONNECT = _method_not_allowed  # noqa: N815


def _gates_view(path) -> dict:
    """Every mode x purpose with the fail-closed check() result. Read-only."""
    reg = release_gates.load(path)
    problems = ["register missing or unreadable"] if reg is None else release_gates.validate(reg)
    entries = {}
    if reg is not None and not problems:
        entries = {(g["mode"], g["purpose"]): g for g in reg["gates"]}
    gates = []
    for mode in release_gates.MODES:
        for purpose in release_gates.PURPOSES:
            # Never pass None: check() would then fall back to the default register.
            d = (release_gates.Decision(False, "register missing or unreadable") if reg is None
                 else release_gates.check(mode, purpose, reg))
            gates.append({"mode": mode, "purpose": purpose,
                          "status": entries.get((mode, purpose), {}).get("status", "unknown"),
                          "open": d.open, "reason": d.reason})
    return {"contract": "borg.core.gates-view", "version": "0.1",
            "register_valid": not problems, "problems": problems,
            "all_closed": not any(g["open"] for g in gates), "gates": gates}


def _upstream_view(path) -> tuple[int, dict]:
    try:
        reg = upstream.load(path)
    except (OSError, ValueError):
        return 503, {"error": "upstream registry missing or unreadable"}
    problems = upstream.validate(reg)
    if problems and problems[0].startswith("not a "):
        return 503, {"error": problems[0]}
    entries = []
    for e in reg["entries"]:
        if not isinstance(e, dict):
            continue
        lic = e.get("license") if isinstance(e.get("license"), dict) else {}
        entries.append({
            "id": e.get("id"), "name": e.get("name"), "area": e.get("area"),
            "issues": e.get("issues"), "status": e.get("status"),
            "canonical_url": e.get("canonical_url"),
            "license": lic.get("spdx_detected"), "license_verified": lic.get("verified") is True,
            "gpl3_compatible": lic.get("gpl3_compatible", "unassessed"),
            "integration": e.get("integration", "unassessed"),
            "pinned_version": e.get("pinned_version"),
            "evidence": sorted({x.get("kind") for x in e.get("evidence") or []
                                if isinstance(x, dict) and isinstance(x.get("kind"), str)}),
            "may_integrate": upstream.may_integrate(e)})
    return 200, {"contract": "borg.core.upstream-view", "version": "0.1",
                 "generated": reg.get("generated"), "problems": problems, "entries": entries}


class CoreServer:
    """Serve a registry read-only on loopback. `lock` must guard registry writes too."""

    def __init__(self, registry: Registry, host: str = "127.0.0.1", port: int = 0,
                 clock=time.monotonic, lock: threading.Lock | None = None,
                 gates_path=release_gates.DEFAULT_REGISTER,
                 upstream_path=upstream.DEFAULT_REGISTRY):
        if not _is_loopback(host):
            raise ValueError(f"refusing to bind {host!r}: the core API is loopback-only "
                             "until authenticated access exists")
        self.httpd = ThreadingHTTPServer((host, port), _Handler)
        self.httpd.daemon_threads = True
        self.httpd.registry = registry
        self.httpd.clock = clock
        self.httpd.lock = lock or threading.Lock()
        self.httpd.gates_path = gates_path
        self.httpd.upstream_path = upstream_path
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
