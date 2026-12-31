# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Authenticated node registration and heartbeats (#2). Loopback only, simulated
nodes, no hardware, no RF. Keyring files live in temporary directories only."""
import http.client
import json
import os
import pathlib
import signal
import subprocess
import sys
import tempfile
import threading
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg.core import Registry  # noqa: E402
from borg.core.auth import (MAX_BODY, AuthError, Authenticator, CounterStore,  # noqa: E402
                            KeyringError, NodeClient, NodeKeyring, canonical, sign)
from borg.core.http import CSP, CoreServer  # noqa: E402
from borg.node import Node, NodeConfig  # noqa: E402

# TEST DOUBLES ONLY: public, obviously fake keys. Never use them anywhere else.
TEST_KEY = b"test-only-key-not-a-secret"
OTHER_TEST_KEY = b"other-test-only-key-not-a-secret"
NODE, GUARD = "BORG-NODE-01", "BORG-GUARD-NODE-01"
OTHER = "BORG-NODE-02"
DATE = "2026-01-01"
T0 = 1_767_225_600  # wall clock used by fake clocks (2026-01-01T00:00:00Z)
SECRETS = (TEST_KEY, TEST_KEY.hex().encode(), OTHER_TEST_KEY, OTHER_TEST_KEY.hex().encode())


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


def write_keyring(directory, mode=0o600, nodes=None):
    nodes = nodes or {NODE: {"key_hex": TEST_KEY.hex(), "modules": [GUARD]},
                      OTHER: {"key_hex": OTHER_TEST_KEY.hex()}}
    p = pathlib.Path(directory) / "node-keys.json"
    p.write_text(json.dumps({"format": "borg.core.node-keys", "version": "0.1", "nodes": nodes}))
    os.chmod(p, mode)
    return p


def make_node(link=lambda now: True):
    cfg = NodeConfig(watchdog_s=60.0, heartbeat_interval_s=2.0, host_timeout_s=60.0)  # coarse test ticks
    return Node(NODE, "audio-ptt", link, 0.0, config=cfg, nvs={"provisioned": True},
                evidence_date=DATE)


def assert_no_secret(tc, data):
    if isinstance(data, str):
        data = data.encode()
    for s in SECRETS:
        tc.assertNotIn(s, data)


class TmpDirCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = pathlib.Path(self._tmp.name)


class KeyringTests(TmpDirCase):
    def test_load_and_modules(self):
        kr = NodeKeyring.load(write_keyring(self.dir))
        self.assertEqual(kr.node_ids(), [NODE, OTHER])
        self.assertEqual(kr.modules_of(NODE), {NODE, GUARD})
        self.assertEqual(kr.modules_of(OTHER), {OTHER})
        self.assertEqual(kr.modules_of("BORG-NOPE"), frozenset())

    def test_mode_0644_refused(self):
        for mode in (0o644, 0o640, 0o604, 0o660):
            with self.subTest(mode=oct(mode)), self.assertRaises(KeyringError) as cm:
                NodeKeyring.load(write_keyring(self.dir, mode=mode))
            self.assertIn("0600", str(cm.exception))

    def test_symlink_missing_and_bad_content_refused(self):
        real = write_keyring(self.dir)
        link = self.dir / "link.json"
        link.symlink_to(real)
        bad = [{"format": "x", "version": "0.1", "nodes": {}},
               {"format": "borg.core.node-keys", "version": "0.1",
                "nodes": {NODE: {"key_hex": "zz" + TEST_KEY.hex()}}},
               {"format": "borg.core.node-keys", "version": "0.1",
                "nodes": {NODE: {"key_hex": "00" * 8}}},           # too short
               {"format": "borg.core.node-keys", "version": "0.1",
                "nodes": {NODE: {"key_hex": TEST_KEY.hex(), "modules": [OTHER]},
                          OTHER: {"key_hex": OTHER_TEST_KEY.hex()}}},  # module owned twice
               {"format": "borg.core.node-keys", "version": "0.1",
                "nodes": {"node-01": {"key_hex": TEST_KEY.hex()}}}]
        with self.assertRaises(KeyringError):
            NodeKeyring.load(link)
        with self.assertRaises(KeyringError):
            NodeKeyring.load(self.dir / "missing.json")
        for i, doc in enumerate(bad):
            p = self.dir / f"bad{i}.json"
            p.write_text(json.dumps(doc))
            os.chmod(p, 0o600)
            with self.subTest(i=i), self.assertRaises(KeyringError) as cm:
                NodeKeyring.load(p)
            assert_no_secret(self, str(cm.exception))
        dup = self.dir / "dup.json"
        dup.write_text('{"format": "borg.core.node-keys", "version": "0.1", "nodes": {}, "nodes": {}}')
        os.chmod(dup, 0o600)
        with self.assertRaises(KeyringError):
            NodeKeyring.load(dup)

    @unittest.skipUnless((ROOT / ".git").exists(), "needs a source checkout")
    def test_keyring_inside_repository_refused(self):
        with self.assertRaises(KeyringError) as cm:
            NodeKeyring.load(ROOT / "node-keys.json")  # never created: refused before open
        self.assertIn("outside the repository", str(cm.exception))

    def test_repr_hides_keys(self):
        kr = NodeKeyring.load(write_keyring(self.dir))
        auth = Authenticator(kr)
        client = NodeClient(NODE, TEST_KEY, "http://127.0.0.1:1")
        for obj in (kr, auth, client, kr._nodes[NODE]):
            assert_no_secret(self, repr(obj))
            assert_no_secret(self, str(obj))

    def test_client_refuses_non_loopback(self):
        for url in ("http://example.invalid/", "https://127.0.0.1/", "http://10.0.0.1/"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                NodeClient(NODE, TEST_KEY, url)


class VerifyTests(TmpDirCase):
    def setUp(self):
        super().setUp()
        self.kr = NodeKeyring.load(write_keyring(self.dir))
        self.wall = Clock(T0)
        self.auth = Authenticator(self.kr, wall_clock=self.wall, max_skew_s=30)

    def env(self, counter=1, node=NODE, key=TEST_KEY, ts=None, body=None):
        return canonical(sign(node, key, counter, body or {"type": "heartbeat", "module_ids": [node]},
                              T0 if ts is None else ts))

    def reason(self, raw, auth=None):
        with self.assertRaises(AuthError) as cm:
            (auth or self.auth).verify(raw)
        return cm.exception.reason, cm.exception.status, str(cm.exception)

    def test_valid(self):
        v = self.auth.verify(self.env())
        self.assertEqual((v.node_id, v.counter, v.body["type"]), (NODE, 1, "heartbeat"))

    def test_rejections(self):
        self.auth.verify(self.env(counter=5))
        tampered = json.loads(self.env(counter=6))
        tampered["body"]["module_ids"] = [GUARD]
        cases = {
            "mac": self.env(counter=7, key=OTHER_TEST_KEY),
            "replay": self.env(counter=5),
            "replay-lower": self.env(counter=4),
            "old": self.env(counter=8, ts=T0 - 31),
            "future": self.env(counter=9, ts=T0 + 31),
            "unknown": self.env(node="BORG-NODE-99"),
            "tampered": canonical(tampered),
        }
        expect = {"mac": "mac", "replay": "replay", "replay-lower": "replay", "old": "timestamp",
                  "future": "timestamp", "unknown": "unknown-node", "tampered": "mac"}
        for name, raw in cases.items():
            with self.subTest(case=name):
                self.assertEqual(self.reason(raw), (expect[name], 401, "unauthorized"))
        self.assertEqual(self.auth.verify(self.env(counter=10, ts=T0 + 30)).counter, 10)

    def test_format_and_size(self):
        big = b'{"x": "' + b"a" * MAX_BODY + b'"}'
        self.assertEqual(self.reason(big), ("size", 400, "bad request"))
        good = json.loads(self.env())
        for name, raw in {
            "not-json": b"{", "not-utf8": b"\xff", "list": b"[]",
            "nan": self.env().replace(b'"counter":1', b'"counter":NaN'),
            "extra": canonical(dict(good, extra=1)),
            "missing": canonical({k: v for k, v in good.items() if k != "mac"}),
            "bool-counter": canonical(dict(good, counter=True)), "zero-counter": canonical(dict(good, counter=0)),
            "float-ts": canonical(dict(good, timestamp=1.5)), "dup": self.env()[:-1] + b',"mac":"x"}',
        }.items():
            with self.subTest(case=name):
                self.assertEqual(self.reason(raw)[:2], ("format", 400))

    def test_counter_consumed_and_persisted_across_restart(self):
        store = self.dir / "counters.json"
        a1 = Authenticator(self.kr, CounterStore(store), wall_clock=self.wall)
        a1.verify(self.env(counter=41))
        self.assertEqual(os.stat(store).st_mode & 0o777, 0o600)
        a2 = Authenticator(self.kr, CounterStore(store), wall_clock=self.wall)  # "core restart"
        self.assertEqual(self.reason(self.env(counter=41), a2)[0], "replay")
        self.assertEqual(a2.verify(self.env(counter=42)).counter, 42)
        os.chmod(store, 0o644)
        with self.assertRaises(KeyringError):
            CounterStore(store)

    def test_without_store_restart_reopens_counter_window(self):
        """Documented limit: in-memory counters; replay after restart is bounded by max_skew_s."""
        raw = self.env(counter=3)
        self.auth.verify(raw)
        fresh = Authenticator(self.kr, wall_clock=self.wall, max_skew_s=30)
        self.assertEqual(fresh.verify(raw).counter, 3)
        self.wall.t += 31
        self.assertEqual(self.reason(raw, Authenticator(self.kr, wall_clock=self.wall))[0], "timestamp")


class ServerCase(TmpDirCase):
    def setUp(self):
        super().setUp()
        self.clock, self.wall, self.lock = Clock(100.0), Clock(T0), threading.Lock()
        self.reg = Registry(heartbeat_ttl_s=5)
        self.keyring = NodeKeyring.load(write_keyring(self.dir))
        self.srv = CoreServer(self.reg, clock=self.clock, lock=self.lock, keyring=self.keyring,
                              wall_clock=self.wall).start(poll_interval_s=0.02)
        self.addCleanup(self.srv.stop)
        host, port = self.srv.address
        self.base = f"http://{host}:{port}"
        self.client = NodeClient(NODE, TEST_KEY, self.base, wall_clock=self.wall, counter=0)
        self.node = make_node()

    def raw(self, method, path, body=b"", headers=None, skip_length=False):
        """Byte-exact request; returns (status, headers, parsed body)."""
        h, port = self.srv.address
        conn = http.client.HTTPConnection(h, port, timeout=5)
        try:
            conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            hdrs = {"Host": f"127.0.0.1:{port}", "Content-Type": "application/json"}
            if not skip_length:
                hdrs["Content-Length"] = str(len(body))
            hdrs.update(headers or {})
            for k, v in hdrs.items():
                if v is not None:
                    conn.putheader(k, v)
            conn.endheaders()
            if body:
                conn.send(body)
            r = conn.getresponse()
            data = r.read()
            return r.status, dict(r.getheaders()), json.loads(data) if data else None, data
        finally:
            conn.close()

    def signed(self, body, counter, node=NODE, key=TEST_KEY, ts=None):
        return canonical(sign(node, key, counter, body, T0 if ts is None else ts))

    def manifests(self):
        return {m["module"]["id"]: m for m in self.node.manifests()}

    def register(self, mid, counter, **kw):
        return self.raw("POST", "/v0/nodes/register",
                        self.signed({"type": "register", "manifest": self.manifests()[mid]}, counter, **kw))

    def modules(self):
        return {m["id"]: m["health"] for m in self.reg.snapshot(self.clock())["modules"]}


class ServerTests(ServerCase):
    def test_register_and_heartbeat(self):
        code, hdr, body, _ = self.register(NODE, 1)
        self.assertEqual((code, body), (200, {"ok": True, "module": NODE}))
        self.assertEqual(hdr["Content-Security-Policy"], CSP)
        self.assertEqual(hdr["X-Content-Type-Options"], "nosniff")
        self.assertEqual(self.register(GUARD, 2)[0], 200)
        self.assertEqual(self.modules(), {NODE: "ok", GUARD: "ok"})
        self.clock.t += 4
        hb = {"type": "heartbeat", "module_ids": [NODE, GUARD], "health": {}}
        code, _, body, _ = self.raw("POST", "/v0/nodes/heartbeat", self.signed(hb, 3))
        self.assertEqual((code, body), (200, {"ok": True, "modules": [NODE, GUARD]}))
        self.clock.t += 4
        self.assertEqual(self.modules(), {NODE: "ok", GUARD: "ok"})

    def test_auth_failures_are_uniform(self):
        self.assertEqual(self.register(NODE, 10)[0], 200)
        hb = {"type": "heartbeat", "module_ids": [NODE]}
        cases = {
            "mac": self.signed(hb, 11, key=OTHER_TEST_KEY),
            "replay": self.signed({"type": "register", "manifest": self.manifests()[NODE]}, 10),
            "timestamp": self.signed(hb, 12, ts=T0 - 3600),
            "unknown-node": self.signed(hb, 13, node="BORG-NODE-99"),
        }
        bodies = set()
        for reason, raw in cases.items():
            with self.subTest(reason=reason):
                code, hdr, _, data = self.raw("POST", "/v0/nodes/heartbeat", raw)
                self.assertEqual(code, 401)
                self.assertEqual(hdr["Content-Security-Policy"], CSP)
                self.assertEqual(self.srv.auth_rejections[-1], reason)
                bodies.add(data)
        self.assertEqual(bodies, {b'{"error": "unauthorized"}'})

    def test_foreign_module_refused(self):
        # BORG-NODE-02 authenticates correctly but tries to register BORG-NODE-01's modules.
        for mid, c in ((NODE, 1), (GUARD, 2)):
            with self.subTest(module=mid):
                code, _, body, _ = self.register(mid, c, node=OTHER, key=OTHER_TEST_KEY)
                self.assertEqual((code, body), (403, {"error": "forbidden"}))
                self.assertEqual(self.srv.auth_rejections[-1], "foreign-module")
        self.assertEqual(self.modules(), {})
        self.assertEqual(self.register(NODE, 1)[0], 200)
        hb = {"type": "heartbeat", "module_ids": [NODE]}
        code = self.raw("POST", "/v0/nodes/heartbeat", self.signed(hb, 3, node=OTHER, key=OTHER_TEST_KEY))[0]
        self.assertEqual(code, 403)
        # A guard manifest for a module the node does not own (e.g. BORG-GUARD-01) is refused too.
        m = self.manifests()[GUARD]
        m["module"]["id"] = "BORG-GUARD-01"
        code = self.raw("POST", "/v0/nodes/register",
                        self.signed({"type": "register", "manifest": m}, 4))[0]
        self.assertEqual(code, 403)
        self.assertNotIn("BORG-GUARD-01", self.modules())

    def test_invalid_manifest_and_unregistered_heartbeat(self):
        m = self.manifests()[NODE]
        del m["capabilities"]
        code, _, body, _ = self.raw("POST", "/v0/nodes/register",
                                    self.signed({"type": "register", "manifest": m}, 1))
        self.assertEqual((code, body["error"]), (400, "invalid manifest"))
        hb = {"type": "heartbeat", "module_ids": [NODE]}
        self.assertEqual(self.raw("POST", "/v0/nodes/heartbeat", self.signed(hb, 2))[0], 409)
        # body type must match the endpoint
        self.assertEqual(self.raw("POST", "/v0/nodes/register", self.signed(hb, 3))[0], 400)
        self.assertEqual(self.raw("POST", "/v0/nodes/heartbeat",
                                  self.signed({"type": "heartbeat", "module_ids": []}, 4))[0], 400)

    def test_transport_limits(self):
        raw = self.signed({"type": "heartbeat", "module_ids": [NODE]}, 1)
        # Oversized: only the header claims it, the body is never read.
        code, hdr, body, _ = self.raw("POST", "/v0/nodes/heartbeat", b"",
                                      headers={"Content-Length": str(MAX_BODY + 1)}, skip_length=True)
        self.assertEqual((code, body, self.srv.auth_rejections[-1]), (400, {"error": "bad request"}, "size"))
        self.assertEqual(hdr["Content-Security-Policy"], CSP)
        for name, kw, reason in (
            ("no length", {"skip_length": True}, "content-length"),
            ("bad length", {"headers": {"Content-Length": "-1"}, "skip_length": True}, "content-length"),
            ("chunked", {"headers": {"Transfer-Encoding": "chunked"}}, "transfer-encoding"),
            ("text/plain", {"headers": {"Content-Type": "text/plain"}}, "content-type"),
            ("form", {"headers": {"Content-Type": "application/x-www-form-urlencoded"}}, "content-type"),
            ("no type", {"headers": {"Content-Type": None}}, "content-type"),
        ):
            with self.subTest(case=name):
                b = b"" if kw.get("skip_length") else raw
                code, _, body, _ = self.raw("POST", "/v0/nodes/heartbeat", b, **kw)
                self.assertEqual((code, body), (400, {"error": "bad request"}))
                self.assertEqual(self.srv.auth_rejections[-1], reason)
        # The counter was never consumed by the refused transports.
        self.assertEqual(self.register(NODE, 1)[0], 200)

    def test_other_methods_paths_and_host_unchanged(self):
        raw = self.signed({"type": "register", "manifest": self.manifests()[NODE]}, 1)
        port = self.srv.address[1]
        self.assertEqual(self.raw("POST", "/v0/nodes/register", raw,
                                  headers={"Host": "evil.example"})[0], 421)
        self.assertEqual(self.raw("POST", "/v0/nodes/register", raw,
                                  headers={"Host": f"evil.example:{port}"})[0], 421)
        for path in ("/v0/snapshot", "/v0/nodes", "/v0/nodes/command", "/v0/ptt", "/v0/config"):
            with self.subTest(path=path):
                self.assertEqual(self.raw("POST", path, raw)[0], 405)
        for m in ("PUT", "PATCH", "DELETE", "OPTIONS"):
            with self.subTest(method=m):
                self.assertEqual(self.raw(m, "/v0/nodes/register", raw)[0], 405)
        self.assertEqual(self.raw("GET", "/v0/nodes/register")[0], 404)
        self.assertEqual(self.raw("GET", "/health")[0], 200)
        self.assertEqual(self.modules(), {})

    def test_keys_never_in_responses_or_logs(self):
        with self.assertLogs("borg.core.auth", level="WARNING") as logs:
            outputs = [self.register(NODE, 1)[3], self.register(NODE, 1)[3],
                       self.register(NODE, 2, key=OTHER_TEST_KEY)[3],
                       self.raw("GET", "/v0/snapshot")[3], self.raw("GET", "/health")[3]]
        for out in outputs + ["\n".join(logs.output)]:
            assert_no_secret(self, out)
        self.assertEqual([r.getMessage() for r in logs.records],
                         ["node message rejected: replay", "node message rejected: mac"])
        assert_no_secret(self, repr(self.srv.auth))


class NoKeyringTests(unittest.TestCase):
    def test_post_is_405_without_keyring(self):
        srv = CoreServer(Registry(heartbeat_ttl_s=5)).start(poll_interval_s=0.02)
        self.addCleanup(srv.stop)
        h, port = srv.address
        raw = canonical(sign(NODE, TEST_KEY, 1, {"type": "heartbeat", "module_ids": [NODE]}, T0))
        for path in ("/v0/nodes/register", "/v0/nodes/heartbeat"):
            with self.subTest(path=path):
                conn = http.client.HTTPConnection(h, port, timeout=5)
                conn.request("POST", path, raw, {"Content-Type": "application/json"})
                r = conn.getresponse()
                self.assertEqual((r.status, json.loads(r.read())), (405, {"error": "read-only API"}))
                conn.close()
        self.assertIsNone(srv.auth)


class EndToEndTests(ServerCase):
    def test_node_reference_model_registers_and_goes_stale(self):
        self.node.tick(0.0)
        self.assertEqual([m["type"] for m in self.node.outbox], ["register", "register", "heartbeat"])
        self.node.record_telemetry({"v": 1}, 0.1)
        self.node.tick(0.2)  # emits telemetry, which has no core endpoint
        results = self.client.flush(self.node)
        self.assertEqual([c for c, _ in results], [200, 200, 200])
        self.assertEqual([m["type"] for m in self.node.outbox], ["telemetry"])
        self.assertEqual(self.modules(), {NODE: "ok", GUARD: "ok"})
        caps = {c["capability"]: (c["guard"], c["available"]) for c in self.reg.capabilities(self.clock())}
        self.assertEqual(caps["ptt"], ("ok", True))
        # Periodic heartbeats keep it OK.
        for t in (2.0, 4.0):
            self.clock.t += 2
            self.wall.t += 2
            self.node.tick(t)
            self.assertEqual([c for c, _ in self.client.flush(self.node)], [200])
        self.assertEqual(self.modules(), {NODE: "ok", GUARD: "ok"})
        # Node silent beyond the TTL: STALE, guard stale, PTT not available.
        self.clock.t += 6
        self.assertEqual(self.modules(), {NODE: "stale", GUARD: "stale"})
        caps = {c["capability"]: (c["guard"], c["available"]) for c in self.reg.capabilities(self.clock())}
        self.assertEqual(caps["ptt"], ("stale", False))
        code, _, body, _ = self.raw("GET", "/health")
        self.assertEqual((code, body["status"]), (200, "degraded"))
        # A captured heartbeat cannot be replayed to revive it.
        self.node.tick(6.0)
        msg = [m for m in self.node.outbox if m["type"] == "heartbeat"][-1]
        env = canonical(self.client.envelope(msg))
        self.assertEqual(self.raw("POST", "/v0/nodes/heartbeat", env)[0], 200)
        self.clock.t += 6
        self.assertEqual(self.raw("POST", "/v0/nodes/heartbeat", env)[0], 401)
        self.assertEqual(self.modules(), {NODE: "stale", GUARD: "stale"})

    def test_flush_keeps_messages_when_core_unreachable(self):
        self.node.tick(0.0)
        dead = NodeClient(NODE, TEST_KEY, "http://127.0.0.1:1", wall_clock=self.wall, timeout=1)
        with self.assertRaises(OSError):
            dead.flush(self.node)
        self.assertEqual(len(self.node.outbox), 3)


class CliTests(TmpDirCase):
    def run_cli(self, *args):
        env = dict(os.environ, PYTHONPATH=str(ROOT / "src"))
        return subprocess.Popen([sys.executable, "-m", "borg.core", *args], stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, env=env, cwd=str(ROOT))

    def test_cli_refuses_0644_keyring(self):
        p = self.run_cli("--node-keys", str(write_keyring(self.dir, mode=0o644)))
        out, err = p.communicate(timeout=20)
        self.assertEqual(p.returncode, 2)
        self.assertIn("0600", err)
        assert_no_secret(self, out + err)

    def test_cli_needs_manifests_or_keys(self):
        p = self.run_cli()
        p.communicate(timeout=20)
        self.assertEqual(p.returncode, 2)

    def test_cli_with_keyring_accepts_signed_registration(self):
        store = self.dir / "counters.json"
        p = self.run_cli("--node-keys", str(write_keyring(self.dir)), "--node-counters", str(store))
        try:
            import selectors
            sel = selectors.DefaultSelector()
            sel.register(p.stdout, selectors.EVENT_READ)
            self.assertTrue(sel.select(timeout=10), "CLI printed nothing within 10 s")
            line = p.stdout.readline()
            self.assertIn("authenticated nodes: 2", line)
            base = line.split()[4].rsplit("/", 1)[0]
            node = make_node()
            node.tick(0.0)
            client = NodeClient(NODE, TEST_KEY, base)  # real wall clock on both sides
            self.assertEqual([c for c, _ in client.flush(node)], [200, 200, 200])
            self.assertEqual(os.stat(store).st_mode & 0o777, 0o600)
            assert_no_secret(self, line + store.read_text())
        finally:
            p.send_signal(signal.SIGINT)
            self.assertEqual(p.wait(timeout=10), 0)
            _, err = p.communicate(timeout=5)
            assert_no_secret(self, err)

    @unittest.skipUnless(hasattr(signal, "SIGHUP"), "SIGHUP reload is POSIX only")
    def test_cli_sighup_revokes(self):
        path = write_keyring(self.dir)
        p = self.run_cli("--node-keys", str(path))
        try:
            import selectors
            sel = selectors.DefaultSelector()
            sel.register(p.stdout, selectors.EVENT_READ)
            self.assertTrue(sel.select(timeout=10), "CLI printed nothing within 10 s")
            base = p.stdout.readline().split()[4].rsplit("/", 1)[0]
            p.stderr.readline()                                    # the no-counters warning
            node = make_node()
            node.tick(0.0)
            client = NodeClient(NODE, TEST_KEY, base)
            self.assertEqual([c for c, _ in client.flush(node)], [200, 200, 200])
            write_keyring(self.dir, nodes={OTHER: {"key_hex": OTHER_TEST_KEY.hex()}})
            p.send_signal(signal.SIGHUP)
            err = selectors.DefaultSelector()
            err.register(p.stderr, selectors.EVENT_READ)
            self.assertTrue(err.select(timeout=10), "no reload message within 10 s")
            self.assertIn("keyring reloaded, authenticated nodes: 1", p.stderr.readline())
            code, _ = client.post({"type": "heartbeat", "module_ids": [NODE]})
            self.assertEqual(code, 401)
        finally:
            p.send_signal(signal.SIGINT)
            self.assertEqual(p.wait(timeout=10), 0)
            p.communicate(timeout=5)


class KeyringReloadTests(ServerCase):
    """Key rotation and revocation without a restart (#2)."""

    def heartbeat(self, counter, key=TEST_KEY):
        hb = {"type": "heartbeat", "module_ids": [NODE]}
        return self.raw("POST", "/v0/nodes/heartbeat", self.signed(hb, counter, key=key))[0]

    def test_revocation(self):
        self.assertEqual(self.register(NODE, 1)[0], 200)
        self.srv.auth.replace_keyring(NodeKeyring({OTHER: (OTHER_TEST_KEY, ())}))
        self.assertEqual(self.heartbeat(2), 401)
        self.assertEqual(self.srv.auth_rejections[-1], "unknown-node")

    def test_rotation_keeps_counters(self):
        self.assertEqual(self.register(NODE, 5)[0], 200)
        new_key = b"rotated-test-only-key-not-secret"
        self.srv.auth.replace_keyring(NodeKeyring({NODE: (new_key, (GUARD,))}))
        self.assertEqual(self.heartbeat(6), 401)                  # old key no longer valid
        self.assertEqual(self.srv.auth_rejections[-1], "mac")
        self.assertEqual(self.heartbeat(5, key=new_key), 401)     # counter survives the rotation
        self.assertEqual(self.srv.auth_rejections[-1], "replay")
        self.assertEqual(self.heartbeat(7, key=new_key), 200)

    def test_modules_come_from_the_verifying_keyring(self):
        # The wall clock is read after the MAC check: a reload at exactly that
        # moment must not mix the two keyrings in one verification.
        smaller = NodeKeyring({NODE: (TEST_KEY, ())})
        holder = {}

        def clock_that_reloads():
            holder["auth"].replace_keyring(smaller)
            return T0
        auth = holder["auth"] = Authenticator(self.keyring, wall_clock=clock_that_reloads)
        v = auth.verify(self.signed({"type": "heartbeat", "module_ids": [NODE]}, 1))
        self.assertIs(auth.keyring, smaller)
        self.assertEqual(v.modules, frozenset({NODE, GUARD}))

    def test_server_uses_the_verifying_keyring(self):
        self.assertEqual(self.register(NODE, 1)[0], 200)
        smaller = NodeKeyring({NODE: (TEST_KEY, ())})
        auth = self.srv.auth

        def clock_that_reloads():
            auth.replace_keyring(smaller)
            return T0
        auth.wall_clock = clock_that_reloads
        code, _, body, _ = self.register(GUARD, 2)
        self.assertEqual((code, body), (200, {"ok": True, "module": GUARD}))
        self.assertIs(auth.keyring, smaller)
        with self.assertRaises(TypeError):
            auth.replace_keyring({NODE: (TEST_KEY, ())})

    def test_deeply_nested_keyring_is_a_keyring_error(self):
        path = write_keyring(self.dir)
        path.write_text("[" * 100_000)
        with self.assertRaises(KeyringError):
            NodeKeyring.load(path)
        store = self.dir / "counters.json"
        store.write_text("[" * 100_000)
        os.chmod(store, 0o600)
        with self.assertRaises(KeyringError) as cm:        # the core then does not start
            CounterStore(store)
        self.assertIn("not valid JSON", str(cm.exception))

    def test_reload_fails_closed_on_unexpected_error(self):
        from unittest import mock
        from borg.core.__main__ import reload_keyring
        import contextlib
        import io
        err = io.StringIO()
        with mock.patch.object(NodeKeyring, "load", side_effect=MemoryError), \
                contextlib.redirect_stderr(err):
            self.assertFalse(reload_keyring(self.srv.auth, self.dir / "x.json"))
        self.assertEqual(len(self.srv.auth.keyring), 0)
        self.assertIn("MemoryError", err.getvalue())

    def test_reload_fails_closed(self):
        from borg.core.__main__ import reload_keyring
        import contextlib
        import io
        path = write_keyring(self.dir)
        self.assertEqual(self.register(NODE, 1)[0], 200)
        for name, breakit in (("0644", lambda: os.chmod(path, 0o644)),
                              ("json", lambda: path.write_text("{")),
                              ("deep", lambda: path.write_text("[" * 100_000)),
                              ("missing", lambda: path.unlink())):  # path is rebound below
            with self.subTest(broken=name):
                breakit()
                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    self.assertFalse(reload_keyring(self.srv.auth, path))
                self.assertIn("all nodes refused", err.getvalue())
                assert_no_secret(self, err.getvalue())
                self.assertEqual(len(self.srv.auth.keyring), 0)
                self.assertEqual(self.heartbeat(100), 401)        # old key not kept
                self.assertEqual(self.srv.auth_rejections[-1], "unknown-node")
                path = write_keyring(self.dir, nodes={NODE: {"key_hex": TEST_KEY.hex()}})
                with contextlib.redirect_stderr(io.StringIO()):
                    self.assertTrue(reload_keyring(self.srv.auth, path))
                self.assertEqual(len(self.srv.auth.keyring), 1)
                self.counter = getattr(self, "counter", 100) + 1
                self.assertEqual(self.heartbeat(self.counter), 200)   # working again


if __name__ == "__main__":
    unittest.main()
