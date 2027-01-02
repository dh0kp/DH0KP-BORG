# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Read-only HTTP API for the core registry (#2). Standard library only.

GET /health            -> {"status": "ok"|"degraded", "problems": [...]}
GET /v0/snapshot       -> registry snapshot (borg.core.registry-snapshot 0.1)
GET /v0/capabilities   -> discovery; query: interface, status, available=1
GET /v0/gates          -> release-gate register (#17) and check() per gate
GET /v0/upstream       -> upstream registry (#46), compact
GET /v0/deck/modules   -> COMMAND DECK module manifest (borg.deck-modules 2, #49) with
                          the data status of each module (live/simulation/offline/planned)
GET /v0/deck/workspaces/radio -> RADIO workspace descriptor (borg.deck-workspace 1, #275)
GET /v0/deck/workspaces/log   -> LOG workspace descriptor (borg.deck-workspace 1, #275)
GET /v0/deck/workspaces/spectrum -> SPECTRUM workspace descriptor (borg.deck-workspace 1, #275)
GET /v0/radio          -> RADIO view (borg.core.radio-view 0.1, #275): rig state as
                          reported by the optional read-only rig backend, hf-tx
                          gates, every action disabled; no backend -> UNKNOWN/RX
GET /v0/log?limit=&offset=&call=&band=&mode=&path=&since=&until=&country=
                       -> LOG view (borg.core.log-view 0.4, #275): latest
                          logbook entries (read-only, mode=ro), counts and the
                          DXCC coverage from stored hints; limit
                          1..200; no logbook or unreadable -> available false
GET /v0/spectrum       -> SPECTRUM view (borg.core.spectrum-view 0.1, #275): one power
                          spectrum (<= 4096 bins) of the optional simulation source
                          (synthetic or recorded IQ file), source "simulation"; no
                          source or an error -> available false, UNAVAILABLE/RX
GET /v0/deck/workspaces/academy -> ACADEMY workspace descriptor (borg.deck-workspace 1, #52)
GET /v0/academy        -> ACADEMY view (borg.core.academy-view 0.2, #52): the shipped
                          training scenarios (contracts/academy-scenarios/), invalid
                          ones counted, not shown; demo run per scenario from the
                          reference action sets (reference/, borg.academy.reference v1;
                          stale when written for other scenario bytes); source
                          "simulation", nothing recorded; unreadable directory ->
                          available false
GET /v0/deck/workspaces/identity -> IDENTITY workspace descriptor (borg.deck-workspace 1, #275)
GET /v0/identity       -> IDENTITY view (borg.core.identity-view 0.1, #51): role counts,
                          live leases (no tokens, no sites) and registered training
                          sessions of the optional in-memory identity source; nothing
                          is changed or granted; no source or an error -> available false
GET /ui/               -> read-only COMMAND DECK prototype (#49): exactly
                          index.html, deck.css and deck.js from the package
Requests whose Host header is not a loopback name get 421 (DNS rebinding).
Only for GET, `allow_host` may name exactly one extra Host that a local
reverse proxy forwards (#24); node POSTs still need a loopback Host.
The UI and the manifest use only relative URLs, so a reverse proxy may serve the
core under a path prefix; it must strip the prefix and send a loopback Host
header (docs/COMMAND_DECK.md), or the operator names its one forwarded Host
with `allow_host` (`--allow-host`, GET only).

Only when the server is started with a NodeKeyring (borg.core.auth):
POST /v0/nodes/register   -> signed envelope, body {"type": "register", "manifest": {...}}
POST /v0/nodes/heartbeat  -> signed envelope, body {"type": "heartbeat", "module_ids": [...]}
A node may register and heartbeat only the module ids assigned to it in the
keyring. Without a keyring every POST stays 405.

Safety and exposure:
  * No endpoint commands anything: no PTT, no motion, no configuration.
    Every other method or path is answered 405/404.
  * Binds to loopback only. A non-loopback address is refused: there is no
    TLS and the read-only endpoints have no authentication (docs/CORE.md).
"""
from __future__ import annotations

import collections
import ipaddress
import re
import json
import logging
import pathlib
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from borg import release_gates, upstream
from borg.manifest import validate

from . import academy_view, deck, identity_view, log_view, radio_view, spectrum_view
from .auth import AuthError, Authenticator, CounterStore, NodeKeyring
from .registry import Health, Registry, RegistryError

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
_NODE_PATHS = {"/v0/nodes/register": "register", "/v0/nodes/heartbeat": "heartbeat"}
_log = logging.getLogger("borg.core.auth")
_log.addHandler(logging.NullHandler())  # the operator configures handlers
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


_HOST_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")


def check_allow_host(value: str) -> str:
    """Validate the one extra Host name a local reverse proxy may forward (#24).

    `NAME` or `NAME:PORT`, NAME a DNS name with at least two labels; no IP
    literal, no wildcard, no loopback name. Returned lower-case. Raises
    ValueError otherwise."""
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError("allow-host must be a non-empty name without spaces")
    name, sep, port = value.lower().partition(":")
    if sep and not (port.isdigit() and 0 < int(port) < 65536 and port == str(int(port))):
        raise ValueError("allow-host port must be 1..65535")
    labels = name.split(".")
    if len(name) > 253 or len(labels) < 2 or not all(_HOST_LABEL.fullmatch(l) for l in labels):
        raise ValueError("allow-host must be a DNS name with at least two labels")
    if labels[-1].isdigit():
        raise ValueError("allow-host must be a name, not an IP address")
    if name in {"localhost"} or name.endswith(".localhost"):
        raise ValueError("allow-host must not be a loopback name")
    return f"{name}{sep}{port}"


def _host_header_ok(value: str | None, port: int, extra: str | None = None) -> bool:
    """Accept loopback Host headers (DNS-rebinding protection) and, if set,
    exactly one extra name forwarded by a local reverse proxy (`extra`)."""
    if not value:
        return False
    allowed = {"127.0.0.1", "localhost", "[::1]"}
    if value in allowed or value in {f"{h}:{port}" for h in allowed}:
        return True
    return extra is not None and value.lower() == extra


class _Handler(BaseHTTPRequestHandler):
    server_version = "borg-core"
    sys_version = ""
    timeout = 10  # socket timeout: a stalled client cannot hold a handler thread forever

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
        if url.path == "/v0/deck/modules":
            return 200, self._deck_manifest()
        if url.path.startswith("/v0/deck/workspaces/"):
            ws = deck.WORKSPACES.get(url.path[len("/v0/deck/workspaces/"):])
            return (200, ws) if ws is not None else (404, {"error": "not found"})
        if url.path == "/v0/radio":
            # Read-only rig read (f, m, t) and image list outside the registry lock; fail safe
            # to UNKNOWN/RX and k1_image available false.
            return 200, radio_view.view(self.server.rig, _gates_view(self.server.gates_path),
                                        self.server.radio_images)
        if url.path == "/v0/log":
            # Read-only logbook read (mode=ro) outside the registry lock; fail safe to unavailable.
            try:
                limit, offset, flt = log_view.parse_query(q)
            except ValueError as e:
                return 400, {"error": str(e)}
            return 200, log_view.view(self.server.logbook, limit, offset, flt)
        if url.path == "/v0/spectrum":
            # Simulation source only, outside the registry lock; fail safe to unavailable.
            if q:
                return 400, {"error": f"unknown query: {', '.join(sorted(q))}"}
            return 200, spectrum_view.view(self.server.spectrum)
        if url.path == "/v0/academy":
            # Repository scenario files, replayed in memory only; fail safe to unavailable.
            if q:
                return 400, {"error": f"unknown query: {', '.join(sorted(q))}"}
            return 200, academy_view.view(self.server.academy_dir,
                                          academy_view.load_demos(self.server.academy_reference_dir))
        if url.path == "/v0/identity":
            # In-memory identity state, read only (LeaseManager.snapshot); fail safe to unavailable.
            if q:
                return 400, {"error": f"unknown query: {', '.join(sorted(q))}"}
            return 200, identity_view.view(self.server.identity)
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

    def _deck_manifest(self) -> dict:
        """Module manifest with the data status derived from what each source
        answers now (one read per source, the same reads as the views)."""
        srv = self.server
        up_code, up = _upstream_view(srv.upstream_path)
        gates = _gates_view(srv.gates_path)
        radio = radio_view.view(srv.rig, gates, srv.radio_images)  # no rig backend: no read
        log = log_view.view(srv.logbook, 1, 0)
        spectrum = spectrum_view.view(srv.spectrum)
        identity = identity_view.view(srv.identity)  # no source: no read
        with srv.lock:
            snapshot = srv.registry.snapshot(srv.clock())
            authenticated = set(srv.node_modules)
        # state (version 1 meaning): ASSIMILATION offline when its source cannot be read
        # (same test as /v0/upstream), RADIO when no rig backend is configured, LOG and
        # SPECTRUM and IDENTITY when their source gives nothing.
        offline = set() if up_code == 200 else {"assimilation"}
        if srv.rig is None:
            offline.add("radio")
        if not log["available"]:
            offline.add("log")
        if not spectrum["available"]:
            offline.add("spectrum-dsp")
        if not identity["available"]:
            offline.add("identity")
        observations = {
            "nodes-system": deck.nodes_observation(snapshot, authenticated),
            "release-gates": deck.gates_observation(gates),
            "assimilation": deck.assimilation_observation(up_code, up),
            "radio": deck.radio_observation(radio),
            "log": deck.log_observation(log),
            "spectrum-dsp": deck.spectrum_observation(spectrum),
            "identity": deck.identity_observation(identity),
        }
        return deck.manifest(offline, observations, srv.rx_monitor_url, radio["k1_image"],
                             academy_view.view(srv.academy_dir,
                                               academy_view.load_demos(srv.academy_reference_dir)))

    def do_GET(self):  # noqa: N802
        if not _host_header_ok(self.headers.get("Host"), self.server.server_address[1],
                               self.server.allow_host):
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

    # -- authenticated node messages (only with a keyring) -----------------
    def do_POST(self):  # noqa: N802
        auth: Authenticator | None = self.server.auth
        kind = _NODE_PATHS.get(urlsplit(self.path).path)
        if auth is None or kind is None:
            return self._method_not_allowed()  # unchanged behaviour
        if not _host_header_ok(self.headers.get("Host"), self.server.server_address[1]):
            return self._send(421, {"error": "Host header must be a loopback name"})
        try:
            raw = self._read_body(auth.max_body)
            v = auth.verify(raw)
        except AuthError as e:
            return self._reject(e)
        code, body = self._node_message(kind, v)
        self._send(code, body)

    def _reject(self, e: AuthError):
        # Internal reason only: no node id, key, MAC or other client data.
        self.server.auth_rejections.append(e.reason)
        _log.warning("node message rejected: %s", e.reason)
        self._send(e.status, {"error": str(e)})

    def _read_body(self, limit: int) -> bytes:
        """Content-Length is mandatory and bounded; an oversized or chunked body is
        never read. A bounded body is read before the Content-Type is judged, so
        the client always gets the answer (no reset on unread data)."""
        if self.headers.get("Transfer-Encoding") is not None:
            self.close_connection = True
            raise AuthError("transfer-encoding", 400)
        cl = self.headers.get_all("Content-Length") or []
        if len(cl) != 1 or not (cl[0].isascii() and cl[0].isdigit()):
            self.close_connection = True
            raise AuthError("content-length", 400)
        n = int(cl[0])
        if n > limit:
            self.close_connection = True
            raise AuthError("size", 400)
        try:
            raw = self.rfile.read(n)
        except OSError:
            raw = b""
        if len(raw) != n:
            self.close_connection = True
            raise AuthError("short-body", 400)
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype != "application/json":
            raise AuthError("content-type", 400)
        return raw

    def _node_message(self, kind: str, v) -> tuple[int, dict]:
        """Checks that need no registry state run before the lock; only the
        registry write happens under it."""
        body = v.body
        owned = v.modules
        if body.get("type") != kind:
            return self._post_auth_reject(400, "type-mismatch", "bad request")
        if kind == "register":
            m = body.get("manifest")
            if set(body) != {"type", "manifest"} or not isinstance(m, dict):
                return self._post_auth_reject(400, "format", "bad request")
            module = m.get("module")
            mid = module.get("id") if isinstance(module, dict) else None
            if not isinstance(mid, str) or mid not in owned:
                return self._post_auth_reject(403, "foreign-module", "forbidden")
            errors = validate(m)
            if errors:
                return 400, {"error": "invalid manifest", "errors": errors}
            with self.server.lock:
                try:
                    self.server.registry.register(m, self.server.clock())
                except RegistryError as e:
                    return 409, {"error": str(e)}
                self.server.node_modules.add(mid)  # registered by an authenticated node
            return 200, {"ok": True, "module": mid}
        ids = body.get("module_ids")
        if (not set(body) <= {"type", "module_ids", "health"} or not isinstance(ids, list) or not ids
                or not all(isinstance(i, str) for i in ids) or len(set(ids)) != len(ids)
                or not isinstance(body.get("health", {}), dict)):
            return self._post_auth_reject(400, "format", "bad request")
        if not set(ids) <= owned:
            return self._post_auth_reject(403, "foreign-module", "forbidden")
        reg: Registry = self.server.registry
        with self.server.lock:
            now = self.server.clock()
            if any(reg.health(i, now) is Health.UNKNOWN for i in ids):
                return 409, {"error": "module not registered"}
            for i in ids:  # all-or-nothing: every id was checked above
                reg.heartbeat(i, now)
        return 200, {"ok": True, "modules": ids}

    def _post_auth_reject(self, code: int, reason: str, msg: str) -> tuple[int, dict]:
        self.server.auth_rejections.append(reason)
        _log.warning("node message rejected: %s", reason)
        return code, {"error": msg}

    # Every other method is refused with 405, including HEAD and OPTIONS.
    do_PUT = do_PATCH = do_DELETE = do_HEAD = do_OPTIONS = do_TRACE = \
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
    """Serve a registry on loopback. `lock` must guard registry writes too.

    With `keyring` (borg.core.auth.NodeKeyring) the two authenticated node
    endpoints are enabled; `counters` (CounterStore) persists replay counters
    across restarts, `wall_clock` and `max_skew_s` bound the timestamp.

    `rig` (borg.core.radio_view.RigReader or None) is the read-only rig backend
    of GET /v0/radio; without it the RADIO view shows UNKNOWN/RX.

    `radio_images` (borg.core.k1_images.ImageDir or None) is the read-only K1
    clone image directory of the RADIO view (`k1_image`); without it
    `k1_image` reports available false.

    `logbook` (borg.core.log_view.LogReader or None) is the read-only logbook
    of GET /v0/log; without it the LOG view reports available false.

    `spectrum` (borg.core.spectrum_view.SyntheticSpectrum, IqFileSpectrum or
    None) is the simulation source of GET /v0/spectrum; without it the
    SPECTRUM view reports available false.

    `academy_dir` (default: the shipped contracts/academy-scenarios/) is the
    scenario directory of GET /v0/academy; when it cannot be read the ACADEMY
    view reports available false.

    `academy_reference_dir` (default: contracts/academy-scenarios/reference/, None
    for none) holds the reference action sets (borg.academy.reference v1) that
    the ACADEMY view replays in memory as demo runs; a reference written for
    other scenario bytes is shown stale and not run.

    `identity` (borg.core.identity_view.IdentitySource or None) is the in-memory
    identity state of GET /v0/identity; without it the IDENTITY view reports
    available false. The view only reads it.

    `allow_host` (`NAME` or `NAME:PORT`, checked with check_allow_host) is one
    extra Host header accepted for GET requests, for a local reverse proxy
    such as a tailnet HTTPS front end that forwards its own name. The bind
    stays loopback; node POSTs still need a loopback Host. Default: none.

    `rx_monitor_url` (an http or https URL without credentials, checked with
    borg.core.deck.check_link_url) is the RX Monitor link of the module
    manifest; the core never requests it."""

    def __init__(self, registry: Registry, host: str = "127.0.0.1", port: int = 0,
                 clock=time.monotonic, lock: threading.Lock | None = None,
                 gates_path=release_gates.DEFAULT_REGISTER,
                 upstream_path=upstream.DEFAULT_REGISTRY, *,
                 keyring: NodeKeyring | None = None, counters: CounterStore | None = None,
                 wall_clock=time.time, max_skew_s: float = 30.0, rig=None,
                 logbook=None, spectrum=None, rx_monitor_url: str | None = None,
                 radio_images=None, academy_dir=academy_view.scenario.SCENARIO_DIR,
                 academy_reference_dir=academy_view.reference.REFERENCE_DIR,
                 identity=None, allow_host: str | None = None):
        if not _is_loopback(host):
            raise ValueError(f"refusing to bind {host!r}: the core API is loopback-only "
                             "until authenticated access exists")
        # The RX Monitor link of the manifest: checked before the socket is opened,
        # shown as a plain link, never read or proxied by the core.
        if identity is not None and not isinstance(identity, identity_view.IdentitySource):
            raise TypeError("identity must be an identity_view.IdentitySource or None")
        rx_url = deck.check_link_url(rx_monitor_url) if rx_monitor_url is not None else None
        extra_host = check_allow_host(allow_host) if allow_host is not None else None
        self.httpd = ThreadingHTTPServer((host, port), _Handler)
        self.httpd.daemon_threads = True
        self.httpd.registry = registry
        self.httpd.clock = clock
        self.httpd.lock = lock or threading.Lock()
        self.httpd.gates_path = gates_path
        self.httpd.upstream_path = upstream_path
        self.httpd.rig = rig
        self.httpd.radio_images = radio_images
        self.httpd.logbook = logbook
        self.httpd.spectrum = spectrum
        self.httpd.academy_dir = academy_dir
        self.httpd.academy_reference_dir = academy_reference_dir
        self.httpd.identity = identity
        self.httpd.rx_monitor_url = rx_url
        self.httpd.allow_host = extra_host  # GET only; node POSTs stay loopback-Host only
        self.httpd.node_modules = set()  # module ids registered by authenticated nodes
        self.httpd.auth = (Authenticator(keyring, counters, max_skew_s=max_skew_s,
                                         wall_clock=wall_clock) if keyring is not None else None)
        self.httpd.auth_rejections = collections.deque(maxlen=256)  # internal reasons only
        self.auth = self.httpd.auth
        self.auth_rejections = self.httpd.auth_rejections
        self.lock = self.httpd.lock
        self._thread: threading.Thread | None = None

    @property
    def address(self) -> tuple[str, int]:
        return self.httpd.server_address[:2]

    def start(self, poll_interval_s: float = 0.5) -> "CoreServer":
        """Serve in a daemon thread. stop() waits up to poll_interval_s for the
        serve loop; tests pass a shorter one (#302)."""
        self._thread = threading.Thread(target=self.httpd.serve_forever, name="borg-core-http",
                                        kwargs={"poll_interval": poll_interval_s}, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        if self._thread:
            self._thread.join(timeout=5)
