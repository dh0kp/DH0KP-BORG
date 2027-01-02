# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""COMMAND DECK LOG workspace (#275, #31): borg.deck-workspace descriptor,
GET /v0/log and the read-only UI. Stage A (ADR-0016): loopback only, temporary
logbooks with invented callsigns and a synthetic CTY table, simulated nodes."""
import copy
import hashlib
import http.client
import json
import os
import pathlib
import re
import sqlite3
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg.core import Registry, deck, log_view  # noqa: E402
from borg.core.http import CoreServer  # noqa: E402
from borg.core.sim import SimulatedNodes, load_manifests  # noqa: E402
from borg.logbook import Entry, Kind, Logbook, Path  # noqa: E402
from borg.logbook.cty import CtyTable  # noqa: E402

UI = ROOT / "src" / "borg" / "core" / "ui"
T0 = datetime(2026, 12, 27, 18, 30, 0, tzinfo=timezone.utc)
SAMPLE = """\
Testland:                 14:  28:  EU:   50.00:    -8.00:    -1.0:  QA:
    QA,QB,=VER20261224;
"""
TABLE = CtyTable.parse(SAMPLE, sha256="ab" * 32)
VIEW_KEYS = {"contract", "version", "stage", "read_only", "tx_authority", "available",
             "display_state", "source", "schema", "total", "logbook_total", "filter", "limit", "offset", "next_offset",
             "entries", "counts", "dxcc_coverage", "actions"}
EMPTY_COUNTS = {"band": [], "mode": [], "kind": [], "country": [], "dxcc_check": []}


def _swl(call, minutes, **kw):
    base = dict(kind=Kind.SWL, call_raw=call, start_utc=T0 + timedelta(minutes=minutes),
                rx_mhz=145.5, mode="FM", path=Path.DIRECT)
    base.update(kw)
    return Entry(**base)


def make_logbook(path, n_extra=0):
    """Invented callsigns only. Returns the ids: newest first. Built in memory and
    written to `path` in one backup: one commit per entry on disk is slow (#302)."""
    lb = Logbook(":memory:", cty=TABLE)
    try:
        ids = [
            lb.add(_swl("QA1AB", 0, owner_id="u-trainee-1", notes="private note",
                        locator="JO31")),
            lb.add(_swl("QB2CD", 1, rx_mhz=14.074, mode="FT8", extra={"COUNTRY": "Elsewhere"},
                        country="FR")),
            lb.add(_swl("ZZ9ZZ", 2, rx_mhz=7.074, mode="FT8")),
            lb.add(Entry(kind=Kind.RX_EVENT, start_utc=T0 + timedelta(minutes=3), rx_mhz=145.5,
                         mode="FM")),
        ]
        cand = lb.add(Entry(kind=Kind.QSO_CANDIDATE, call_raw="QA3EF",
                            start_utc=T0 + timedelta(minutes=4), tx_mhz=14.2, rx_mhz=14.2,
                            mode="SSB", path=Path.DIRECT, rst_sent="59", rst_rcvd="57"))
        lb.confirm_qso(cand, operator="Op Invented", own_call="Q0TEST",
                       at=T0 + timedelta(minutes=10))
        ids.append(cand)
        for i in range(n_extra):
            ids.append(lb.add(_swl(f"QA{i % 10}X{chr(65 + i // 10 % 26)}{chr(65 + i // 260)}",
                                   10 + i)))
        dst = sqlite3.connect(path)
        try:
            lb.db.backup(dst)
        finally:
            dst.close()
    finally:
        lb.close()
    return ids[::-1]


def _digest(path):
    return hashlib.sha256(pathlib.Path(path).read_bytes()).hexdigest()


class _Server(unittest.TestCase):
    def setUp(self):
        self.lock = threading.Lock()
        self.reg = Registry(heartbeat_ttl_s=5)
        self.clock = lambda: 100.0
        SimulatedNodes(self.reg, load_manifests(ROOT / "contracts" / "examples"), self.clock, self.lock)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name)

    def server(self, **kw):
        srv = CoreServer(self.reg, host="127.0.0.1", clock=self.clock, lock=self.lock, **kw).start(poll_interval_s=0.02)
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

    def log(self, srv, query=""):
        code, body = self.get(srv, "/v0/log" + query)
        self.assertEqual(code, 200, body)
        d = json.loads(body)
        self.assertEqual(set(d), VIEW_KEYS)
        self.assertEqual((d["contract"], d["version"], d["stage"]), ("borg.core.log-view", "0.4", "A"))
        self.assertIs(d["read_only"], True)
        self.assertIs(d["tx_authority"], False)
        self.assertEqual([a["id"] for a in d["actions"]], [a["id"] for a in deck.LOG_WORKSPACE["actions"]])
        for a in d["actions"]:
            self.assertIs(a["enabled"], False)
            self.assertIn("read-only", a["reason"])
        self.assertNotIn("owner", body.decode())
        return d

    def assert_unavailable(self, d):
        self.assertIs(d["available"], False)
        self.assertEqual(d["display_state"], "UNAVAILABLE/RX")
        self.assertEqual((d["entries"], d["total"], d["schema"], d["next_offset"]), ([], 0, None, None))
        self.assertEqual(d["counts"], EMPTY_COUNTS)
        self.assertIsNotNone(d["source"]["error"])


class DescriptorTests(unittest.TestCase):
    def test_log_descriptor_is_valid(self):
        self.assertEqual(deck.validate_workspace(deck.LOG_WORKSPACE), [])
        self.assertEqual(deck.WORKSPACES["log"], deck.LOG_WORKSPACE)
        d = deck.LOG_WORKSPACE
        self.assertEqual(d["fail_safe"], {"display_state": log_view.UNAVAILABLE_RX, "tx_authority": False})
        self.assertEqual([(s["path"], s["contract"], s["contract_version"]) for s in d["sources"]],
                         [("v0/log", log_view.CONTRACT, log_view.VERSION)])
        self.assertEqual([(a["id"], a["label"], a["kind"]) for a in d["actions"]], list(log_view.ACTIONS))

    def test_log_descriptor_against_schema_constraints(self):
        schema = json.loads((ROOT / "contracts" / "deck-workspace.v1.schema.json").read_text(encoding="utf-8"))
        p = schema["properties"]
        d = deck.LOG_WORKSPACE
        self.assertEqual(set(d), set(schema["required"]))
        self.assertEqual(d["contract"], p["contract"]["const"])
        self.assertEqual(d["version"], p["version"]["const"])
        self.assertIn(d["stage"], p["stage"]["enum"])
        self.assertRegex(d["fail_safe"]["display_state"], p["fail_safe"]["properties"]["display_state"]["pattern"])
        idp = schema["$defs"]["id"]["pattern"]
        fmts = p["layout"]["properties"]["panels"]["items"]["properties"]["fields"]["items"]["properties"]["format"]["enum"]
        for panel in d["layout"]["panels"]:
            self.assertRegex(panel["id"], idp)
            for f in panel["fields"]:
                self.assertRegex(f["id"], idp)
                self.assertIn(f["format"], fmts)
        for a in d["actions"]:
            self.assertIn(a["kind"], p["actions"]["items"]["properties"]["kind"]["enum"])

    def test_invalid_log_descriptor_rejected(self):
        d = copy.deepcopy(deck.LOG_WORKSPACE)
        d["actions"][0]["enabled"] = True
        self.assertTrue(any("enabled" in e for e in deck.validate_workspace(d)))
        d = copy.deepcopy(deck.LOG_WORKSPACE)
        d["fail_safe"]["display_state"] = "UNAVAILABLE"
        self.assertTrue(any("display_state" in e for e in deck.validate_workspace(d)))

    def test_view_pointers_resolve(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "log.sqlite"
            make_logbook(path)
            v = log_view.view(log_view.LogReader(path))
        for panel in deck.LOG_WORKSPACE["layout"]["panels"]:
            for f in panel["fields"]:
                node = v
                for part in f["pointer"].split("/")[1:]:
                    self.assertIn(part, node, f["pointer"])
                    node = node[part]
                if f["format"] == "table":
                    self.assertIsInstance(node, list)

    def test_html_has_every_panel_and_field(self):
        html = (UI / "index.html").read_text(encoding="utf-8")
        for p in deck.LOG_WORKSPACE["layout"]["panels"]:
            self.assertIn(f'id="{p["id"]}"', html)
            for f in p["fields"]:
                with self.subTest(field=f["id"]):
                    self.assertIn(f'id="{p["id"]}-{f["id"]}"', html)

    def test_manifest_lists_log(self):
        m = {x["id"]: x for x in deck.manifest()["modules"]}["log"]
        self.assertEqual((m["state"], m["route"]), ("available", deck.LOG_WORKSPACE["route"]))
        self.assertEqual(m["sources"], ["v0/log", "v0/deck/workspaces/log"])
        self.assertEqual({x["id"]: x for x in deck.manifest({"log"})["modules"]}["log"]["state"], "offline")


class PageTests(unittest.TestCase):
    def test_page_limits(self):
        self.assertEqual(log_view.parse_page({}), (50, 0))
        self.assertEqual(log_view.parse_page({"limit": "200", "offset": "7"}), (200, 7))
        for q in ({"limit": "0"}, {"limit": "201"}, {"limit": "-1"}, {"limit": "1e3"},
                  {"limit": " 5"}, {"offset": "-1"}, {"offset": "x"}, {"limit": "\u0661"},
                  {"offset": "99999999999"}, {"owner": "station"}, {"kind": "qso"}):
            with self.subTest(q=q), self.assertRaises(ValueError):
                log_view.parse_page(q)


class LogViewTests(_Server):
    def test_descriptor_is_served(self):
        srv = self.server()
        code, body = self.get(srv, "/v0/deck/workspaces/log")
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(body), deck.LOG_WORKSPACE)
        self.assertEqual(self.get(srv, "/v0/deck/workspaces/log/")[0], 404)

    def test_no_logbook_is_unavailable(self):
        srv = self.server()
        d = self.log(srv)
        self.assert_unavailable(d)
        self.assertEqual(d["source"], {"kind": "none", "status": "none", "error": "no logbook configured"})
        modules = {m["id"]: m["state"] for m in json.loads(self.get(srv, "/v0/deck/modules")[1])["modules"]}
        self.assertEqual(modules["log"], "offline")

    def test_entries_newest_first_with_hint_and_counts(self):
        path = self.tmp / "log.sqlite"
        ids = make_logbook(path)
        srv = self.server(logbook=log_view.LogReader(path))
        d = self.log(srv)
        self.assertIs(d["available"], True)
        self.assertEqual((d["display_state"], d["schema"], d["total"]), ("AVAILABLE", 2, 5))
        self.assertEqual(d["source"], {"kind": "sqlite", "status": "ok", "error": None})
        self.assertEqual([e["id"] for e in d["entries"]], ids)
        self.assertIsNone(d["next_offset"])
        for e in d["entries"]:
            self.assertEqual(set(e), set(log_view.ENTRY_FIELDS))
        by_call = {e["call"]: e for e in d["entries"]}
        qso = by_call["QA3EF"]
        self.assertEqual((qso["kind"], qso["operator_confirmed"], qso["band"], qso["tx_mhz"]),
                         ("qso", True, "20m", 14.2))
        self.assertEqual(by_call["QA1AB"]["dxcc"],
                         {"entity": "Testland", "prefix": "QA", "is_dxcc": True, "adif_check": None,
                          "mismatch": False, "cty_version": "20261224"})
        self.assertEqual((by_call["QB2CD"]["dxcc"]["adif_check"], by_call["QB2CD"]["dxcc"]["mismatch"]),
                         ("mismatch", True))
        self.assertIsNone(by_call["ZZ9ZZ"]["dxcc"]["entity"])  # looked up, no match
        self.assertIsNone(by_call[None]["dxcc"])               # rx_event: no callsign, no hint
        c = d["counts"]
        self.assertEqual(c["band"], [{"value": "20m", "count": 2}, {"value": "2m", "count": 2},
                                     {"value": "40m", "count": 1}])
        self.assertEqual(c["mode"], [{"value": "FM", "count": 2}, {"value": "FT8", "count": 2},
                                     {"value": "SSB", "count": 1}])
        self.assertEqual(c["kind"], [{"value": "qso", "count": 1}, {"value": "rx_event", "count": 1},
                                     {"value": "swl", "count": 3}])
        self.assertEqual(c["dxcc_check"], [{"value": "mismatch", "count": 1}, {"value": "none", "count": 3}])
        self.assertEqual(c["country"], [{"value": "FR", "count": 1}, {"value": "none", "count": 4}])
        self.assertEqual((by_call["QB2CD"]["country"], by_call["QA1AB"]["country"]), ("FR", None))
        modules = {m["id"]: m["state"] for m in json.loads(self.get(srv, "/v0/deck/modules")[1])["modules"]}
        self.assertEqual(modules["log"], "available")

    def test_no_owner_or_personal_fields(self):
        path = self.tmp / "log.sqlite"
        make_logbook(path)
        body = self.get(self.server(logbook=log_view.LogReader(path)), "/v0/log")[1].decode()
        for secret in ("owner", "u-trainee-1", "private note", "JO31", "Op Invented", "Q0TEST",
                       "operator_confirmed_by", "call_checked_by", "locator", "notes", "extra",
                       "Elsewhere", "rst_", "own_call"):
            with self.subTest(secret=secret):
                self.assertNotIn(secret, body)

    def test_pagination(self):
        path = self.tmp / "log.sqlite"
        ids = make_logbook(path, n_extra=250)
        srv = self.server(logbook=log_view.LogReader(path))
        d = self.log(srv, "?limit=200")
        self.assertEqual((len(d["entries"]), d["total"], d["limit"], d["next_offset"]), (200, 255, 200, 200))
        d2 = self.log(srv, "?limit=200&offset=200")
        self.assertEqual((len(d2["entries"]), d2["next_offset"]), (55, None))
        self.assertEqual([e["id"] for e in d["entries"] + d2["entries"]], ids)
        self.assertEqual(len(self.log(srv)["entries"]), log_view.DEFAULT_LIMIT)
        self.assertEqual(self.log(srv, "?offset=1000")["entries"], [])
        for q in ("?limit=201", "?limit=0", "?offset=-1", "?owner=station", "?limit=abc"):
            with self.subTest(q=q):
                self.assertEqual(self.get(srv, "/v0/log" + q)[0], 400)

    def test_search_filters_like_the_cli(self):
        path = self.tmp / "log.sqlite"
        ids = make_logbook(path)
        before = _digest(path)
        srv = self.server(logbook=log_view.LogReader(path))
        calls = lambda q: [e["call"] for e in self.log(srv, q)["entries"]]
        self.assertEqual(calls("?call=QA*"), ["QA3EF", "QA1AB"])
        self.assertEqual(calls("?call=qa1ab"), ["QA1AB"])
        self.assertEqual(calls("?call=Q%3F2CD"), ["QB2CD"])
        self.assertEqual(calls("?band=20m"), ["QA3EF", "QB2CD"])
        self.assertEqual(calls("?mode=ft8"), ["ZZ9ZZ", "QB2CD"])
        self.assertEqual(calls("?band=20m&mode=FT8"), ["QB2CD"])
        self.assertEqual(calls("?path=unknown"), [None])          # the rx_event
        since = (T0 + timedelta(minutes=2)).isoformat().replace("+", "%2B")
        self.assertEqual(calls("?since=" + since), ["QA3EF", None, "ZZ9ZZ"])
        self.assertEqual(calls("?until=" + since), ["QB2CD", "QA1AB"])
        self.assertEqual(calls("?since=2027-01-01"), [])
        d = self.log(srv, "?mode=FT8&limit=1")
        self.assertEqual((d["total"], d["logbook_total"], len(d["entries"]), d["next_offset"]), (2, 5, 1, 1))
        self.assertEqual(d["filter"], {"call": None, "band": None, "mode": "FT8", "path": None,
                                       "since": None, "until": None, "country": None})
        self.assertEqual(calls("?country=fr"), ["QB2CD"])
        self.assertEqual(len(calls("?country=none")), 4)
        self.assertEqual(self.get(srv, "/v0/log?country=ZZ")[0], 400)
        self.assertEqual(self.log(srv, "?mode=FT8&limit=1&offset=1")["next_offset"], None)
        self.assertEqual(sum(c["count"] for c in d["counts"]["kind"]), 5)   # counts stay whole
        full = self.log(srv)
        self.assertIsNone(full["filter"])
        self.assertEqual((full["total"], full["logbook_total"]), (5, 5))
        self.assertEqual([e["id"] for e in full["entries"]], ids)
        self.assertEqual(_digest(path), before)                   # searching writes nothing

    def test_search_refuses_bad_criteria(self):
        path = self.tmp / "log.sqlite"
        make_logbook(path)
        srv = self.server(logbook=log_view.LogReader(path))
        self.assertIsNone(self.log(srv, "?call=&band=")["filter"])   # empty fields: no criterion
        for q in ("?call=QA%25", "?band=21m", "?path=radio", "?since=2026-12-27T18:00",
                  "?since=2027-01-02&until=2027-01-01", "?mode=" + "A" * 65, "?call=%C3%84",
                  "?mode=%0A", "?kind=qso", "?owner=station"):
            with self.subTest(q=q):
                self.assertEqual(self.get(srv, "/v0/log" + q)[0], 400)

    def test_search_without_logbook_is_unavailable(self):
        srv = self.server()
        d = self.log(srv, "?call=QA*")
        self.assertFalse(d["available"])
        self.assertEqual((d["entries"], d["total"], d["logbook_total"]), ([], 0, 0))

    def test_parse_query(self):
        self.assertEqual(log_view.parse_query({}), (50, 0, None))
        limit, offset, flt = log_view.parse_query({"limit": "5", "band": "20M", "path": "direct"})
        self.assertEqual((limit, offset, flt.band, flt.path), (5, 0, "20m", Path.DIRECT))

    def test_missing_path_is_unavailable_and_never_created(self):
        cases = [self.tmp / "missing.sqlite", self.tmp / "nodir" / "missing.sqlite", self.tmp]
        for path in cases:
            with self.subTest(path=path.name):
                before = sorted(p.name for p in self.tmp.rglob("*"))
                srv = self.server(logbook=log_view.LogReader(path))
                self.assert_unavailable(self.log(srv))
                self.assertNotIn(str(self.tmp), self.get(srv, "/v0/log")[1].decode())  # no path leak
                modules = {m["id"]: m["state"] for m in json.loads(self.get(srv, "/v0/deck/modules")[1])["modules"]}
                self.assertEqual(modules["log"], "offline")
                self.assertEqual(sorted(p.name for p in self.tmp.rglob("*")), before)

    def test_unreadable_files_are_unavailable(self):
        garbage = self.tmp / "garbage.sqlite"
        garbage.write_bytes(b"not a database at all" * 100)
        empty = self.tmp / "empty.sqlite"
        empty.write_bytes(b"")
        foreign = self.tmp / "foreign.sqlite"
        con = sqlite3.connect(foreign)
        con.execute("CREATE TABLE other (x)")
        con.commit()
        con.close()
        newer = self.tmp / "newer.sqlite"
        make_logbook(newer)
        con = sqlite3.connect(newer)
        con.execute("PRAGMA user_version = 3")
        con.commit()
        con.close()
        broken = self.tmp / "broken.sqlite"
        make_logbook(broken)
        con = sqlite3.connect(broken)
        con.execute("UPDATE entries SET data = '{\"kind\": \"nope\"}' WHERE rowid = 1")
        con.commit()
        con.close()
        for path in (garbage, empty, foreign, newer, broken):
            with self.subTest(file=path.name):
                digest = _digest(path)
                srv = self.server(logbook=log_view.LogReader(path))
                d = self.log(srv)
                self.assert_unavailable(d)
                self.assertEqual(d["source"]["status"], "error")
                self.assertEqual(_digest(path), digest)

    def test_read_only_open_changes_nothing(self):
        path = self.tmp / "log.sqlite"
        make_logbook(path)
        before = sorted(p.name for p in self.tmp.iterdir())
        digest, mtime = _digest(path), os.stat(path).st_mtime_ns
        srv = self.server(logbook=log_view.LogReader(path))
        for _ in range(3):
            self.assertIs(self.log(srv)["available"], True)
        self.get(srv, "/v0/deck/modules")
        self.assertEqual((_digest(path), os.stat(path).st_mtime_ns), (digest, mtime))
        self.assertEqual(sorted(p.name for p in self.tmp.iterdir()), before)  # no journal, no wal

    def test_schema_1_logbook_has_no_hints(self):
        path = self.tmp / "old.sqlite"
        make_logbook(path)
        con = sqlite3.connect(path)
        con.execute("DROP TABLE dxcc_hints")
        con.execute("PRAGMA user_version = 1")
        con.commit()
        con.close()
        d = self.log(self.server(logbook=log_view.LogReader(path)))
        self.assertIs(d["available"], True)
        self.assertEqual((d["schema"], d["total"], d["counts"]["dxcc_check"]), (1, 5, []))
        self.assertTrue(all(e["dxcc"] is None for e in d["entries"]))

    def test_write_methods_refused(self):
        path = self.tmp / "log.sqlite"
        make_logbook(path)
        digest = _digest(path)
        srv = self.server(logbook=log_view.LogReader(path))
        for m in ("POST", "PUT", "PATCH", "DELETE"):
            for p in ("/v0/log", "/v0/deck/workspaces/log", "/v0/log/entries", "/v0/log?limit=1"):
                with self.subTest(method=m, path=p):
                    self.assertEqual(self.get(srv, p, method=m)[0], 405)
        self.assertEqual(_digest(path), digest)

    def test_core_server_refuses_non_loopback(self):
        with self.assertRaises(ValueError):
            CoreServer(self.reg, host="0.0.0.0", logbook=log_view.LogReader(self.tmp / "x"))


class NoWritePathTests(_Server):
    """The served page has no write path for the logbook."""

    def setUp(self):
        super().setUp()
        srv = self.server()
        self.served = {}
        for name in ("index.html", "deck.js", "deck.css"):
            code, body = self.get(srv, "/ui/" + name)
            self.assertEqual(code, 200)
            self.served[name] = body.decode("utf-8")

    def test_no_write_methods_in_served_assets(self):
        for name, t in self.served.items():
            with self.subTest(file=name):
                self.assertIsNone(re.search(r"\b(?:POST|PUT|PATCH|DELETE)\b", t, re.I))
                self.assertNotIn("method:", t.replace('method: "GET"', ""))

    def test_only_log_read_paths(self):
        js = self.served["deck.js"]
        paths = re.findall(r'path: "([^"]+)"', js)
        self.assertEqual(sorted(p for p in paths if "log" in p), ["v0/deck/workspaces/log", "v0/log"])
        self.assertEqual(js.count("fetch("), 1)
        self.assertIn('fetch(API_BASE + f.path + (f.query ? f.query() : ""), { method: "GET",', js)
        for word in ("confirm_qso", "import_into", "correct(", "export-adif"):
            self.assertNotIn(word, js)

    def test_ui_search_only_from_the_fragment(self):
        js, html = self.served["deck.js"], self.served["index.html"]
        self.assertIn('log: { path: "v0/log", query: logQuery,', js)
        self.assertIn('const LOG_SEARCH_KEYS = ["call", "band", "mode", "path", "since", "until", "country"];', js)
        self.assertIn('out.push(k + "=" + encodeURIComponent(v))', js)      # values are encoded, keys fixed
        self.assertIn("v.length <= 64", js)
        self.assertIn('if (base === "#log" && setLogSearch(', js)
        self.assertIn('invalidate("log");', js)                             # old entries never shown
        self.assertIn("if (f.query && f.query() !== asked) { stale = true; invalidate(key); return; }", js)
        self.assertIn("if (stale) poll(key);", js)
        self.assertIn('id="log-status-filter"', html)
        self.assertNotIn("<input", html)
        self.assertNotIn("<form", html)

    def test_ui_fails_safe_to_unavailable(self):
        html, js = self.served["index.html"], self.served["deck.js"]
        self.assertIn('<td id="log-status-state" class="stale">UNAVAILABLE/RX</td>', html)
        self.assertIn('const UNAVAILABLE_RX = "UNAVAILABLE/RX";', js)
        self.assertIn('if (key === "log") logUnavailable(null);', js)
        self.assertIn("if (d.available !== true) {", js)
        self.assertIn('id="tab-log"', html)
        self.assertIn('"#radio", "#log"', js)


if __name__ == "__main__":
    unittest.main()
