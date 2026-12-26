# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Per-node message authentication for the core API (#2). Standard library only.

A node sends an envelope

    {"node_id": "BORG-NODE-01", "counter": 17, "timestamp": 1767225600,
     "body": {...}, "mac": "<64 lowercase hex>"}

with mac = HMAC-SHA256(key, DOMAIN + canonical({node_id, counter, timestamp, body})),
canonical = json.dumps(sort_keys=True, separators=(",", ":"), ensure_ascii=True).

The core accepts it only if the node is in the keyring, the MAC matches
(hmac.compare_digest), the timestamp is within +-max_skew_s of the core's wall
clock and the counter is strictly greater than the last accepted counter of
that node. An authenticated counter is consumed even if the body is then
rejected (same rule as N15 in docs/NODE.md), so a rejected message cannot be
replayed later.

Keys are loaded from a local file outside the repository (mode 0600, owned by
the current user). They are never logged, never returned and never shown by
repr(). Every rejection carries an internal `reason` for tests and logs; the
HTTP layer answers only a generic 400/401.

This authenticates registration and heartbeats only. It is not an
authorization to key a transmitter or move a motor; no such endpoint exists.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
import pathlib
import stat
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from borg.manifest import MODULE_ID

DOMAIN = b"borg.core.node-envelope/0\n"   # domain separation from other MACs (e.g. N15 config)
KEYRING_FORMAT = "borg.core.node-keys"
COUNTERS_FORMAT = "borg.core.node-counters"
FORMAT_VERSION = "0.1"
MAX_BODY = 64 * 1024          # bytes, whole HTTP body / envelope
MAX_FILE = 1024 * 1024        # keyring / counter file size limit
MIN_KEY_BYTES = 16
MAX_COUNTER = 2 ** 63 - 1
DEFAULT_MAX_SKEW_S = 30.0
_ENVELOPE_KEYS = frozenset({"node_id", "counter", "timestamp", "body", "mac"})
# Dummy key so that an unknown node costs the same HMAC computation as a known one.
_DUMMY_KEY = b"\x00" * 32
# Repository root when running from a source checkout (src/borg/core/auth.py).
_REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]


class KeyringError(Exception):
    """Keyring or counter file refused. Messages never contain key material."""


class AuthError(Exception):
    """Message rejected. `reason` is internal (tests/logs); `status` is 400 or 401."""

    def __init__(self, reason: str, status: int = 401):
        super().__init__("bad request" if status == 400 else "unauthorized")
        self.reason = reason
        self.status = status


# -- files ----------------------------------------------------------------
def _inside_repo(path: pathlib.Path) -> bool:
    if not (_REPO_ROOT / ".git").exists():
        return False
    try:
        path.resolve().relative_to(_REPO_ROOT)
        return True
    except ValueError:
        return False


def _read_private(path, what: str, missing_ok: bool = False) -> bytes | None:
    """Read a regular file that only its owner (the current user) can access."""
    p = pathlib.Path(path)
    if _inside_repo(p):
        raise KeyringError(f"{what}: must be outside the repository")
    try:
        fd = os.open(p, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0))
    except FileNotFoundError:
        if missing_ok:
            return None
        raise KeyringError(f"{what}: not found") from None
    except OSError:
        raise KeyringError(f"{what}: cannot open (symlinks are refused)") from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise KeyringError(f"{what}: not a regular file")
        if st.st_mode & 0o077:
            raise KeyringError(f"{what}: mode {stat.S_IMODE(st.st_mode):04o}, must be 0600")
        if hasattr(os, "geteuid") and st.st_uid != os.geteuid():
            raise KeyringError(f"{what}: not owned by the current user")
        if st.st_size > MAX_FILE:
            raise KeyringError(f"{what}: larger than {MAX_FILE} bytes")
        with os.fdopen(fd, "rb") as f:
            fd = None
            return f.read(MAX_FILE + 1)
    finally:
        if fd is not None:
            os.close(fd)


def _parse_json(raw: bytes):
    """Strict JSON: UTF-8, no duplicate keys, no NaN/Infinity. Too deep nesting
    is a ValueError too, so every caller fails the same way."""
    def pairs(items):
        d = {}
        for k, v in items:
            if k in d:
                raise ValueError("duplicate key")
            d[k] = v
        return d

    def no_constants(_):
        raise ValueError("non-finite number")

    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=pairs, parse_constant=no_constants)
    except RecursionError:
        raise ValueError("nested too deeply") from None


@dataclass(frozen=True)
class _Entry:
    key: bytes = field(repr=False)
    modules: frozenset


class NodeKeyring:
    """node_id -> (secret key, module ids the node may register/heartbeat).

    File format (JSON, mode 0600, outside the repository):

        {"format": "borg.core.node-keys", "version": "0.1",
         "nodes": {"BORG-NODE-01": {"key_hex": "<hex, >= 16 bytes, 32 recommended>",
                                    "modules": ["BORG-GUARD-NODE-01"]}}}

    The node id itself is always one of its modules. A module id may belong to
    one node only.
    """

    def __init__(self, entries: dict):
        """entries: {node_id: (key_bytes, iterable_of_extra_module_ids)}."""
        nodes: dict[str, _Entry] = {}
        owner: dict[str, str] = {}
        for node_id, (key, modules) in entries.items():
            if not (isinstance(node_id, str) and MODULE_ID.fullmatch(node_id)):
                raise KeyringError("keyring: node id must match " + MODULE_ID.pattern)
            if not isinstance(key, (bytes, bytearray)) or len(key) < MIN_KEY_BYTES:
                raise KeyringError(f"keyring: {node_id}: key must be >= {MIN_KEY_BYTES} bytes")
            mods = {node_id}
            for m in modules or ():
                if not (isinstance(m, str) and MODULE_ID.fullmatch(m)):
                    raise KeyringError(f"keyring: {node_id}: module id must match {MODULE_ID.pattern}")
                mods.add(m)
            for m in mods:
                if owner.setdefault(m, node_id) != node_id:
                    raise KeyringError(f"keyring: module {m} assigned to more than one node")
            nodes[node_id] = _Entry(bytes(key), frozenset(mods))
        self._nodes = nodes

    @classmethod
    def load(cls, path) -> "NodeKeyring":
        raw = _read_private(path, "keyring")
        try:
            doc = _parse_json(raw)
        except (UnicodeDecodeError, ValueError, RecursionError):
            raise KeyringError("keyring: not valid JSON") from None
        if not (isinstance(doc, dict) and doc.get("format") == KEYRING_FORMAT
                and doc.get("version") == FORMAT_VERSION and isinstance(doc.get("nodes"), dict)
                and set(doc) == {"format", "version", "nodes"}):
            raise KeyringError(f"keyring: expected {KEYRING_FORMAT} {FORMAT_VERSION}")
        entries = {}
        for node_id, e in doc["nodes"].items():
            if not (isinstance(e, dict) and set(e) <= {"key_hex", "modules"}
                    and isinstance(e.get("key_hex"), str)
                    and isinstance(e.get("modules", []), list)):
                raise KeyringError("keyring: each node needs key_hex and optional modules")
            try:
                key = bytes.fromhex(e["key_hex"])
            except ValueError:
                raise KeyringError("keyring: key_hex is not hex") from None
            entries[node_id] = (key, e.get("modules", []))
        return cls(entries)

    def __repr__(self) -> str:
        return f"NodeKeyring({len(self._nodes)} nodes)"

    __str__ = __repr__

    def __contains__(self, node_id) -> bool:
        return node_id in self._nodes

    def __len__(self) -> int:
        return len(self._nodes)

    def node_ids(self) -> list[str]:
        return sorted(self._nodes)

    def modules_of(self, node_id: str) -> frozenset:
        e = self._nodes.get(node_id)
        return e.modules if e is not None else frozenset()

    def _key(self, node_id: str) -> bytes | None:
        e = self._nodes.get(node_id)
        return e.key if e is not None else None


class CounterStore:
    """Last accepted counter per node. With `path`, every accepted counter is
    written (atomically, mode 0600) before the message takes effect, so a core
    restart does not reopen the replay window. Without `path` it is in memory
    only: after a restart any counter > 0 is accepted again and replay is
    bounded only by the timestamp window (max_skew_s)."""

    def __init__(self, path=None):
        self.path = pathlib.Path(path) if path is not None else None
        self._c: dict[str, int] = {}
        if self.path is not None:
            raw = _read_private(self.path, "counter store", missing_ok=True)
            if raw is not None:
                try:
                    doc = _parse_json(raw)
                except (UnicodeDecodeError, ValueError):
                    raise KeyringError("counter store: not valid JSON") from None
                ok = (isinstance(doc, dict) and doc.get("format") == COUNTERS_FORMAT
                      and doc.get("version") == FORMAT_VERSION and isinstance(doc.get("counters"), dict)
                      and all(isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= MAX_COUNTER
                              for v in doc["counters"].values()))
                if not ok:
                    raise KeyringError(f"counter store: expected {COUNTERS_FORMAT} {FORMAT_VERSION}")
                self._c = dict(doc["counters"])

    @property
    def persistent(self) -> bool:
        return self.path is not None

    def get(self, node_id: str) -> int:
        return self._c.get(node_id, 0)

    def put(self, node_id: str, counter: int) -> None:
        new = dict(self._c)
        new[node_id] = counter
        if self.path is not None:
            data = json.dumps({"format": COUNTERS_FORMAT, "version": FORMAT_VERSION,
                               "counters": new}, sort_keys=True).encode()
            tmp = self.path.with_name(self.path.name + ".tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600)
            try:
                os.write(fd, data)
                os.fsync(fd)
            finally:
                os.close(fd)
            os.replace(tmp, self.path)
        self._c = new


# -- envelope ---------------------------------------------------------------
def canonical(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                      allow_nan=False).encode("ascii")


def compute_mac(key: bytes, node_id: str, counter: int, timestamp: int, body: dict) -> str:
    data = DOMAIN + canonical({"node_id": node_id, "counter": counter, "timestamp": timestamp,
                               "body": body})
    return hmac.new(key, data, hashlib.sha256).hexdigest()


def sign(node_id: str, key: bytes, counter: int, body: dict, now: float) -> dict:
    """Client helper: build a signed envelope. `now` is wall-clock seconds."""
    ts = int(now)
    return {"node_id": node_id, "counter": counter, "timestamp": ts, "body": body,
            "mac": compute_mac(key, node_id, counter, ts, body)}


def _is_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


@dataclass(frozen=True)
class Verified:
    node_id: str
    counter: int
    body: dict
    # Module ids of the node in the keyring that verified the MAC, so a reload
    # between verification and use cannot mix two keyrings.
    modules: frozenset = frozenset()


class Authenticator:
    """Verifies envelopes. Thread-safe: check-and-consume of the counter is atomic."""

    def __init__(self, keyring: NodeKeyring, counters: CounterStore | None = None, *,
                 max_skew_s: float = DEFAULT_MAX_SKEW_S, wall_clock=time.time,
                 max_body: int = MAX_BODY):
        if not isinstance(keyring, NodeKeyring):
            raise TypeError("keyring must be a NodeKeyring")
        if not (math.isfinite(max_skew_s) and max_skew_s > 0):
            raise ValueError("max_skew_s must be > 0")
        self.keyring = keyring
        self.counters = counters if counters is not None else CounterStore()
        self.max_skew_s = float(max_skew_s)
        self.wall_clock = wall_clock
        self.max_body = max_body
        self._lock = threading.Lock()

    def __repr__(self) -> str:
        return f"Authenticator({self.keyring!r}, persistent_counters={self.counters.persistent})"

    def replace_keyring(self, keyring: NodeKeyring) -> None:
        """Key rotation and revocation without a restart: messages verified after
        this call use the new keyring. Replay counters are kept per node id."""
        if not isinstance(keyring, NodeKeyring):
            raise TypeError("keyring must be a NodeKeyring")
        self.keyring = keyring

    def verify(self, raw: bytes) -> Verified:
        if not isinstance(raw, (bytes, bytearray)) or len(raw) > self.max_body:
            raise AuthError("size", 400)
        try:
            env = _parse_json(bytes(raw))
        except (UnicodeDecodeError, ValueError, RecursionError):
            raise AuthError("format", 400) from None
        if not (isinstance(env, dict) and set(env) == _ENVELOPE_KEYS
                and isinstance(env["node_id"], str) and _is_int(env["counter"])
                and 0 < env["counter"] <= MAX_COUNTER and _is_int(env["timestamp"])
                and isinstance(env["body"], dict) and isinstance(env["mac"], str)
                and len(env["mac"]) == 64):
            raise AuthError("format", 400)
        node_id, counter, ts, body = env["node_id"], env["counter"], env["timestamp"], env["body"]
        kr = self.keyring                 # one keyring for this whole verification
        key = kr._key(node_id)
        try:
            expected = compute_mac(key if key is not None else _DUMMY_KEY, node_id, counter, ts, body)
        except (ValueError, TypeError):
            raise AuthError("format", 400) from None
        mac_ok = hmac.compare_digest(expected.encode("ascii"), env["mac"].encode("utf-8", "replace"))
        if key is None:
            raise AuthError("unknown-node")
        if not mac_ok:
            raise AuthError("mac")
        if not abs(ts - self.wall_clock()) <= self.max_skew_s:
            raise AuthError("timestamp")
        with self._lock:
            if counter <= self.counters.get(node_id):
                raise AuthError("replay")
            try:
                self.counters.put(node_id, counter)
            except OSError:
                raise AuthError("counter-store", 401) from None  # fail closed
        return Verified(node_id, counter, body, kr.modules_of(node_id))


# -- client -----------------------------------------------------------------
class NodeClient:
    """Signs Node.outbox register/heartbeat messages and POSTs them to a core on
    loopback. The counter starts at the wall clock in milliseconds, so a
    restarted client stays above the core's persisted counter."""

    _PATHS = {"register": "/v0/nodes/register", "heartbeat": "/v0/nodes/heartbeat"}

    def __init__(self, node_id: str, key: bytes, base_url: str, *, wall_clock=time.time,
                 counter: int | None = None, timeout: float = 5.0):
        u = urlsplit(base_url)
        host = u.hostname or ""
        if u.scheme != "http" or host not in ("127.0.0.1", "::1", "localhost"):
            raise ValueError("NodeClient talks to a loopback core only")
        self.node_id = node_id
        self._key = bytes(key)
        self.base_url = base_url.rstrip("/")
        self.wall_clock = wall_clock
        self.counter = counter if counter is not None else int(wall_clock() * 1000)
        self.timeout = timeout
        # No proxies: loopback traffic must never be handed to an HTTP proxy.
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def __repr__(self) -> str:
        return f"NodeClient({self.node_id!r}, {self.base_url!r})"

    def envelope(self, body: dict) -> dict:
        self.counter = max(self.counter + 1, int(self.wall_clock() * 1000))
        return sign(self.node_id, self._key, self.counter, body, self.wall_clock())

    def post(self, body: dict) -> tuple[int, dict]:
        path = self._PATHS.get(body.get("type"))
        if path is None:
            raise ValueError("only register and heartbeat messages are sent")
        data = canonical(self.envelope(body))
        req = urllib.request.Request(self.base_url + path, data=data, method="POST",
                                     headers={"Content-Type": "application/json"})
        try:
            with self._opener.open(req, timeout=self.timeout) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def flush(self, node) -> list[tuple[int, dict]]:
        """Send and remove register/heartbeat messages from node.outbox in order.
        Other messages (e.g. telemetry) stay in the outbox."""
        results, keep, pending = [], [], list(node.outbox)
        try:
            while pending:
                msg = pending[0]
                if isinstance(msg, dict) and msg.get("type") in self._PATHS:
                    results.append(self.post(msg))
                else:
                    keep.append(msg)
                pending.pop(0)
        finally:
            node.outbox[:] = keep + pending  # unsent messages stay (e.g. core unreachable)
        return results
