# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""COMMAND DECK IDENTITY workspace (#275, #51): borg.deck-workspace descriptor,
module catalog data status and the read-only UI tab. Stage A (ADR-0016): loopback
only, in-memory synthetic profiles (Q0TEST is an invented fixture, ids are
pseudonymous ``u-…``, bands are ``test-*``), simulated nodes, no RF."""
import copy
import datetime as dt
import http.client
import json
import pathlib
import re
import sys
import threading
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg.core import Registry, deck, identity_view as iv  # noqa: E402
from borg.core.http import CoreServer  # noqa: E402
from borg.core.sim import SimulatedNodes, load_manifests  # noqa: E402
from borg.identity import (AssignmentCheck, CallsignAssignment, IdentityStore,  # noqa: E402
                           LeaseManager, LicenceClass, LicenceRecord, Role,
                           TrainingAuthorization, User)
from borg.identity import session as S  # noqa: E402

UI = ROOT / "src" / "borg" / "core" / "ui"
SCHEMA = json.loads((ROOT / "contracts" / "deck-workspace.v1.schema.json").read_text(encoding="utf-8"))
DAY = dt.date(2027, 3, 1)
OP, T1 = "u-station-op", "u-trainee-1"
PLAN = S.ClassPlan({LicenceClass.A: {"bands": {"test-vhf"}, "emissions": {"voice"}}})


class Clock:
    def __init__(self, t=0.0):
        self.t = t

    def __call__(self):
        return self.t


def station():
    st = IdentityStore()
    st.add_user(User(OP, {Role.ADMIN, Role.LICENSED_OPERATOR, Role.INSTRUCTOR}))
    st.add_user(User(T1, {Role.TRAINEE}))
    st.set_licence(LicenceRecord(OP, LicenceClass.A, dt.date(2020, 1, 1), None, True))
    st.set_training(TrainingAuthorization(OP, dt.date(2020, 1, 1), None, True))
    st.add_callsign(CallsignAssignment("Q0TEST", "personal", OP, dt.date(2020, 1, 1), None, True))
    return st


class _Fixture(unittest.TestCase):
    def setUp(self):
        self.st = station()
        self.check = AssignmentCheck(self.st)
        self.lm = LeaseManager(assignments=self.check)
        self.clock = Clock(0.0)
        self.src = iv.IdentitySource(self.st, self.lm, self.check.sessions, self.clock)

    def populate(self):
        self.lm.acquire(OP, "radio:r1", "control", 0.0, 60)
        self.lm.acquire(OP, "callsign:Q0TEST", "control", 0.0, 30, site="site-a", day=DAY)
        s = S.start(self.st, instructor_id=OP, trainee_id=T1, callsign="Q0TEST",
                    scope=S.Scope("test-vhf", "voice"), presence=S.Presence.LOCAL_CONFIRMED,
                    plan=PLAN, now=0.0, day=DAY, config=S.SessionConfig(10.0, 600.0))
        self.check.add_session(s)
        self.clock.t = 5.0


class DescriptorTests(_Fixture):
    def test_descriptor_is_valid(self):
        d = deck.IDENTITY_WORKSPACE
        self.assertEqual(deck.validate_workspace(d), [])
        self.assertIs(deck.WORKSPACES["identity"], d)
        self.assertEqual(d["route"], "ui/#identity")
        self.assertEqual(d["fail_safe"], {"display_state": iv.UNAVAILABLE_RX, "tx_authority": False})
        self.assertEqual([(s["path"], s["contract"], s["contract_version"]) for s in d["sources"]],
                         [("v0/identity", iv.CONTRACT, iv.VERSION)])
        self.assertEqual([(a["id"], a["label"], a["kind"]) for a in d["actions"]], list(iv.ACTIONS))

    def test_descriptor_against_schema_constraints(self):
        p = SCHEMA["properties"]
        d = deck.IDENTITY_WORKSPACE
        self.assertEqual(set(d), set(SCHEMA["required"]))
        self.assertEqual((d["contract"], d["version"]), (p["contract"]["const"], p["version"]["const"]))
        self.assertIn(d["stage"], p["stage"]["enum"])
        self.assertRegex(d["fail_safe"]["display_state"], p["fail_safe"]["properties"]["display_state"]["pattern"])
        idp = SCHEMA["$defs"]["id"]["pattern"]
        fmts = p["layout"]["properties"]["panels"]["items"]["properties"]["fields"]["items"]["properties"]["format"]["enum"]
        for panel in d["layout"]["panels"]:
            self.assertRegex(panel["id"], idp)
            for f in panel["fields"]:
                self.assertRegex(f["id"], idp)
                self.assertIn(f["format"], fmts)
        for a in d["actions"]:
            self.assertIn(a["kind"], p["actions"]["items"]["properties"]["kind"]["enum"])
            self.assertIs(a["enabled"], False)

    def test_invalid_descriptor_rejected(self):
        d = copy.deepcopy(deck.IDENTITY_WORKSPACE)
        d["actions"][0]["enabled"] = True
        self.assertTrue(any("enabled" in e for e in deck.validate_workspace(d)))
        d = copy.deepcopy(deck.IDENTITY_WORKSPACE)
        d["fail_safe"]["tx_authority"] = True
        self.assertTrue(any("tx_authority" in e for e in deck.validate_workspace(d)))
        d = copy.deepcopy(deck.IDENTITY_WORKSPACE)
        d["layout"]["panels"][0]["fields"][0]["source"] = "radio"
        self.assertTrue(any("declared source" in e for e in deck.validate_workspace(d)))

    def test_view_pointers_resolve(self):
        self.populate()
        for v in (iv.view(self.src), iv.view(None)):
            for panel in deck.IDENTITY_WORKSPACE["layout"]["panels"]:
                for f in panel["fields"]:
                    node = v
                    for part in f["pointer"].split("/")[1:]:
                        self.assertIn(part, node, f["pointer"])
                        node = node[part]
                    if f["format"] == "table":
                        self.assertIsInstance(node, list)

    def test_html_has_every_panel_and_field(self):
        html = (UI / "index.html").read_text(encoding="utf-8")
        for p in deck.IDENTITY_WORKSPACE["layout"]["panels"]:
            self.assertIn(f'id="{p["id"]}"', html)
            for f in p["fields"]:
                with self.subTest(field=f["id"]):
                    self.assertIn(f'id="{p["id"]}-{f["id"]}"', html)

    def test_table_columns_are_exactly_the_view_fields(self):
        # Lease and session tables show every field /v0/identity returns, and nothing else.
        self.populate()
        v = iv.view(self.src)
        js = (UI / "deck.js").read_text(encoding="utf-8")
        body = js.split("function renderIdentity(d)", 1)[1].split("// -- feeds", 1)[0]
        lease = body.split('"identity-leases-leases"', 2)[2].split("}", 1)[0]
        self.assertEqual(re.findall(r"\bl\.([a-z_]+)", lease), [
            "resource", "kind", "mode", "holder_id", "expires_in_s", "assignment_void",
            "assignment_void"])
        self.assertEqual(set(re.findall(r"\bl\.([a-z_]+)", lease)), set(v["leases"][0]))
        sess = body.split('"identity-sessions-sessions"', 2)[2].split("}", 1)[0]
        self.assertEqual(set(re.findall(r"\bs\.([a-z_]+)", sess)), set(v["sessions"][0]))
        roles = body.split('"identity-roles-roles"', 2)[2].split("}", 1)[0]
        self.assertEqual(set(re.findall(r"\br\.([a-z_]+)", roles)), set(v["roles"][0]))


class CatalogTests(_Fixture):
    def module(self, identity, offline=frozenset()):
        obs = deck.identity_observation(identity)
        m = deck.manifest(offline, {"identity": obs})
        self.assertEqual(deck.validate_manifest(m), [])
        return {x["id"]: x for x in m["modules"]}["identity"], m

    def test_no_source_is_offline(self):
        m, _ = self.module(iv.view(None), {"identity"})
        self.assertEqual((m["state"], m["data"], m["health_state"]), ("offline", "offline", "unavailable"))
        self.assertIn("no identity source configured", m["what"])
        self.assertIn("IdentitySource", m["missing"])
        self.assertEqual(m["route"], "ui/#identity")
        self.assertEqual(m["sources"], ["v0/identity", "v0/deck/workspaces/identity"])
        self.assertEqual(m["contract"], iv.CONTRACT)

    def test_source_is_simulation_never_live(self):
        self.populate()
        m, _ = self.module(iv.view(self.src))
        self.assertEqual((m["state"], m["data"], m["health_state"]), ("available", "simulation", "ok"))
        self.assertIn("2 users, 2 leases, 1 training sessions", m["what"])
        self.assertIn("persistent identity source", m["missing"])

    def test_error_is_offline(self):
        broken = iv.IdentitySource(self.st, self.lm, None, lambda: 1 / 0)
        m, _ = self.module(iv.view(broken), {"identity"})
        self.assertEqual((m["state"], m["data"]), ("offline", "offline"))
        self.assertIn("cannot be read", m["what"])
        self.assertIn("ZeroDivisionError", m["missing"])
        # Without an observation an implemented module is offline, never live.
        m = {x["id"]: x for x in deck.manifest()["modules"]}["identity"]
        self.assertEqual(m["data"], "offline")

    def test_function_points_to_the_module(self):
        _, d = self.module(iv.view(None), {"identity"})
        f = {x["id"]: x for x in d["functions"]}["identity-layer"]
        self.assertEqual((f["status"], f["view"]), ("simulation", "identity"))
        self.assertIn({"kind": "view", "ref": "ui/#identity"}, f["pointers"])


class _Server(_Fixture):
    def setUp(self):
        super().setUp()
        self.lock = threading.Lock()
        self.reg = Registry(heartbeat_ttl_s=5)
        SimulatedNodes(self.reg, load_manifests(ROOT / "contracts" / "examples"),
                       lambda: 100.0, self.lock)

    def server(self, **kw):
        srv = CoreServer(self.reg, host="127.0.0.1", clock=lambda: 100.0, lock=self.lock,
                         **kw).start(poll_interval_s=0.02)
        self.addCleanup(srv.stop)
        self.assertEqual(srv.address[0], "127.0.0.1")
        return srv

    @staticmethod
    def get(srv, path, method="GET"):
        h, port = srv.address
        conn = http.client.HTTPConnection(h, port, timeout=10)
        try:
            conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            conn.putheader("Host", f"127.0.0.1:{port}")
            conn.putheader("Content-Length", "0")
            conn.endheaders()
            r = conn.getresponse()
            return r.status, r.read()
        finally:
            conn.close()

    def module(self, srv):
        code, body = self.get(srv, "/v0/deck/modules")
        self.assertEqual(code, 200)
        d = json.loads(body)
        self.assertEqual(deck.validate_manifest(d), [])
        return {m["id"]: m for m in d["modules"]}["identity"]


class IdentityHttpTests(_Server):
    def test_descriptor_is_served(self):
        srv = self.server()
        code, body = self.get(srv, "/v0/deck/workspaces/identity")
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(body), deck.IDENTITY_WORKSPACE)
        for path in ("/v0/deck/workspaces/identity/", "/v0/deck/workspaces/IDENTITY"):
            with self.subTest(path=path):
                self.assertEqual(self.get(srv, path)[0], 404)

    def test_default_core_shows_identity_offline(self):
        srv = self.server()
        m = self.module(srv)
        self.assertEqual((m["state"], m["data"]), ("offline", "offline"))
        d = json.loads(self.get(srv, "/v0/identity")[1])
        self.assertEqual((d["available"], d["display_state"], d["backend"]["status"]),
                         (False, "UNAVAILABLE/RX", "none"))

    def test_source_gives_simulation_and_changes_nothing(self):
        self.populate()
        before = (copy.deepcopy(self.lm._leases), list(self.lm.events), self.lm._last_now)
        srv = self.server(identity=self.src)
        m = self.module(srv)
        self.assertEqual((m["state"], m["data"]), ("available", "simulation"))
        self.assertEqual((copy.deepcopy(self.lm._leases), list(self.lm.events), self.lm._last_now),
                         before)

    def test_write_methods_refused(self):
        srv = self.server(identity=self.src)
        for meth in ("POST", "PUT", "PATCH", "DELETE"):
            for p in ("/v0/identity", "/v0/deck/workspaces/identity", "/v0/identity/lease",
                      "/v0/identity/session"):
                with self.subTest(method=meth, path=p):
                    self.assertEqual(self.get(srv, p, method=meth)[0], 405)


class NoWritePathTests(unittest.TestCase):
    """The page has no login, lease or session path, and fails safe to UNAVAILABLE/RX."""

    @classmethod
    def setUpClass(cls):
        cls.html = (UI / "index.html").read_text(encoding="utf-8")
        cls.js = (UI / "deck.js").read_text(encoding="utf-8")

    def test_only_identity_read_paths(self):
        paths = re.findall(r'path: "([^"]+)"', self.js)
        self.assertEqual(sorted(p for p in paths if "identity" in p),
                         ["v0/deck/workspaces/identity", "v0/identity"])
        self.assertEqual(self.js.count("fetch("), 1)
        for word in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "localStorage",
                     "acquire-lease\"", "release-lease\"", "start-session\""):
            self.assertNotIn(word, self.js)

    def test_view_has_no_controls(self):
        view = self.html.split('id="view-identity"', 1)[1].split("</section>", 1)[0]
        for tag in ("<button", "<input", "<select", "<textarea", "<form", "<canvas", "<script", "<a "):
            self.assertNotIn(tag, view)
        self.assertNotRegex(view, r"\son[a-z]+=")
        self.assertNotIn("contenteditable", view)

    def test_tab_nine(self):
        self.assertIn('id="tab-identity" aria-controls="view-identity"', self.html)
        self.assertIn("<kbd>9</kbd> IDENTITY</button>", self.html)
        self.assertIn('aria-label="Views (keys 1-9)"', self.html)
        self.assertIn('"tab-academy", "tab-identity"]', self.js)
        self.assertIn('"#academy", "#identity"]', self.js)
        self.assertIn('"8", "9"].indexOf(ev.key)', self.js)

    def test_ui_fails_safe(self):
        self.assertIn('<td id="identity-status-state" class="stale">UNAVAILABLE/RX</td>', self.html)
        self.assertIn('if (key === "identity") identityUnavailable(null);', self.js)
        self.assertIn("identityUnavailable(null); // and until the first identity view arrives", self.js)
        body = self.js.split("function renderIdentity(d)", 1)[1].split("// -- feeds", 1)[0]
        self.assertIn('if (d.contract !== "borg.core.identity-view") throw new Error', body)
        self.assertIn('if (d.available !== true || d.source !== "simulation") {', body)
        self.assertIn('const IDENTITY_NONE = "no identity source configured (read-only, stage A)";', self.js)
        self.assertIn("identityUnavailable(IDENTITY_NONE);", body)
        # Actions are always shown DISABLED, whatever the data says.
        self.assertIn('a.enabled === false ? "DISABLED" : "DISABLED (invalid flag ignored)"', body)
        # Every value goes through cell()/textContent; nothing builds markup from data.
        self.assertNotRegex(body, r"\.(?:innerHTML|outerHTML)\b|insertAdjacent")
        self.assertNotIn("createElement(", body)


if __name__ == "__main__":
    unittest.main()
