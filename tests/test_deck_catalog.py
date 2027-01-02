# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""COMMAND DECK module catalog (#49, borg.deck-modules 2): data status derived from
the running configuration, functions without a view, RX Monitor link. Stage A:
loopback only, simulated nodes, fake rigctld, temporary files; no hardware, no RF."""
import contextlib
import http.client
import io
import json
import pathlib
import re
import socket
import sys
import tempfile
import threading
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))
from fake_rigctld import FakeDaemon  # noqa: E402
from test_core_auth import NODE, T0, TEST_KEY, Clock, make_node, write_keyring  # noqa: E402
from test_deck_log import make_logbook  # noqa: E402
from borg.core import Registry, deck, log_view, radio_view, spectrum_view  # noqa: E402
from borg.core.__main__ import main as core_main  # noqa: E402
from borg.core.auth import NodeKeyring, canonical, sign  # noqa: E402
from borg.core.http import CoreServer  # noqa: E402
from borg.core.sim import SimulatedNodes, load_manifests  # noqa: E402

UI = ROOT / "src" / "borg" / "core" / "ui"
SCHEMA = json.loads((ROOT / "contracts" / "deck-modules.v2.schema.json").read_text(encoding="utf-8"))
DOC = (ROOT / "docs" / "COMMAND_DECK.md").read_text(encoding="utf-8")
IMPLEMENTED = ("nodes-system", "release-gates", "assimilation", "radio", "spectrum-dsp", "log",
               "identity")
REQUIRED_FUNCTIONS = {"rx-monitor", "k1-clone", "logbook-cli", "academy-scenarios",
                      "rf-meter-design", "node-profiles", "identity-layer", "upstream-registry",
                      "radio-watch", "repeater-ident"}
LINK = "https://deck-portal.invalid/rx/"  # reserved TLD (RFC 2606): never a real host


class _Base(unittest.TestCase):
    def setUp(self):
        self.lock = threading.Lock()
        self.reg = Registry(heartbeat_ttl_s=5)
        self.clock = Clock(100.0)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name)

    def simulate(self):
        return SimulatedNodes(self.reg, load_manifests(ROOT / "contracts" / "examples"),
                              self.clock, self.lock)

    def server(self, **kw):
        srv = CoreServer(self.reg, clock=self.clock, lock=self.lock, **kw).start(poll_interval_s=0.02)
        self.addCleanup(srv.stop)
        self.assertEqual(srv.address[0], "127.0.0.1")
        return srv

    @staticmethod
    def request(srv, path, method="GET", body=b"", ctype=None):
        h, port = srv.address
        conn = http.client.HTTPConnection(h, port, timeout=10)
        try:
            conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            conn.putheader("Host", f"127.0.0.1:{port}")
            if ctype:
                conn.putheader("Content-Type", ctype)
            conn.putheader("Content-Length", str(len(body)))
            conn.endheaders()
            if body:
                conn.send(body)
            r = conn.getresponse()
            return r.status, r.read()
        finally:
            conn.close()

    def manifest(self, srv):
        code, body = self.request(srv, "/v0/deck/modules")
        self.assertEqual(code, 200)
        d = json.loads(body)
        self.assertEqual(deck.validate_manifest(d), [])
        return d

    def data(self, srv):
        return {m["id"]: m["data"] for m in self.manifest(srv)["modules"]}

    def module(self, srv, mid):
        return {m["id"]: m for m in self.manifest(srv)["modules"]}[mid]

    def fake(self):
        f = FakeDaemon().__enter__()
        self.addCleanup(f.__exit__, None, None, None)
        return f


class SchemaTests(unittest.TestCase):
    def test_schema_mirrors_the_validator(self):
        p = SCHEMA["properties"]
        self.assertEqual(sorted(SCHEMA["required"]), sorted(deck.MANIFEST_KEYS))
        mod = p["modules"]["items"]
        fn = p["functions"]["items"]
        self.assertEqual(sorted(mod["required"]), sorted(deck.MODULE_KEYS))
        self.assertEqual(sorted(fn["required"]), sorted(deck.FUNCTION_KEYS))
        self.assertEqual(sorted(p["rx_monitor"]["required"]), sorted(deck.RX_MONITOR_KEYS))
        self.assertEqual(p["version"]["const"], deck.VERSION)
        self.assertEqual(p["contract"]["const"], deck.CONTRACT)
        self.assertEqual(mod["properties"]["state"]["enum"], list(deck.STATES))
        self.assertEqual(mod["properties"]["data"]["enum"], list(deck.DATA_STATES))
        self.assertEqual(mod["properties"]["health_state"]["enum"], list(deck.HEALTH_STATES) + [None])
        self.assertEqual(fn["properties"]["status"]["enum"], list(deck.FUNCTION_STATUSES))
        self.assertEqual(fn["properties"]["kind"]["enum"], list(deck.FUNCTION_KINDS))
        self.assertEqual(fn["properties"]["pointers"]["items"]["properties"]["kind"]["enum"],
                         list(deck.POINTER_KINDS))
        self.assertEqual(SCHEMA["$defs"]["evidence"]["items"]["properties"]["kind"]["enum"],
                         list(deck.EVIDENCE_KINDS))
        for obj in (SCHEMA, mod, fn, p["rx_monitor"]):
            self.assertIs(obj["additionalProperties"], False)
        link = re.compile(SCHEMA["$defs"]["link"]["pattern"])
        self.assertRegex(LINK, link)
        self.assertIsNone(link.fullmatch("https://user:pw@host/"))
        self.assertIsNone(link.fullmatch("ftp://host/"))

    def test_static_manifest_is_valid_and_never_live(self):
        for url in (None, LINK):
            d = deck.manifest(rx_monitor_url=url)
            self.assertEqual(deck.validate_manifest(d), [])
            for m in d["modules"]:
                with self.subTest(module=m["id"]):
                    # Without an observation nothing has answered: never live.
                    self.assertIn(m["data"], ("offline", "planned"))
                    self.assertIsNotNone(m["missing"])
                    self.assertEqual(m["data"] == "planned", m["state"] == "planned")

    def test_validator_rejects_live_without_source(self):
        d = deck.manifest({"radio"}, {"radio": deck._obs("live", "ok", "x")})
        self.assertTrue(any("offline module is never live" in e for e in deck.validate_manifest(d)))
        d = deck.manifest(observations={"radio": deck._obs("live", "unavailable", "x")})
        self.assertTrue(any("source that answered" in e for e in deck.validate_manifest(d)))
        d = deck.manifest()
        d["modules"][0]["data"] = "planned"
        self.assertTrue(any("planned exactly" in e for e in deck.validate_manifest(d)))
        d = deck.manifest()
        d["modules"][0]["data"] = "online"
        self.assertTrue(deck.validate_manifest(d))
        d = deck.manifest()
        d["rx_monitor"]["url"] = "http://u:p@h/"
        self.assertTrue(any("rx_monitor" in e for e in deck.validate_manifest(d)))

    def test_every_roadmap_module_has_details_and_the_doc_lists_the_vocabulary(self):
        d = deck.manifest()
        self.assertEqual({m["id"] for m in d["modules"]}, set(deck._DETAILS))
        for word in deck.DATA_STATES + deck.FUNCTION_STATUSES:
            self.assertIn(f"`{word}`", DOC)
        self.assertIn("--rx-monitor-url", DOC)
        self.assertIn("## Operator access", DOC)


class FunctionCatalogTests(unittest.TestCase):
    def test_required_functions_with_status_and_pointer(self):
        d = deck.manifest()
        fns = {f["id"]: f for f in d["functions"]}
        self.assertEqual(set(fns), REQUIRED_FUNCTIONS)
        mods = {m["id"] for m in d["modules"]}
        self.assertFalse(set(fns) & mods)
        for f in fns.values():
            with self.subTest(function=f["id"]):
                self.assertIn(f["status"], deck.FUNCTION_STATUSES)
                self.assertTrue(f["pointers"])
                for p in f["pointers"]:
                    if p["kind"] == "doc":
                        self.assertTrue((ROOT / p["ref"]).is_file(), p["ref"])
                    if p["kind"] == "cli":
                        script = p["ref"].split()[2 if p["ref"].startswith("PYTHONPATH") else 1]
                        if script.endswith(".py"):
                            self.assertTrue((ROOT / script).is_file(), script)
                self.assertTrue(f["evidence"])
        # Honest marking: the RF meter is a design only, nothing in this list is live.
        self.assertEqual(fns["rf-meter-design"]["status"], "planned")
        self.assertEqual(fns["rx-monitor"]["status"], "external")
        self.assertEqual(fns["academy-scenarios"]["status"], "simulation")
        self.assertEqual(fns["identity-layer"]["status"], "simulation")
        self.assertEqual(fns["identity-layer"]["view"], "identity")
        self.assertNotIn("live", deck.FUNCTION_STATUSES)

    def test_rx_monitor_not_configured(self):
        d = deck.manifest()
        self.assertEqual(d["rx_monitor"]["configured"], False)
        self.assertIsNone(d["rx_monitor"]["url"])
        f = {f["id"]: f for f in d["functions"]}["rx-monitor"]
        self.assertIsNone(f["link"])
        self.assertIn("not configured", f["missing"])

    def test_rx_monitor_configured(self):
        d = deck.manifest(rx_monitor_url=LINK)
        self.assertEqual((d["rx_monitor"]["configured"], d["rx_monitor"]["url"]), (True, LINK))
        f = {f["id"]: f for f in d["functions"]}["rx-monitor"]
        self.assertEqual(f["link"], LINK)
        self.assertIsNone(f["missing"])
        # Configuring the link does not leak into the static table for the next call.
        self.assertIsNone({f["id"]: f for f in deck.manifest()["functions"]}["rx-monitor"]["link"])


class LinkValidationTests(_Base):
    GOOD = ("http://127.0.0.1:8073/", "https://deck-portal.invalid/rx/", "HTTPS://x.invalid",
            "https://x.invalid:8443/a/b?c=d#e", "http://[::1]:8073/")
    BAD = ("", "ftp://x.invalid/", "javascript:alert(1)", "data:text/html,x", "//x.invalid/",
           "x.invalid/rx", "http://user:pw@x.invalid/", "http://user@x.invalid/",
           "https://", "http://x.invalid:99999/", "http://x.invalid/a b", "http://x.invalid/\"x",
           "http://x.invalid/<x>", "http://x.invalid/\n", "http://x.invalid/\u00e4",
           "http://x.invalid\\@y/", "https://x.invalid/" + "a" * 2048)

    def test_check_link_url(self):
        for u in self.GOOD:
            with self.subTest(url=u):
                self.assertEqual(deck.check_link_url(u), u)
        for u in self.BAD + (None, 5):
            with self.subTest(url=u), self.assertRaises(ValueError):
                deck.check_link_url(u)

    def test_server_and_cli_refuse_a_bad_link(self):
        for u in self.BAD:
            with self.subTest(url=u):
                with self.assertRaises(ValueError):
                    CoreServer(self.reg, rx_monitor_url=u)
                with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as cm:
                    core_main(["--manifests", str(ROOT / "contracts" / "examples"),
                               "--rx-monitor-url", u])
                self.assertEqual(cm.exception.code, 2)

    def test_core_never_requests_the_link(self):
        """The link points at a listening loopback socket: the manifest carries it,
        but the core never connects to it (no proxy, no check, no audio)."""
        lsn = socket.socket()
        self.addCleanup(lsn.close)
        lsn.bind(("127.0.0.1", 0))
        lsn.listen(1)
        lsn.settimeout(0.3)
        url = f"http://127.0.0.1:{lsn.getsockname()[1]}/"
        srv = self.server(rx_monitor_url=url)
        d = self.manifest(srv)
        self.assertEqual(d["rx_monitor"], {"configured": True, "url": url,
                                           "note": d["rx_monitor"]["note"]})
        with self.assertRaises(socket.timeout):
            lsn.accept()

    def test_without_flag_not_configured(self):
        d = self.manifest(self.server())
        self.assertEqual((d["rx_monitor"]["configured"], d["rx_monitor"]["url"]), (False, None))


class DataStatusTests(_Base):
    def test_default_configuration(self):
        self.simulate()
        srv = self.server()
        d = self.manifest(srv)
        data = {m["id"]: m["data"] for m in d["modules"]}
        self.assertEqual(data, {"nodes-system": "simulation", "release-gates": "live",
                                "assimilation": "live", "radio": "offline",
                                "spectrum-dsp": "offline", "antenna": "planned",
                                "digital": "planned", "lab": "planned", "world": "planned",
                                "log": "offline", "intelligence": "planned", "shell": "planned",
                                "identity": "offline"})
        mods = {m["id"]: m for m in d["modules"]}
        self.assertIn("--rigctld-port", mods["radio"]["missing"])
        self.assertIn("--logbook", mods["log"]["missing"])
        self.assertIn("--spectrum-sim", mods["spectrum-dsp"]["missing"])
        self.assertIn("IdentitySource", mods["identity"]["missing"])
        self.assertIn("--node-keys", mods["nodes-system"]["missing"])
        for mid in IMPLEMENTED:
            self.assertTrue(mods[mid]["contract"].startswith("borg.core."))
            self.assertTrue(mods[mid]["evidence"])

    def test_empty_registry_is_offline(self):
        m = self.module(self.server(), "nodes-system")
        self.assertEqual((m["data"], m["health_state"]), ("offline", "unavailable"))

    def test_overdue_heartbeat_is_stale(self):
        self.simulate()
        srv = self.server()
        self.assertIs(self.module(srv, "nodes-system")["stale"], False)
        self.clock.t = 106.0  # past the 5 s TTL, no heartbeat
        m = self.module(srv, "nodes-system")
        self.assertIs(m["stale"], True)
        self.assertEqual(m["data"], "offline")  # nothing current any more

    def test_authenticated_node_is_live(self):
        keyring = NodeKeyring.load(write_keyring(self.tmp))
        self.simulate()
        srv = self.server(keyring=keyring, wall_clock=Clock(T0))
        self.assertEqual(self.data(srv)["nodes-system"], "simulation")
        manifests = {m["module"]["id"]: m for m in make_node().manifests()}
        body = canonical(sign(NODE, TEST_KEY, 1, {"type": "register", "manifest": manifests[NODE]}, T0))
        code, _ = self.request(srv, "/v0/nodes/register", "POST", body, "application/json")
        self.assertEqual(code, 200)
        m = self.module(srv, "nodes-system")
        self.assertEqual(m["data"], "live")
        self.assertIsNone(m["missing"])
        self.clock.t = 106.0  # the authenticated node stops beating: not live any more
        self.assertNotEqual(self.data(srv)["nodes-system"], "live")

    def test_radio_live_only_with_an_answering_rigctld(self):
        fake = self.fake()
        srv = self.server(rig=radio_view.RigReader(fake.port))
        m = self.module(srv, "radio")
        self.assertEqual((m["state"], m["data"], m["health_state"]), ("available", "live", "ok"))
        self.assertEqual(set(fake.received), {"+f", "+m", "+t"})  # reads only
        fake.faults["f"] = "rprt"
        m = self.module(srv, "radio")
        self.assertEqual((m["data"], m["health_state"]), ("offline", "unavailable"))
        self.assertIn("did not answer", m["what"])

    def test_radio_without_daemon_is_offline(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()  # nothing listens there
        m = self.module(self.server(rig=radio_view.RigReader(port)), "radio")
        self.assertEqual(m["data"], "offline")

    def test_spectrum_sources_are_simulation(self):
        srv = self.server(spectrum=spectrum_view.SyntheticSpectrum(bins=64))
        self.assertEqual(self.module(srv, "spectrum-dsp")["data"], "simulation")
        iq = self.tmp / "rec.cs16"
        iq.write_bytes(b"\x00\x10\x00\x00" * 64 * 8)
        srv = self.server(spectrum=spectrum_view.IqFileSpectrum(iq, "cs16", 48000, 0, bins=64))
        m = self.module(srv, "spectrum-dsp")
        self.assertEqual(m["data"], "simulation")
        self.assertIn("live receiver", m["missing"])
        iq.unlink()
        self.assertEqual(self.module(srv, "spectrum-dsp")["data"], "offline")

    def test_log_live_with_a_readable_logbook(self):
        db = self.tmp / "log.sqlite"
        make_logbook(db)
        srv = self.server(logbook=log_view.LogReader(db))
        m = self.module(srv, "log")
        self.assertEqual((m["data"], m["health_state"]), ("live", "ok"))
        self.assertIn("5 logbook entries", m["what"])
        db.unlink()
        self.assertEqual(self.module(srv, "log")["data"], "offline")

    def test_repository_sources_offline_when_unreadable(self):
        bad = self.tmp / "bad.json"
        bad.write_text("{not json", encoding="utf-8")
        srv = self.server(upstream_path=bad, gates_path=self.tmp / "missing.json")
        data = self.data(srv)
        self.assertEqual((data["assimilation"], data["release-gates"]), ("offline", "offline"))

    def test_observations_never_live_from_failed_views(self):
        self.assertEqual(deck.radio_observation(radio_view.view(None, {}))["data"], "offline")

        class Boom:
            kind = "rigctld"

            def read(self):
                raise OSError("down")
        self.assertEqual(deck.radio_observation(radio_view.view(Boom(), {}))["data"], "offline")
        # a backend that is not rigctld never counts as a live rig
        self.assertEqual(deck.radio_observation({"backend": {"kind": "test", "status": "ok"}})["data"],
                         "offline")
        self.assertEqual(deck.log_observation(log_view.view(None))["data"], "offline")
        self.assertEqual(deck.spectrum_observation(spectrum_view.view(None))["data"], "offline")
        # a spectrum view that claims another source is never shown as live or simulation
        self.assertEqual(deck.spectrum_observation({"available": True, "source": "live"})["data"],
                         "offline")
        self.assertEqual(deck.nodes_observation({"modules": []}, set())["data"], "offline")
        self.assertEqual(deck.gates_observation({"register_valid": False})["data"], "offline")
        self.assertEqual(deck.assimilation_observation(503, {})["data"], "offline")

    def test_no_write_methods_on_the_catalog(self):
        srv = self.server(rx_monitor_url=LINK)
        for method in ("POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"):
            with self.subTest(method=method):
                self.assertEqual(self.request(srv, "/v0/deck/modules", method)[0], 405)


class CatalogUiTests(unittest.TestCase):
    def setUp(self):
        self.js = (UI / "deck.js").read_text(encoding="utf-8")
        self.html = (UI / "index.html").read_text(encoding="utf-8")

    def _badges(self, name):
        block = re.search(name + r" = \{(.*?)\};", self.js, re.S).group(1)
        return dict(re.findall(r"(\w+): \[\"([^\"]+)\"", block))

    def test_every_status_has_a_badge(self):
        self.assertEqual(self._badges("DATA_BADGE"), {"live": "LIVE", "simulation": "SIMULATION",
                                                      "offline": "OFFLINE", "planned": "PLANNED"})
        self.assertEqual(set(self._badges("FUNCTION_BADGE")), set(deck.FUNCTION_STATUSES))
        self.assertIn('["STALE", "stale"]', self.js)
        # unknown data values fall back to OFFLINE, never LIVE
        self.assertIn("DATA_BADGE[m.data] || DATA_BADGE.offline", self.js)

    def test_catalog_lists_every_manifest_module_and_function(self):
        self.assertIn("for (const m of d.modules || [])", self.js)
        self.assertIn("for (const f of d.functions || [])", self.js)
        self.assertIn('d.contract !== "borg.deck-modules" || d.version !== 2', self.js)
        for tb in ("catalog", "functions", "overview"):
            self.assertIn(f'<tbody id="{tb}">', self.html)
        # the overview is on the first tab
        first = self.html.split('id="view-nodes"', 1)[1].split("</section>", 1)[0]
        self.assertIn('id="overview"', first)

    def test_rx_monitor_is_a_plain_external_link(self):
        anchors = re.findall(r"<a\b[^>]*>", self.html)
        ext = [a for a in anchors if 'id="rxmon-link"' in a]
        self.assertEqual(len(ext), 1)
        self.assertIn('rel="noopener noreferrer"', ext[0])
        self.assertNotIn("href=", ext[0])  # set only from a validated manifest URL
        self.assertEqual(len(anchors), 2)  # the skip link and the RX Monitor link
        self.assertIn('x.protocol !== "http:" && x.protocol !== "https:"', self.js)
        self.assertIn("x.username || x.password", self.js)
        self.assertIn("not configured", self.js)
        # no audio, frame or embedding of the monitor
        for tag in ("<audio", "<video", "<iframe", "<embed", "<object"):
            self.assertNotIn(tag, self.html)
        for api in ("AudioContext", "new Audio", "MediaSource"):
            self.assertNotIn(api, self.js)
        # the link is never fetched: the only fetch is the API one
        self.assertEqual(self.js.count("fetch("), 1)


if __name__ == "__main__":
    unittest.main()
