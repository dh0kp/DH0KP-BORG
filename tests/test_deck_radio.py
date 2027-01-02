# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""COMMAND DECK RADIO workspace (#275): borg.deck-workspace descriptor,
GET /v0/radio and the read-only UI. Stage A (ADR-0016): loopback only, a fake
rigctld on 127.0.0.1, simulated nodes, no hardware, no RF."""
import copy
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
sys.path.insert(0, str(ROOT / "tests"))
from fake_rigctld import FakeDaemon  # noqa: E402
from borg.core import Registry, deck, radio_view  # noqa: E402
from borg.core.http import CoreServer  # noqa: E402
from borg.core.sim import SimulatedNodes, load_manifests  # noqa: E402

UI = ROOT / "src" / "borg" / "core" / "ui"
SCHEMA = json.loads((ROOT / "contracts" / "deck-workspace.v1.schema.json").read_text(encoding="utf-8"))
VIEW_KEYS = {"contract", "version", "stage", "read_only", "tx_authority", "backend", "rig",
             "display_state", "gates", "gate_summary", "k1_image", "actions"}


class _Boom:
    kind = "test"

    def read(self):
        raise RuntimeError("backend exploded")


class _Server(unittest.TestCase):
    def setUp(self):
        self.lock = threading.Lock()
        self.reg = Registry(heartbeat_ttl_s=5)
        self.clock = lambda: 100.0
        SimulatedNodes(self.reg, load_manifests(ROOT / "contracts" / "examples"), self.clock, self.lock)

    def server(self, **kw):
        srv = CoreServer(self.reg, clock=self.clock, lock=self.lock, **kw).start(poll_interval_s=0.02)
        self.addCleanup(srv.stop)
        return srv

    def fake(self):
        f = FakeDaemon().__enter__()
        self.addCleanup(f.__exit__, None, None, None)
        return f

    @staticmethod
    def get(srv, path, method="GET"):
        h, port = srv.address
        conn = http.client.HTTPConnection(h, port, timeout=10)
        try:
            conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            conn.putheader("Host", f"127.0.0.1:{port}")
            conn.endheaders()
            r = conn.getresponse()
            return r.status, r.read()
        finally:
            conn.close()

    def radio(self, srv):
        code, body = self.get(srv, "/v0/radio")
        self.assertEqual(code, 200)
        d = json.loads(body)
        self.assertEqual(set(d), VIEW_KEYS)
        self.assertEqual((d["contract"], d["version"], d["stage"]), ("borg.core.radio-view", "0.1", "A"))
        # Never any authority, whatever the backend says.
        self.assertIs(d["read_only"], True)
        self.assertIs(d["tx_authority"], False)
        self.assertEqual([a["id"] for a in d["actions"]], [a["id"] for a in deck.RADIO_WORKSPACE["actions"]])
        for a in d["actions"]:
            self.assertIs(a["enabled"], False)
            self.assertIn("read-only", a["reason"])
        self.assertIn(d["display_state"], radio_view.DISPLAY_STATES)
        return d

    def assert_unknown_rx(self, d):
        self.assertEqual(d["display_state"], "UNKNOWN/RX")
        self.assertEqual(d["rig"], {"frequency_hz": None, "mode": None, "passband_hz": None,
                                    "ptt": "unknown"})


class DescriptorSchemaTests(unittest.TestCase):
    def test_radio_descriptor_is_valid(self):
        self.assertEqual(deck.validate_workspace(deck.RADIO_WORKSPACE), [])
        self.assertEqual(deck.WORKSPACES, {"radio": deck.RADIO_WORKSPACE, "log": deck.LOG_WORKSPACE,
                                           "spectrum": deck.SPECTRUM_WORKSPACE,
                                           "academy": deck.ACADEMY_WORKSPACE,
                                           "identity": deck.IDENTITY_WORKSPACE})
        d = deck.RADIO_WORKSPACE
        self.assertEqual(d["fail_safe"], {"display_state": radio_view.UNKNOWN_RX, "tx_authority": False})
        self.assertEqual([s["contract"] for s in d["sources"]], [radio_view.CONTRACT])
        self.assertEqual([s["contract_version"] for s in d["sources"]], [radio_view.VERSION])
        self.assertEqual([(a["id"], a["label"], a["kind"]) for a in d["actions"]], list(radio_view.ACTIONS))

    def test_schema_file_matches_validator(self):
        p = SCHEMA["properties"]
        self.assertEqual(sorted(SCHEMA["required"]), sorted(deck.WORKSPACE_KEYS))
        self.assertEqual(set(p), set(deck.WORKSPACE_KEYS))
        self.assertEqual(p["contract"]["const"], deck.WORKSPACE_CONTRACT)
        self.assertEqual(p["version"]["const"], deck.WORKSPACE_VERSION)
        self.assertEqual(tuple(p["stage"]["enum"]), deck.STAGES)
        self.assertEqual(sorted(p["sources"]["items"]["required"]), sorted(deck.SOURCE_KEYS))
        self.assertEqual(sorted(p["fail_safe"]["required"]), ["display_state", "tx_authority"])
        self.assertIs(p["fail_safe"]["properties"]["tx_authority"]["const"], False)
        self.assertEqual(tuple(p["layout"]["properties"]["kind"]["enum"]), deck.LAYOUT_KINDS)
        panel = p["layout"]["properties"]["panels"]["items"]
        self.assertEqual(sorted(panel["required"]), sorted(deck.PANEL_KEYS))
        field = panel["properties"]["fields"]["items"]
        self.assertEqual(sorted(field["required"]), sorted(deck.FIELD_KEYS))
        self.assertEqual(tuple(field["properties"]["format"]["enum"]), deck.FIELD_FORMATS)
        action = p["actions"]["items"]
        self.assertEqual(sorted(action["required"]), sorted(deck.ACTION_KEYS))
        self.assertEqual(tuple(action["properties"]["kind"]["enum"]), deck.ACTION_KINDS)
        self.assertIs(action["properties"]["enabled"]["const"], False)
        for obj in (SCHEMA, p["sources"]["items"], p["fail_safe"], p["layout"], panel, field, action):
            self.assertIs(obj["additionalProperties"], False)

    def test_invalid_descriptors_are_rejected(self):
        def bad(change, needle):
            d = copy.deepcopy(deck.RADIO_WORKSPACE)
            change(d)
            errs = deck.validate_workspace(d)
            self.assertTrue(any(needle in e for e in errs), (needle, errs))

        bad(lambda d: d.update(version=2), "version")
        bad(lambda d: d.update(read_only=False), "read_only")
        bad(lambda d: d.update(stage="D"), "stage")
        bad(lambda d: d["fail_safe"].update(tx_authority=True), "tx_authority")
        bad(lambda d: d["fail_safe"].update(display_state="TX"), "display_state")
        bad(lambda d: d["actions"][0].update(enabled=True), "enabled")
        bad(lambda d: d["actions"][0].update(kind="rotate"), "kind")
        bad(lambda d: d.update(extra=1), "keys must be exactly")
        bad(lambda d: d.update(route="/ui/#radio"), "route")
        bad(lambda d: d.update(route="https://evil.example/ui/"), "route")
        bad(lambda d: d["sources"][0].update(path="../v0/radio"), "path")
        bad(lambda d: d["sources"][0].update(every_ms=10), "every_ms")
        bad(lambda d: d["layout"]["panels"][0]["fields"][0].update(source="nope"), "source")
        bad(lambda d: d["layout"]["panels"][0]["fields"][0].update(pointer="rig"), "pointer")
        bad(lambda d: d["layout"]["panels"].append(copy.deepcopy(d["layout"]["panels"][0])), "duplicate")
        self.assertEqual(deck.validate_workspace([]), ["workspace: not an object"])

    def test_html_has_every_panel_and_field_of_the_descriptor(self):
        html = (UI / "index.html").read_text(encoding="utf-8")
        for p in deck.RADIO_WORKSPACE["layout"]["panels"]:
            self.assertIn(f'id="{p["id"]}"', html)
            for f in p["fields"]:
                with self.subTest(field=f["id"]):
                    self.assertIn(f'id="{p["id"]}-{f["id"]}"', html)

    def test_manifest_lists_radio_with_descriptor(self):
        m = {x["id"]: x for x in deck.manifest()["modules"]}["radio"]
        self.assertEqual(m["state"], "available")
        self.assertEqual(m["route"], deck.RADIO_WORKSPACE["route"])
        self.assertEqual(m["sources"], ["v0/radio", "v0/deck/workspaces/radio"])
        self.assertEqual({x["id"]: x for x in deck.manifest({"radio"})["modules"]}["radio"]["state"],
                         "offline")


class RadioViewTests(_Server):
    def test_descriptor_is_served(self):
        srv = self.server()
        code, body = self.get(srv, "/v0/deck/workspaces/radio")
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(body), deck.RADIO_WORKSPACE)
        for path in ("/v0/deck/workspaces/", "/v0/deck/workspaces/antenna",
                     "/v0/deck/workspaces/radio/", "/v0/deck/workspaces/../modules",
                     "/v0/deck/workspaces/RADIO"):
            with self.subTest(path=path):
                self.assertEqual(self.get(srv, path)[0], 404)

    def test_no_backend_is_unknown_rx(self):
        srv = self.server()
        d = self.radio(srv)
        self.assert_unknown_rx(d)
        self.assertEqual(d["backend"], {"kind": "none", "status": "none",
                                        "error": "no rig backend configured"})
        self.assertFalse(d["k1_image"]["available"])
        modules = {m["id"]: m["state"] for m in json.loads(self.get(srv, "/v0/deck/modules")[1])["modules"]}
        self.assertEqual(modules["radio"], "offline")

    def test_rig_state_as_reported_with_read_only_commands(self):
        fake = self.fake()
        srv = self.server(rig=radio_view.RigReader(fake.port))
        d = self.radio(srv)
        self.assertEqual(d["backend"], {"kind": "rigctld", "status": "ok", "error": None})
        self.assertEqual(d["rig"], {"frequency_hz": 145000000, "mode": "FM", "passband_hz": 15000,
                                    "ptt": "rx"})
        self.assertEqual(d["display_state"], "RX")
        fake.ptt = 1
        d = self.radio(srv)
        self.assertEqual((d["rig"]["ptt"], d["display_state"]), ("tx", "TX (reported)"))
        # Only the three read commands ever reached the daemon: no F, M or T.
        self.assertTrue(fake.received)
        self.assertEqual(set(fake.received), {"+f", "+m", "+t"})
        modules = {m["id"]: m["state"] for m in json.loads(self.get(srv, "/v0/deck/modules")[1])["modules"]}
        self.assertEqual(modules["radio"], "available")

    def test_backend_faults_are_unknown_rx(self):
        for cmd, fault in (("f", "rprt"), ("m", "garbage"), ("t", "badvalue"), ("t", "hang"),
                           ("f", "noheader")):
            with self.subTest(cmd=cmd, fault=fault):
                fake = self.fake()
                fake.faults[cmd] = fault
                srv = self.server(rig=radio_view.RigReader(fake.port, timeout=0.3))
                d = self.radio(srv)
                self.assert_unknown_rx(d)
                self.assertEqual(d["backend"]["status"], "error")

    def test_ptt_not_reportable_is_unknown_rx(self):
        fake = self.fake()
        fake.faults["t"] = "enavail"
        srv = self.server(rig=radio_view.RigReader(fake.port))
        d = self.radio(srv)
        self.assertEqual(d["backend"]["status"], "ok")
        self.assertEqual(d["rig"]["frequency_hz"], 145000000)
        self.assertEqual((d["rig"]["ptt"], d["display_state"]), ("unknown", "UNKNOWN/RX"))

    def test_stopped_daemon_and_any_exception_are_unknown_rx(self):
        fake = FakeDaemon().__enter__()
        port = fake.port
        fake.__exit__(None, None, None)
        for rig in (radio_view.RigReader(port, timeout=0.3), _Boom()):
            with self.subTest(rig=type(rig).__name__):
                d = self.radio(self.server(rig=rig))
                self.assert_unknown_rx(d)
                self.assertEqual(d["backend"]["status"], "error")
                self.assertNotIn("exploded", json.dumps(d))  # error type only, no detail

    def test_rig_reader_is_loopback_only(self):
        for host in ("192.0.2.1", "localhost", "0.0.0.0"):
            with self.subTest(host=host), self.assertRaises(ValueError):
                radio_view.RigReader(4532, host=host)

    def test_gates_in_view(self):
        d = self.radio(self.server())
        self.assertEqual({g["purpose"] for g in d["gates"]}, {"hf-tx"})
        opened = [g["mode"] for g in d["gates"] if g["open"]]
        self.assertEqual(opened, ["assisted-attended", "remote"])  # released by the operator (#17)
        self.assertIn("only a precondition", d["gate_summary"])
        ptt = next(a for a in d["actions"] if a["id"] == "ptt")
        self.assertIn(d["gate_summary"], ptt["reason"])
        self.assertIs(ptt["enabled"], False)

    def test_missing_register_closes_every_gate(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = self.radio(self.server(gates_path=pathlib.Path(tmp) / "missing.json"))
        self.assertTrue(d["gates"])
        self.assertFalse(any(g["open"] for g in d["gates"]))
        self.assertIn("all", d["gate_summary"])

    def test_write_methods_refused(self):
        srv = self.server(rig=radio_view.RigReader(self.fake().port))
        for m in ("POST", "PUT", "PATCH", "DELETE"):
            for path in ("/v0/radio", "/v0/deck/workspaces/radio", "/v0/radio/ptt", "/v0/rig",
                         "/v0/tx"):
                with self.subTest(method=m, path=path):
                    self.assertEqual(self.get(srv, path, method=m)[0], 405)


class NoWritePathTests(_Server):
    """No control in the served page can issue a write to a rig, radio or tx path."""

    def setUp(self):
        super().setUp()
        srv = self.server()
        self.served = {}
        for name in ("index.html", "deck.js", "deck.css"):
            code, body = self.get(srv, "/ui/" + name)
            self.assertEqual(code, 200)
            self.served[name] = body.decode("utf-8")

    def test_no_write_methods_anywhere(self):
        for name, t in self.served.items():
            with self.subTest(file=name):
                self.assertIsNone(re.search(r"\b(?:POST|PUT|PATCH|DELETE)\b", t, re.I))
                self.assertNotIn("method:", t.replace('method: "GET"', ""))

    def test_only_get_fetches_and_no_radio_write_paths(self):
        js = self.served["deck.js"]
        self.assertEqual(js.count("fetch("), 1)
        self.assertIn('fetch(API_BASE + f.path + (f.query ? f.query() : ""), { method: "GET",', js)
        paths = re.findall(r'path: "([^"]+)"', js)
        radio_paths = [p for p in paths if re.search(r"rig|radio|tx|ptt", p)]
        self.assertEqual(sorted(radio_paths), ["v0/deck/workspaces/radio", "v0/radio"])
        self.assertIsNone(re.search(r"\b(?:set_ptt|set_freq|set_mode|ptt\s*=(?!=))", js))

    def test_page_has_no_controls_besides_tabs(self):
        html, js = self.served["index.html"], self.served["deck.js"]
        self.assertEqual(html.count("<button"), 9)
        self.assertEqual(html.count('role="tab"'), 9)
        for tag in ("<form", "<input", "<select", "<textarea", " onclick", "contenteditable"):
            self.assertNotIn(tag, html)
        for sink in ('createElement("button")', 'createElement("input")', 'createElement("form")',
                     "disabled = false", ".submit("):
            self.assertNotIn(sink, js)
        # Click handlers exist only for the view tabs.
        self.assertEqual(js.count('addEventListener("click"'), 1)
        self.assertIn('t.addEventListener("click", () => select(i, false));', js)

    def test_ui_fails_safe_to_unknown_rx(self):
        html, js = self.served["index.html"], self.served["deck.js"]
        self.assertIn('<td id="radio-rig-state" class="stale">UNKNOWN/RX</td>', html)
        self.assertIn('const UNKNOWN_RX = "UNKNOWN/RX";', js)
        # Only RX and "TX (reported)" are shown as reported; anything else is UNKNOWN/RX.
        self.assertIn('const ds = known ? d.display_state : UNKNOWN_RX;', js)
        self.assertIn('if (key === "radio") radioUnknown();', js)
        self.assertIn("radioUnknown(); // fail-safe state until the first radio view arrives", js)
        # TX authority is always shown as NONE, actions always as DISABLED.
        self.assertNotRegex(js, r'"(?:ENABLED|TX ALLOWED|ALLOWED)"')
        self.assertNotIn('textContent = "TX"', js)


if __name__ == "__main__":
    unittest.main()
