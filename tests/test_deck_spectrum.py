# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""COMMAND DECK SPECTRUM workspace (#275): borg.deck-workspace descriptor,
GET /v0/spectrum and the read-only UI. Stage A (ADR-0016): loopback only,
synthetic tones and temporary IQ files, simulated nodes, no SDR, no RF."""
import cmath
import contextlib
import copy
import hashlib
import http.client
import io
import json
import math
import pathlib
import re
import sys
import tempfile
import threading
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg.core import Registry, deck, spectrum_view as sv  # noqa: E402
from borg.core.__main__ import main as core_main  # noqa: E402
from borg.core.http import CoreServer  # noqa: E402
from borg.core.sim import SimulatedNodes, load_manifests  # noqa: E402
from borg.iq import write_iq  # noqa: E402

UI = ROOT / "src" / "borg" / "core" / "ui"
SCHEMA = json.loads((ROOT / "contracts" / "deck-workspace.v1.schema.json").read_text(encoding="utf-8"))
VIEW_KEYS = {"contract", "version", "stage", "read_only", "tx_authority", "available",
             "display_state", "source", "backend", "timestamp", "centre_hz", "span_hz", "bin_hz",
             "bin_count", "start_hz", "unit", "bins", "peak", "actions"}


def tone(n, k, bins, amp=0.5):
    """n samples of a complex tone exactly k bins above the centre."""
    return [amp * cmath.exp(2j * math.pi * k * i / bins) for i in range(n)]


class _Reader:
    """Test backend with a configurable answer."""
    kind = "test"
    source = "simulation"
    bins = 64

    def __init__(self, result=None, exc=None, **attrs):
        self.result, self.exc = result, exc
        self.__dict__.update(attrs)

    def read(self):
        if self.exc:
            raise self.exc
        return self.result


def check_view(tc, d):
    tc.assertEqual(set(d), VIEW_KEYS)
    tc.assertEqual((d["contract"], d["version"], d["stage"]), (sv.CONTRACT, sv.VERSION, "A"))
    tc.assertIs(d["read_only"], True)
    tc.assertIs(d["tx_authority"], False)
    tc.assertIn(d["source"], ("simulation", "none"))  # never "live"
    tc.assertIn(d["display_state"], (sv.SIMULATION, sv.UNAVAILABLE_RX))
    tc.assertLessEqual(len(d["bins"]), sv.MAX_BINS)
    tc.assertEqual([a["id"] for a in d["actions"]], [a["id"] for a in deck.SPECTRUM_WORKSPACE["actions"]])
    for a in d["actions"]:
        tc.assertIs(a["enabled"], False)
        tc.assertIn("read-only", a["reason"])
    return d


def assert_unavailable(tc, d):
    check_view(tc, d)
    tc.assertIs(d["available"], False)
    tc.assertEqual((d["display_state"], d["source"]), ("UNAVAILABLE/RX", "none"))
    tc.assertEqual((d["bins"], d["bin_count"], d["peak"], d["timestamp"]), ([], 0, None, None))
    tc.assertEqual((d["centre_hz"], d["span_hz"], d["bin_hz"], d["start_hz"]), (None,) * 4)
    tc.assertIsNotNone(d["backend"]["error"])


class DescriptorTests(unittest.TestCase):
    def test_descriptor_is_valid(self):
        d = deck.SPECTRUM_WORKSPACE
        self.assertEqual(deck.validate_workspace(d), [])
        self.assertIs(deck.WORKSPACES["spectrum"], d)
        self.assertEqual(d["fail_safe"], {"display_state": sv.UNAVAILABLE_RX, "tx_authority": False})
        self.assertEqual([(s["path"], s["contract"], s["contract_version"]) for s in d["sources"]],
                         [("v0/spectrum", sv.CONTRACT, sv.VERSION)])
        self.assertEqual([(a["id"], a["label"], a["kind"]) for a in d["actions"]], list(sv.ACTIONS))

    def test_descriptor_against_schema_constraints(self):
        p = SCHEMA["properties"]
        d = deck.SPECTRUM_WORKSPACE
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

    def test_invalid_descriptor_rejected(self):
        d = copy.deepcopy(deck.SPECTRUM_WORKSPACE)
        d["actions"][0]["enabled"] = True
        self.assertTrue(any("enabled" in e for e in deck.validate_workspace(d)))
        d = copy.deepcopy(deck.SPECTRUM_WORKSPACE)
        d["fail_safe"]["tx_authority"] = True
        self.assertTrue(any("tx_authority" in e for e in deck.validate_workspace(d)))

    def test_view_pointers_resolve(self):
        v = sv.view(sv.SyntheticSpectrum(bins=64))
        for panel in deck.SPECTRUM_WORKSPACE["layout"]["panels"]:
            for f in panel["fields"]:
                node = v
                for part in f["pointer"].split("/")[1:]:
                    self.assertIn(part, node, f["pointer"])
                    node = node[part]
                if f["format"] == "table":
                    self.assertIsInstance(node, list)

    def test_html_has_every_panel_and_field(self):
        html = (UI / "index.html").read_text(encoding="utf-8")
        for p in deck.SPECTRUM_WORKSPACE["layout"]["panels"]:
            self.assertIn(f'id="{p["id"]}"', html)
            for f in p["fields"]:
                with self.subTest(field=f["id"]):
                    self.assertIn(f'id="{p["id"]}-{f["id"]}"', html)

    def test_manifest_lists_spectrum(self):
        m = {x["id"]: x for x in deck.manifest()["modules"]}["spectrum-dsp"]
        self.assertEqual((m["state"], m["route"]), ("available", deck.SPECTRUM_WORKSPACE["route"]))
        self.assertEqual(m["sources"], ["v0/spectrum", "v0/deck/workspaces/spectrum"])
        self.assertEqual({x["id"]: x for x in deck.manifest({"spectrum-dsp"})["modules"]}
                         ["spectrum-dsp"]["state"], "offline")


class DspTests(unittest.TestCase):
    def test_fft_matches_naive_dft(self):
        x = [complex(math.sin(i * 0.7), math.cos(i * 0.31) * 0.5) for i in range(64)]
        got = sv.fft(x)
        for k in range(64):
            ref = sum(x[n] * cmath.exp(-2j * math.pi * k * n / 64) for n in range(64))
            self.assertAlmostEqual(abs(got[k] - ref), 0.0, places=9)
        with self.assertRaises(ValueError):
            sv.fft([0j] * 48)

    def test_full_scale_tone_is_0_dbfs_and_dc_in_the_middle(self):
        db = sv.power_db(tone(256, 0, 64, amp=1.0), 64)
        self.assertEqual((len(db), max(range(64), key=db.__getitem__), db[32]), (64, 32, 0.0))
        db = sv.power_db(tone(256, -10, 64, amp=0.01), 64)
        self.assertEqual((max(range(64), key=db.__getitem__), db[22]), (22, -40.0))
        self.assertEqual(min(sv.power_db([0j] * 64, 64)), sv.FLOOR_DB)
        with self.assertRaises(sv.SpectrumUnavailable):
            sv.power_db([0j] * 63, 64)

    def test_bin_bounds(self):
        for ok in (64, 128, 1024, 4096):
            self.assertEqual(sv.check_bins(ok), ok)
        for bad in (0, 32, 63, 100, 1000, 8192, 4097, True, 1024.0, "1024", None):
            with self.subTest(bins=bad), self.assertRaises(ValueError):
                sv.check_bins(bad)
            with self.subTest(bins=bad), self.assertRaises(ValueError):
                sv.SyntheticSpectrum(bins=bad)

    def test_rate_and_centre_bounds(self):
        for kw in ({"rate_hz": 0}, {"rate_hz": -1}, {"rate_hz": 10**9}, {"centre_hz": -1},
                   {"centre_hz": 1.5}, {"rate_hz": True}):
            with self.subTest(kw=kw), self.assertRaises(ValueError):
                sv.SyntheticSpectrum(**kw)
        with self.assertRaises(ValueError):
            sv.IqFileSpectrum("x.cs16", "wav", 48000, 0)


class ViewTests(unittest.TestCase):
    def test_synthetic_is_labelled_simulation(self):
        d = check_view(self, sv.view(sv.SyntheticSpectrum(bins=1024, rate_hz=48000, centre_hz=0),
                                     now=lambda: "2026-12-31T12:00:00+00:00"))
        self.assertIs(d["available"], True)
        self.assertEqual((d["source"], d["display_state"]), ("simulation", "SIMULATION"))
        self.assertEqual(d["backend"], {"kind": "synthetic", "status": "ok", "error": None})
        self.assertEqual((d["centre_hz"], d["span_hz"], d["bin_hz"], d["start_hz"], d["bin_count"]),
                         (0, 48000, 46.875, -24000.0, 1024))
        self.assertEqual((len(d["bins"]), d["unit"], d["timestamp"]),
                         (1024, "dBFS", "2026-12-31T12:00:00+00:00"))
        # Tones: +128 bins at -20 dBFS (6 kHz), -256 bins at -40 dBFS (-12 kHz).
        self.assertEqual(d["peak"], {"bin": 640, "hz": 6000.0, "db": -20.0,
                                     "note": "information only, not a tune target"})
        self.assertEqual(d["bins"][256], -40.0)
        noise = sorted(d["bins"])[512]
        self.assertTrue(-95 < noise < -75, noise)
        self.assertEqual(sv.view(sv.SyntheticSpectrum(bins=1024))["bins"], d["bins"])  # deterministic

    def test_max_bins(self):
        d = check_view(self, sv.view(sv.SyntheticSpectrum(bins=sv.MAX_BINS)))
        self.assertEqual((d["bin_count"], len(d["bins"])), (4096, 4096))
        self.assertTrue(all(isinstance(v, float) and math.isfinite(v) for v in d["bins"]))

    def test_no_source_is_unavailable(self):
        d = sv.view(None)
        assert_unavailable(self, d)
        self.assertEqual(d["backend"], {"kind": "none", "status": "none",
                                        "error": "no spectrum source configured"})
        self.assertIs(sv.available(None), False)

    def test_never_labelled_live(self):
        good = (0, 48000, tone(256, 3, 64))
        for source in ("live", "LIVE", "rx", None, ""):
            with self.subTest(source=source):
                d = sv.view(_Reader(good, source=source))
                assert_unavailable(self, d)
                self.assertIn("only simulation", d["backend"]["error"])
        r = _Reader(good)
        del _Reader.source  # a backend without a source label is refused too
        try:
            assert_unavailable(self, sv.view(r))
        finally:
            _Reader.source = "simulation"
        self.assertIs(sv.view(_Reader(good))["available"], True)

    def test_bad_backend_output_is_unavailable(self):
        nan = [complex(float("nan"), 0)] + tone(255, 3, 64)
        cases = {
            "exception": _Reader(exc=RuntimeError("boom")),
            "too many bins": _Reader((0, 48000, tone(8192 * 4, 3, 8192)), bins=8192),
            "bins not a power of two": _Reader((0, 48000, tone(400, 3, 100)), bins=100),
            "rate zero": _Reader((0, 0, tone(256, 3, 64))),
            "rate float": _Reader((0, 48000.0, tone(256, 3, 64))),
            "negative centre": _Reader((-5, 48000, tone(256, 3, 64))),
            "nan sample": _Reader((0, 48000, nan)),
            "real samples": _Reader((0, 48000, [0.5] * 256)),
            "short": _Reader((0, 48000, tone(32, 3, 64))),
            "not a tuple": _Reader({"bins": [0.0]}),
        }
        for name, reader in cases.items():
            with self.subTest(case=name):
                d = sv.view(reader)
                assert_unavailable(self, d)
                self.assertEqual(d["backend"]["status"], "error")
        self.assertEqual(sv.view(cases["exception"])["backend"]["error"], "RuntimeError")  # no detail


class IqFileTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name)

    def test_recorded_file_is_simulation_and_read_only(self):
        path = self.tmp / "rec.cs16"
        write_iq(str(path), tone(64 * 40, 5, 64, amp=0.5), "cs16")  # longer than FRAMES * bins
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        r = sv.IqFileSpectrum(path, "cs16", rate_hz=96000, centre_hz=145_500_000, bins=64)
        d = check_view(self, sv.view(r))
        self.assertIs(d["available"], True)
        self.assertEqual((d["source"], d["display_state"]), ("simulation", "SIMULATION"))
        self.assertEqual(d["backend"], {"kind": "iq-file", "status": "ok", "error": None})
        self.assertEqual((d["centre_hz"], d["span_hz"], d["bin_hz"], d["bin_count"]),
                         (145_500_000, 96000, 1500.0, 64))
        self.assertEqual((d["peak"]["bin"], d["peak"]["hz"]), (37, 145_507_500.0))
        self.assertAlmostEqual(d["peak"]["db"], -6.0, delta=0.2)
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), digest)
        self.assertNotIn(str(self.tmp), json.dumps(d))  # no path leak

    def test_missing_short_and_broken_files_are_unavailable(self):
        short = self.tmp / "short.cu8"
        write_iq(str(short), tone(10, 1, 64), "cu8")
        nan = self.tmp / "nan.cf32"
        nan.write_bytes(b"\x00\x00\xc0\x7f" * 512)  # cf32 NaN
        missing = self.tmp / "missing.cs16"
        for path, fmt in ((missing, "cs16"), (self.tmp, "cs16"), (short, "cu8"), (nan, "cf32")):
            with self.subTest(file=path.name):
                d = sv.view(sv.IqFileSpectrum(path, fmt, 48000, 0, bins=64))
                assert_unavailable(self, d)
        self.assertFalse(missing.exists())  # never created


class _Server(unittest.TestCase):
    def setUp(self):
        self.lock = threading.Lock()
        self.reg = Registry(heartbeat_ttl_s=5)
        self.clock = lambda: 100.0
        SimulatedNodes(self.reg, load_manifests(ROOT / "contracts" / "examples"), self.clock, self.lock)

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

    def spectrum(self, srv):
        code, body = self.get(srv, "/v0/spectrum")
        self.assertEqual(code, 200, body)
        return check_view(self, json.loads(body))

    def modules(self, srv):
        return {m["id"]: m["state"] for m in json.loads(self.get(srv, "/v0/deck/modules")[1])["modules"]}


class SpectrumHttpTests(_Server):
    def test_descriptor_is_served(self):
        srv = self.server()
        code, body = self.get(srv, "/v0/deck/workspaces/spectrum")
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(body), deck.SPECTRUM_WORKSPACE)
        for path in ("/v0/deck/workspaces/spectrum/", "/v0/deck/workspaces/SPECTRUM",
                     "/v0/deck/workspaces/spectrum-dsp"):
            with self.subTest(path=path):
                self.assertEqual(self.get(srv, path)[0], 404)

    def test_no_source_is_unavailable_and_offline(self):
        srv = self.server()
        assert_unavailable(self, self.spectrum(srv))
        self.assertEqual(self.modules(srv)["spectrum-dsp"], "offline")

    def test_synthetic_source(self):
        srv = self.server(spectrum=sv.SyntheticSpectrum(bins=256))
        d = self.spectrum(srv)
        self.assertEqual((d["available"], d["source"], d["bin_count"]), (True, "simulation", 256))
        self.assertRegex(d["timestamp"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+00:00$")
        self.assertEqual(self.modules(srv)["spectrum-dsp"], "available")

    def test_failing_source_is_unavailable_and_offline(self):
        srv = self.server(spectrum=_Reader(exc=OSError("gone")))
        assert_unavailable(self, self.spectrum(srv))
        self.assertEqual(self.modules(srv)["spectrum-dsp"], "offline")

    def test_query_refused(self):
        srv = self.server(spectrum=sv.SyntheticSpectrum(bins=64))
        for q in ("?bins=8192", "?source=live", "?x=1"):
            with self.subTest(q=q):
                self.assertEqual(self.get(srv, "/v0/spectrum" + q)[0], 400)

    def test_write_methods_refused(self):
        srv = self.server(spectrum=sv.SyntheticSpectrum(bins=64))
        for m in ("POST", "PUT", "PATCH", "DELETE"):
            for p in ("/v0/spectrum", "/v0/deck/workspaces/spectrum", "/v0/spectrum/record",
                      "/v0/spectrum/tune"):
                with self.subTest(method=m, path=p):
                    self.assertEqual(self.get(srv, p, method=m)[0], 405)

    def test_core_server_refuses_non_loopback(self):
        with self.assertRaises(ValueError):
            CoreServer(self.reg, host="0.0.0.0", spectrum=sv.SyntheticSpectrum(bins=64))


class CliTests(unittest.TestCase):
    def test_bad_spectrum_options_are_refused(self):
        for argv in (["--spectrum-iq", "x.cs16"],
                     ["--spectrum-sim", "--spectrum-bins", "8192"],
                     ["--spectrum-sim", "--spectrum-iq", "x.cs16", "--spectrum-rate", "48000"],
                     ["--spectrum-sim", "--spectrum-centre-hz", "-1"]):
            with self.subTest(argv=argv), contextlib.redirect_stderr(io.StringIO()), \
                    self.assertRaises(SystemExit) as cm:
                core_main(["--manifests", str(ROOT / "contracts" / "examples"), *argv])
            self.assertEqual(cm.exception.code, 2)


class NoWritePathTests(_Server):
    """The served page has no tune, record or write path for the spectrum."""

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

    def test_only_spectrum_read_paths(self):
        js = self.served["deck.js"]
        paths = re.findall(r'path: "([^"]+)"', js)
        self.assertEqual(sorted(p for p in paths if "spectrum" in p),
                         ["v0/deck/workspaces/spectrum", "v0/spectrum"])
        self.assertEqual(js.count("fetch("), 1)
        self.assertIn('fetch(API_BASE + f.path + (f.query ? f.query() : ""), { method: "GET",', js)
        for word in ("tune-to-peak\"", "record(", "set_freq", "getUserMedia", "AudioContext"):
            self.assertNotIn(word, js)

    def test_static_svg_and_no_new_controls(self):
        html = self.served["index.html"]
        view = html.split('id="view-spectrum"', 1)[1].split("</section>", 1)[0]
        self.assertIn('<svg id="spectrum-plot-bins"', view)
        self.assertIn('<polyline id="spectrum-trace"', view)
        for tag in ("<button", "<input", "<select", "<form", "<canvas", "<script", "<a "):
            self.assertNotIn(tag, view)
        self.assertNotRegex(view, r"\son[a-z]+=")

    def test_ui_fails_safe_and_shows_only_simulation(self):
        html, js = self.served["index.html"], self.served["deck.js"]
        self.assertIn('<td id="spectrum-status-state" class="stale">UNAVAILABLE/RX</td>', html)
        self.assertIn('if (key === "spectrum") spectrumUnavailable(null);', js)
        self.assertIn("spectrumUnavailable(null); // and until the first spectrum view arrives", js)
        self.assertIn('if (d.available !== true || d.source !== "simulation" || !binsOk) {', js)
        self.assertIn("const MAX_BINS = 4096;", js)
        self.assertIn('st.textContent = "SIMULATION (not live)";', js)
        self.assertIn('id="tab-spectrum"', html)
        self.assertIn('"#radio", "#log", "#spectrum", "#academy", "#identity"]', js)
        self.assertIn('["1", "2", "3", "4", "5", "6", "7", "8", "9"]', js)


if __name__ == "__main__":
    unittest.main()
