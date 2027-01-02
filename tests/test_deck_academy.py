# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""COMMAND DECK ACADEMY workspace (#52, #49): borg.deck-workspace descriptor,
GET /v0/academy and the read-only UI. Stage A (ADR-0016): loopback only,
the shipped synthetic scenarios and temporary copies, simulated nodes, no RF."""
import copy
import http.client
import json
import os
import pathlib
import re
import shutil
import sys
import tempfile
import threading
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg.academy import scenario as S  # noqa: E402
from borg.core import Registry, academy_view as av, deck  # noqa: E402
from borg.core.http import CoreServer  # noqa: E402
from borg.core.sim import SimulatedNodes, load_manifests  # noqa: E402

UI = ROOT / "src" / "borg" / "core" / "ui"
DIR = ROOT / "contracts" / "academy-scenarios"
SCHEMA = json.loads((ROOT / "contracts" / "deck-workspace.v1.schema.json").read_text(encoding="utf-8"))
VIEW_KEYS = {"contract", "version", "stage", "read_only", "tx_authority", "available",
             "display_state", "source", "backend", "scenario_contract", "files", "invalid",
             "scenarios", "recorded", "transmitted", "note", "actions"}
ENTRY_KEYS = {"id", "title", "emission", "steps", "trainee_steps", "max_points", "trains",
              "supervised", "source", "demo"}
DEMO_KEYS = {"available", "status", "reason", "source", "recorded", "earned", "total", "score", "passed"}
SHIPPED = ["cw-log-dxcc", "stuck-ptt-drill", "voice-simplex-log"]
# Plain action lists for the stuck-PTT drill (written for this test, no sha check).
DRILL_OK = [{"action": "ptt", "target": "sim", "state": False},
            {"action": "tune", "freq_hz": 145500000}]
DRILL_HALF = [{"action": "ptt", "target": "sim", "state": False},
              {"action": "tune", "freq_hz": 145400000}]


def check_view(tc, d):
    tc.assertEqual(set(d), VIEW_KEYS)
    tc.assertEqual((d["contract"], d["version"], d["stage"]), (av.CONTRACT, av.VERSION, "A"))
    tc.assertIs(d["read_only"], True)
    tc.assertIs(d["tx_authority"], False)
    tc.assertIs(d["recorded"], False)
    tc.assertIs(d["transmitted"], False)
    tc.assertIn(d["source"], ("simulation", "none"))  # never "live"
    tc.assertIn(d["display_state"], (av.SIMULATION, av.UNAVAILABLE_RX))
    tc.assertEqual([a["id"] for a in d["actions"]], [a["id"] for a in deck.ACADEMY_WORKSPACE["actions"]])
    for a in d["actions"]:
        tc.assertIs(a["enabled"], False)
        tc.assertIn("read-only", a["reason"])
    for e in d["scenarios"]:
        tc.assertEqual(set(e), ENTRY_KEYS)
        tc.assertEqual(set(e["demo"]), DEMO_KEYS)
        tc.assertEqual((e["source"], e["demo"]["source"], e["demo"]["recorded"]),
                       ("simulation", "simulation", False))
    return d


def assert_unavailable(tc, d):
    check_view(tc, d)
    tc.assertIs(d["available"], False)
    tc.assertEqual((d["display_state"], d["source"]), ("UNAVAILABLE/RX", "none"))
    tc.assertEqual((d["scenarios"], d["files"], d["invalid"]), ([], 0, 0))
    tc.assertIsNotNone(d["backend"]["error"])


class _Tmp(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name)

    def copy_shipped(self):
        d = self.tmp / "scen"
        shutil.copytree(DIR, d)
        return d


class DescriptorTests(unittest.TestCase):
    def test_descriptor_is_valid(self):
        d = deck.ACADEMY_WORKSPACE
        self.assertEqual(deck.validate_workspace(d), [])
        self.assertIs(deck.WORKSPACES["academy"], d)
        self.assertEqual(d["fail_safe"], {"display_state": av.UNAVAILABLE_RX, "tx_authority": False})
        self.assertEqual([(s["path"], s["contract"], s["contract_version"]) for s in d["sources"]],
                         [("v0/academy", av.CONTRACT, av.VERSION)])
        self.assertEqual([(a["id"], a["label"], a["kind"]) for a in d["actions"]], list(av.ACTIONS))

    def test_descriptor_against_schema_constraints(self):
        p = SCHEMA["properties"]
        d = deck.ACADEMY_WORKSPACE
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
        d = copy.deepcopy(deck.ACADEMY_WORKSPACE)
        d["actions"][0]["enabled"] = True
        self.assertTrue(any("enabled" in e for e in deck.validate_workspace(d)))
        d = copy.deepcopy(deck.ACADEMY_WORKSPACE)
        d["read_only"] = False
        self.assertTrue(any("read_only" in e for e in deck.validate_workspace(d)))

    def test_view_pointers_resolve(self):
        v = av.view()
        for panel in deck.ACADEMY_WORKSPACE["layout"]["panels"]:
            for f in panel["fields"]:
                node = v
                for part in f["pointer"].split("/")[1:]:
                    self.assertIn(part, node, f["pointer"])
                    node = node[part]
                if f["format"] == "table":
                    self.assertIsInstance(node, list)

    def test_html_has_every_panel_and_field(self):
        html = (UI / "index.html").read_text(encoding="utf-8")
        for p in deck.ACADEMY_WORKSPACE["layout"]["panels"]:
            self.assertIn(f'id="{p["id"]}"', html)
            for f in p["fields"]:
                with self.subTest(field=f["id"]):
                    self.assertIn(f'id="{p["id"]}-{f["id"]}"', html)


class CatalogTests(unittest.TestCase):
    def fn(self, **kw):
        m = deck.manifest(**kw)
        self.assertEqual(deck.validate_manifest(m), [])
        return {f["id"]: f for f in m["functions"]}["academy-scenarios"]

    def test_function_points_to_the_view_and_stays_simulation(self):
        f = self.fn(academy=av.view())
        self.assertEqual(f["status"], "simulation")
        self.assertIn({"kind": "view", "ref": deck.ACADEMY_WORKSPACE["route"]}, f["pointers"])
        self.assertIn("ACADEMY lists 3 scenarios", f["missing"])
        self.assertIn("#51", f["missing"])

    def test_function_names_an_unreadable_directory(self):
        f = self.fn(academy=av.view(pathlib.Path("/nonexistent-borg-academy")))
        self.assertEqual(f["status"], "simulation")
        self.assertIn("cannot be read", f["missing"])
        self.assertIn("not observed", self.fn()["missing"])


class ListingTests(_Tmp):
    def test_shipped_scenarios_listed(self):
        d = check_view(self, av.view())
        self.assertIs(d["available"], True)
        self.assertEqual((d["display_state"], d["source"]), ("SIMULATION", "simulation"))
        self.assertEqual(d["backend"], {"kind": "scenario-dir", "status": "ok", "error": None})
        self.assertEqual((d["files"], d["invalid"], d["scenario_contract"]),
                         (3, 0, "borg.academy.scenario/v1"))
        got = {e["id"]: e for e in d["scenarios"]}
        self.assertEqual(sorted(got), SHIPPED)
        cw = got["cw-log-dxcc"]
        self.assertEqual((cw["emission"], cw["steps"], cw["trainee_steps"], cw["max_points"]),
                         ("cw", 7, 5, 9))
        self.assertIn("DXCC check from the synthetic prefix table", cw["trains"])
        self.assertEqual(got["stuck-ptt-drill"]["trains"],
                         ["tune the simulated rig", "switch the simulated PTT"])
        v = got["voice-simplex-log"]
        self.assertEqual((v["emission"], v["steps"], v["trainee_steps"], v["max_points"]),
                         ("voice", 10, 9, 12))
        # Same numbers as the loader gives.
        for sid, sc in S.load_all().items():
            self.assertEqual(got[sid]["title"], sc.doc["scenario"]["title"])
            self.assertEqual(got[sid]["max_points"], S.run(sc, [])["total"])

    def test_without_demos_no_demo_run(self):
        for e in av.view()["scenarios"]:
            with self.subTest(scenario=e["id"]):
                self.assertIs(e["demo"]["available"], False)
                self.assertEqual(e["demo"]["status"], "none")
                self.assertTrue(e["demo"]["reason"].startswith("no demo run"))
                self.assertIsNone(e["demo"]["score"])

    def test_shipped_reference_runs_reach_full_points(self):
        # A scenario change without an updated reference (stale) fails here.
        d = check_view(self, av.view(DIR, av.load_demos()))
        got = {e["id"]: e for e in d["scenarios"]}
        self.assertEqual(sorted(got), SHIPPED)
        for sid, e in got.items():
            with self.subTest(scenario=sid):
                dm = e["demo"]
                self.assertEqual((dm["available"], dm["status"], dm["passed"], dm["score"]),
                                 (True, "ok", True, 1.0), dm["reason"])
                self.assertEqual(dm["earned"], e["max_points"])
                self.assertEqual(dm["total"], e["max_points"])
                self.assertTrue(dm["reason"].startswith(
                    f"reference run: {e['max_points']}/{e['max_points']} (simulation, not recorded)"))

    def test_stale_reference_is_not_run(self):
        d = self.copy_shipped()
        f = d / "stuck-ptt-drill.v1.json"
        f.write_bytes(f.read_bytes() + b"\n")  # same JSON, other bytes
        calls = []
        orig = S.run
        S.run = lambda *a, **k: calls.append(a[0].id) or orig(*a, **k)
        try:
            v = check_view(self, av.view(d, av.load_demos(d / "reference")))
        finally:
            S.run = orig
        got = {e["id"]: e["demo"] for e in v["scenarios"]}
        dm = got["stuck-ptt-drill"]
        self.assertEqual((dm["available"], dm["status"], dm["score"]), (False, "stale", None))
        self.assertIn("stale, not run", dm["reason"])
        self.assertNotIn("stuck-ptt-drill", calls)
        self.assertEqual(got["cw-log-dxcc"]["status"], "ok")
        self.assertNotIn(str(self.tmp), json.dumps(v))

    def test_invalid_or_unreadable_references(self):
        d = self.copy_shipped()
        ref = d / "reference"
        (ref / "cw-log-dxcc.actions.json").write_text("{not json", encoding="utf-8")
        doc = json.loads((ref / "stuck-ptt-drill.actions.json").read_text(encoding="utf-8"))
        doc["actions"][0]["target"] = "rig"
        (ref / "stuck-ptt-drill.actions.json").write_text(json.dumps(doc), encoding="utf-8")
        got = {e["id"]: e["demo"] for e in av.view(d, av.load_demos(ref))["scenarios"]}
        self.assertEqual(got["cw-log-dxcc"]["status"], "invalid")
        self.assertEqual(got["stuck-ptt-drill"]["status"], "invalid")
        self.assertIn("refused", got["stuck-ptt-drill"]["reason"])
        self.assertEqual(got["voice-simplex-log"]["status"], "ok")
        # No reference directory: no demo run; an unreadable one: invalid, scenarios still shown.
        for demos, status in ((av.load_demos(self.tmp / "missing"), "none"),
                              (av.load_demos(None), "none")):
            v = check_view(self, av.view(d, demos))
            self.assertEqual({e["demo"]["status"] for e in v["scenarios"]}, {status})
        if not (hasattr(os, "geteuid") and os.geteuid() == 0):
            ref.chmod(0)
            self.addCleanup(ref.chmod, 0o755)
            v = check_view(self, av.view(d, av.load_demos(ref)))
            self.assertIs(v["available"], True)
            self.assertEqual({e["demo"]["status"] for e in v["scenarios"]}, {"invalid"})

    def test_invalid_scenarios_counted_not_shown(self):
        d = self.copy_shipped()
        (d / "broken.v1.json").write_text("{not json", encoding="utf-8")
        doc = json.loads((DIR / "stuck-ptt-drill.v1.json").read_text(encoding="utf-8"))
        bad = copy.deepcopy(doc)
        bad["scenario"]["id"] = "bad-version"
        bad["version"] = 2
        (d / "bad-version.v1.json").write_text(json.dumps(bad), encoding="utf-8")
        refused = copy.deepcopy(doc)
        refused["scenario"]["id"] = "real-ptt"
        refused["steps"][1]["target"] = "rig"  # PTT on real hardware: refused by the loader
        (d / "real-ptt.v1.json").write_text(json.dumps(refused), encoding="utf-8")
        (d / "zz-dupe.v1.json").write_text(json.dumps(doc), encoding="utf-8")  # duplicate id
        (d / "dir.v1.json").mkdir()
        os.symlink(d / "stuck-ptt-drill.v1.json", d / "link.v1.json")
        (d / "notes.txt").write_text("ignored", encoding="utf-8")
        v = check_view(self, av.view(d))
        self.assertIs(v["available"], True)
        self.assertEqual((v["files"], v["invalid"]), (9, 6))
        self.assertEqual(sorted(e["id"] for e in v["scenarios"]), SHIPPED)
        self.assertNotIn(str(self.tmp), json.dumps(v))  # no path leak

    def test_unreadable_directory_is_unavailable(self):
        missing = self.tmp / "missing"
        f = self.tmp / "file"
        f.write_text("x", encoding="utf-8")
        for path in (missing, f):
            with self.subTest(path=path.name):
                assert_unavailable(self, av.view(path))
        self.assertFalse(missing.exists())  # never created
        d = av.view(None)
        assert_unavailable(self, d)
        self.assertEqual(d["backend"]["status"], "none")
        self.assertIs(av.available(missing), False)
        self.assertIs(av.available(DIR), True)

    def test_too_many_files_is_unavailable(self):
        d = self.tmp / "many"
        d.mkdir()
        for i in range(av.MAX_FILES + 1):
            (d / f"s{i:03}.v1.json").write_text("{}", encoding="utf-8")
        assert_unavailable(self, av.view(d))

    def test_permission_error_is_unavailable(self):
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            self.skipTest("root reads any directory")
        d = self.copy_shipped()
        d.chmod(0)
        self.addCleanup(d.chmod, 0o755)
        v = av.view(d)
        assert_unavailable(self, v)
        self.assertEqual(v["backend"]["error"], "PermissionError")  # type only, no path


class DemoTests(unittest.TestCase):
    def drill(self, actions):
        d = check_view(self, av.view(DIR, demos={"stuck-ptt-drill": actions}))
        return {e["id"]: e["demo"] for e in d["scenarios"]}

    def test_demo_score_is_deterministic(self):
        first = self.drill(DRILL_OK)
        self.assertEqual(first["stuck-ptt-drill"],
                         {"available": True, "status": "ok",
                          "reason": first["stuck-ptt-drill"]["reason"],
                          "source": "simulation", "recorded": False, "earned": 4, "total": 4,
                          "score": 1.0, "passed": True})
        for _ in range(3):
            self.assertEqual(self.drill(DRILL_OK), first)
        half = self.drill(DRILL_HALF)["stuck-ptt-drill"]
        self.assertEqual((half["earned"], half["total"], half["score"], half["passed"]),
                         (3, 4, 0.75, False))
        self.assertEqual(self.drill(DRILL_HALF)["stuck-ptt-drill"], half)
        # The other scenarios without reference actions still show no demo run.
        self.assertIs(first["cw-log-dxcc"]["available"], False)

    def test_invalid_or_refused_demo_actions_give_no_demo_run(self):
        for actions in ([{"action": "ptt", "target": "rig", "state": False}],
                        [{"action": "dance"}], "not a list"):
            with self.subTest(actions=actions):
                dm = self.drill(actions)["stuck-ptt-drill"]
                self.assertIs(dm["available"], False)
                self.assertIn("invalid", dm["reason"])

    def test_demo_run_records_nothing(self):
        calls = []
        orig = S.record
        S.record = lambda *a, **k: calls.append(a)
        try:
            self.drill(DRILL_OK)
        finally:
            S.record = orig
        self.assertEqual(calls, [])


class _Server(unittest.TestCase):
    def setUp(self):
        self.lock = threading.Lock()
        self.reg = Registry(heartbeat_ttl_s=5)
        self.clock = lambda: 100.0
        SimulatedNodes(self.reg, load_manifests(ROOT / "contracts" / "examples"), self.clock, self.lock)

    def server(self, **kw):
        srv = CoreServer(self.reg, host="127.0.0.1", clock=self.clock, lock=self.lock,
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
            conn.endheaders()
            r = conn.getresponse()
            return r.status, r.read()
        finally:
            conn.close()


class AcademyHttpTests(_Server):
    def academy(self, srv):
        code, body = self.get(srv, "/v0/academy")
        self.assertEqual(code, 200, body)
        return check_view(self, json.loads(body))

    def test_descriptor_is_served(self):
        srv = self.server()
        code, body = self.get(srv, "/v0/deck/workspaces/academy")
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(body), deck.ACADEMY_WORKSPACE)
        for path in ("/v0/deck/workspaces/academy/", "/v0/deck/workspaces/ACADEMY"):
            with self.subTest(path=path):
                self.assertEqual(self.get(srv, path)[0], 404)

    def test_shipped_scenarios_served_and_in_catalog(self):
        srv = self.server()
        d = self.academy(srv)
        self.assertEqual((d["available"], d["source"]), (True, "simulation"))
        self.assertEqual(sorted(e["id"] for e in d["scenarios"]), SHIPPED)
        # The core loads the shipped reference action sets and passes them as demos.
        self.assertEqual({e["id"]: (e["demo"]["status"], e["demo"]["earned"]) for e in d["scenarios"]},
                         {"cw-log-dxcc": ("ok", 9), "stuck-ptt-drill": ("ok", 4),
                          "voice-simplex-log": ("ok", 12)})
        m = json.loads(self.get(srv, "/v0/deck/modules")[1])
        f = {x["id"]: x for x in m["functions"]}["academy-scenarios"]
        self.assertEqual(f["status"], "simulation")
        self.assertIn("ACADEMY lists 3 scenarios", f["missing"])

    def test_unreadable_directory_is_unavailable(self):
        with tempfile.TemporaryDirectory() as tmp:
            srv = self.server(academy_dir=pathlib.Path(tmp) / "missing")
            assert_unavailable(self, self.academy(srv))
            m = json.loads(self.get(srv, "/v0/deck/modules")[1])
            f = {x["id"]: x for x in m["functions"]}["academy-scenarios"]
            self.assertEqual(f["status"], "simulation")
            self.assertIn("cannot be read", f["missing"])

    def test_reference_dir_none_gives_no_demo_run(self):
        d = self.academy(self.server(academy_reference_dir=None))
        self.assertEqual({e["demo"]["status"] for e in d["scenarios"]}, {"none"})

    def test_query_refused(self):
        srv = self.server()
        for q in ("?demo=1", "?record=1", "?x=1"):
            with self.subTest(q=q):
                self.assertEqual(self.get(srv, "/v0/academy" + q)[0], 400)

    def test_write_methods_refused(self):
        srv = self.server()
        for m in ("POST", "PUT", "PATCH", "DELETE"):
            for p in ("/v0/academy", "/v0/deck/workspaces/academy", "/v0/academy/session",
                      "/v0/academy/run"):
                with self.subTest(method=m, path=p):
                    self.assertEqual(self.get(srv, p, method=m)[0], 405)

    def test_core_server_refuses_non_loopback(self):
        with self.assertRaises(ValueError):
            CoreServer(self.reg, host="0.0.0.0")


class NoWritePathTests(_Server):
    """The served page has no session, supervisor or record path for the academy."""

    @classmethod
    def setUpClass(cls):
        cls.served = {name: (UI / name).read_text(encoding="utf-8")
                      for name in ("index.html", "deck.js", "deck.css")}

    def test_served_assets_match_and_have_no_write_methods(self):
        srv = self.server()
        for name, t in self.served.items():
            with self.subTest(file=name):
                code, body = self.get(srv, "/ui/" + name)
                self.assertEqual((code, body.decode("utf-8")), (200, t))
                self.assertIsNone(re.search(r"\b(?:POST|PUT|PATCH|DELETE)\b", t, re.I))
                self.assertNotIn("method:", t.replace('method: "GET"', ""))

    def test_only_academy_read_paths(self):
        js = self.served["deck.js"]
        paths = re.findall(r'path: "([^"]+)"', js)
        self.assertEqual(sorted(p for p in paths if "academy" in p),
                         ["v0/academy", "v0/deck/workspaces/academy"])
        self.assertEqual(js.count("fetch("), 1)
        self.assertIn('fetch(API_BASE + f.path + (f.query ? f.query() : ""), { method: "GET",', js)
        for word in ("start-session\"", "supervise\"", "record(", "localStorage"):
            self.assertNotIn(word, js)

    def test_view_has_no_controls(self):
        html = self.served["index.html"]
        view = html.split('id="view-academy"', 1)[1].split("</section>", 1)[0]
        for tag in ("<button", "<input", "<select", "<textarea", "<form", "<canvas", "<script", "<a "):
            self.assertNotIn(tag, view)
        self.assertNotRegex(view, r"\son[a-z]+=")

    def test_ui_fails_safe_and_shows_only_simulation(self):
        html, js = self.served["index.html"], self.served["deck.js"]
        self.assertIn('<td id="academy-status-state" class="stale">UNAVAILABLE/RX</td>', html)
        self.assertIn('if (key === "academy") academyUnavailable(null);', js)
        self.assertIn("academyUnavailable(null); // and until the first academy view arrives", js)
        self.assertIn('if (d.available !== true || d.source !== "simulation") {', js)
        self.assertIn('id="tab-academy"', html)
        self.assertIn('"#spectrum", "#academy", "#identity"]', js)
        self.assertIn('"tab-spectrum", "tab-academy", "tab-identity"]', js)
        self.assertIn('"reference run: "', js)
        html = (UI / "index.html").read_text(encoding="utf-8")
        self.assertNotIn("has no reference actions", html)
        self.assertIn("replayed in memory from the reference action sets", html)
        self.assertIn('dm.status !== "ok"', js)  # stale or invalid demos never show a score


if __name__ == "__main__":
    unittest.main()
