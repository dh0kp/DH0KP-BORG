# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Aggregate export, contract borg.logbook.aggregate v2 (#31, #25): counts only,
never approved for publication by itself."""
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg.logbook import Entry, Kind, Logbook, Path, aggregate  # noqa: E402

T0 = datetime(2027, 4, 1, 12, 0, tzinfo=timezone.utc)
GEN = datetime(2027, 5, 1, 8, 0, tzinfo=timezone.utc)
PRIVATE = ("Q0TEST", "Q1TEST", "Q2TEST", "JO31", "private note", "u-trainee-1", "DB0SE")


def entries():
    """A synthetic logbook: 4 SWL on 2 m FM via repeater, 1 SWL on 70 cm, 3 RX events,
    one candidate and 3 confirmed QSOs (one with QSL)."""
    lb = Logbook()
    for i in range(4):
        lb.add(Entry(kind=Kind.SWL, start_utc=T0 + timedelta(minutes=i), call_raw="Q0TEST",
                     rx_mhz=145.6, mode="fm", path=Path.REPEATER, repeater_id="DB0SE",
                     notes="private note", owner_id="u-trainee-1",
                     extra={"MY_GRIDSQUARE": "JO31"}))
    lb.add(Entry(kind=Kind.SWL, start_utc=T0, call_raw="Q1TEST", rx_mhz=438.95, mode="FM"))
    for i in range(3):
        lb.add(Entry(kind=Kind.RX_EVENT, start_utc=T0 + timedelta(hours=i), rx_mhz=145.6,
                     mode="FM", path=Path.REPEATER, repeater_id="DB0SE"))
    for i in range(4):
        eid = lb.add(Entry(kind=Kind.QSO_CANDIDATE, start_utc=T0 + timedelta(days=40, minutes=i),
                           call_raw="Q2TEST", tx_mhz=144.3, rx_mhz=144.3, mode="SSB",
                           path=Path.DIRECT))
        if i < 3:
            lb.confirm_qso(eid, operator="op-1", own_call="Q9OWN", at=T0 + timedelta(days=41))
    e = lb.entries(Kind.QSO)[0]
    lb.correct(e.id, by="operator", reason="QSL card", qsl_rcvd=True)
    return lb.entries()


class AggregateTests(unittest.TestCase):
    def setUp(self):
        self.doc = aggregate.build(entries(), generated_utc=GEN)

    def test_counts_and_reached(self):
        d = self.doc
        self.assertEqual(d["totals"], {"rx_event": 3, "swl": 5, "qso_candidate": 1, "qso": 3})
        self.assertEqual(d["reached"], {"qso_operator_confirmed": 3, "qsl_received": 1})
        self.assertIn({"kind": "swl", "band": "2m", "mode": "FM", "path": "repeater",
                       "count": 4}, d["cells"])
        self.assertIn({"kind": "qso", "band": "2m", "mode": "SSB", "path": "direct",
                       "count": 3}, d["cells"])
        self.assertEqual(aggregate.validate(d), [])

    def test_small_cells_are_suppressed(self):
        d = self.doc
        self.assertTrue(all(c["count"] >= 3 for c in d["cells"]))
        # 70 cm SWL (1) and the candidate (1) are hidden
        self.assertEqual(d["suppressed"], {"cells": 2, "entries": 2})
        self.assertFalse(any(c["band"] == "70cm" for c in d["cells"]))
        self.assertFalse(any(c["kind"] == "qso_candidate" for c in d["cells"]))

    def test_nothing_private_in_the_document(self):
        text = json.dumps(self.doc)
        for s in PRIVATE:
            self.assertNotIn(s, text)
        self.assertNotIn("12:0", text)                     # no times of entries
        self.assertEqual(self.doc["period"], {"first_month": "2027-04", "last_month": "2027-05"})

    def test_never_approved_and_no_country_without_a_recorded_one(self):
        self.assertIs(self.doc["publication"]["approved"], False)
        c = self.doc["countries"]
        self.assertEqual((c["catalog"], c["catalog_version"], c["denominator"]),
                         ("borg.logbook.countries", 1, 195))
        self.assertEqual((c["reached"], c["qsl_received"], c["qso_without_country"]), ([], [], 3))

    def test_validate_catches_tampering(self):
        cases = {
            "approved": lambda d: d["publication"].__setitem__("approved", True),
            "small cell": lambda d: d["cells"].append(
                {"kind": "swl", "band": "6m", "mode": "FM", "path": "direct", "count": 1}),
            "extra key": lambda d: d.__setitem__("calls", ["Q0TEST"]),
            "cell key": lambda d: d["cells"][0].__setitem__("call", "Q0TEST"),
            "reached": lambda d: d["reached"].__setitem__("qso_operator_confirmed", 4),
            "sum": lambda d: d["suppressed"].__setitem__("entries", 0),
            "country key": lambda d: d["countries"].__setitem__("status", "known"),
            "country not in catalog": lambda d: d["countries"].__setitem__("reached", ["XX"]),
            "denominator": lambda d: d["countries"].__setitem__("denominator", 194),
            "more countries than QSOs": lambda d: d["countries"].__setitem__(
                "reached", ["AT", "BE", "CH", "DE"]),
            "qsl not reached": lambda d: d["countries"].__setitem__("qsl_received", ["DE"]),
            "day": lambda d: d["period"].__setitem__("first_month", "2027-04-01"),
            "qsl": lambda d: d["reached"].__setitem__("qsl_received", 9),
        }
        for name, change in cases.items():
            with self.subTest(case=name):
                d = json.loads(json.dumps(self.doc))
                change(d)
                self.assertNotEqual(aggregate.validate(d), [])

    def test_free_text_band_and_mode_never_reach_the_document(self):
        # Review of #77: BAND from a foreign ADIF file (no frequency) and MODE are free
        # text; three such records would otherwise form a visible cell.
        lb = Logbook()
        for i in range(3):
            lb.add(Entry(kind=Kind.SWL, start_utc=T0 + timedelta(minutes=i), call_raw="Q0TEST",
                         mode="Q3LEAK", extra={"BAND": "JO31AB"}, source="adif-import"))
        doc = aggregate.build(lb.entries(), generated_utc=GEN)
        text = json.dumps(doc).upper()
        for leak in ("JO31AB", "Q3LEAK"):
            self.assertNotIn(leak, text)
        self.assertIn({"kind": "swl", "band": "unknown", "mode": "OTHER", "path": "unknown",
                       "count": 3}, doc["cells"])
        self.assertEqual(aggregate.validate(doc), [])
        # a real ADIF band without frequency is kept
        lb2 = Logbook()
        for i in range(3):
            lb2.add(Entry(kind=Kind.SWL, start_utc=T0 + timedelta(minutes=i), call_raw="Q0TEST",
                          mode="ft8", extra={"BAND": "20M"}))
        self.assertEqual([(c["band"], c["mode"]) for c in
                          aggregate.build(lb2.entries(), generated_utc=GEN)["cells"]],
                         [("20m", "FT8")])

    def test_reached_bool_refused_even_with_one_qso(self):
        lb = Logbook()
        eid = lb.add(Entry(kind=Kind.QSO_CANDIDATE, start_utc=T0, call_raw="Q2TEST",
                           tx_mhz=144.3, mode="SSB"))
        lb.confirm_qso(eid, operator="op-1", own_call="Q9OWN", at=T0)
        d = aggregate.build(lb.entries(), generated_utc=GEN)
        self.assertEqual(d["totals"]["qso"], 1)
        d["reached"]["qso_operator_confirmed"] = True          # True == 1 in Python
        self.assertNotEqual(aggregate.validate(d), [])

    def test_submodes_map_to_their_mode(self):
        for raw, mode in (("ft4", "MFSK"), ("JS8", "MFSK"), ("usb", "SSB"), ("PSK31", "PSK"),
                          ("DMR", "DIGITALVOICE"), ("c4fm", "DIGITALVOICE"), ("FT8", "FT8"),
                          ("", "unknown"), (None, "unknown"), ("Q3LEAK", "OTHER")):
            with self.subTest(raw=raw):
                self.assertEqual(aggregate.normalize_mode(raw), mode)
        self.assertTrue(set(aggregate.SUBMODES.values()) <= aggregate.MODES)

    def test_validate_never_raises_on_malformed_documents(self):
        cases = {
            "cells null": lambda d: d.__setitem__("cells", None),
            "reached list": lambda d: d.__setitem__("reached", []),
            "qsl string": lambda d: d["reached"].__setitem__("qsl_received", "x"),
            "count bool": lambda d: d["cells"][0].__setitem__("count", True),
            "free-text band": lambda d: d["cells"][0].__setitem__("band", "jo31ab"),
            "free-text mode": lambda d: d["cells"][0].__setitem__("mode", "Q3LEAK"),
            "bad path": lambda d: d["cells"][0].__setitem__("path", "secret-link"),
            "bad time": lambda d: d.__setitem__("generated_utc", "today"),
            "suppressed str": lambda d: d["suppressed"].__setitem__("cells", "2"),
            "totals list": lambda d: d.__setitem__("totals", [1, 2]),
            "not a dict": lambda d: d.clear(),
            "period int": lambda d: d.__setitem__("period", 7),
            "period free text": lambda d: d["period"].__setitem__("first_month", "DL1A-BC"),
            "period month 13": lambda d: d["period"].__setitem__("last_month", "2027-13"),
            "period reversed": lambda d: d.__setitem__(
                "period", {"first_month": "2027-05", "last_month": "2027-04"}),
            "country free text": lambda d: d["countries"].__setitem__("reached", ["Q3LEAK"]),
            "country unsorted": lambda d: d["countries"].update(
                reached=["DE", "AT"], qso_without_country=0),
            "country twice": lambda d: d["countries"].update(
                reached=["DE", "DE"], qso_without_country=0),
            "country counter bool": lambda d: d["countries"].__setitem__(
                "qso_not_counted_code", True),
            "countries list": lambda d: d.__setitem__("countries", []),
            "catalog version bool": lambda d: d["countries"].__setitem__("catalog_version", True),
        }
        for name, change in cases.items():
            with self.subTest(case=name):
                d = json.loads(json.dumps(self.doc))
                change(d)
                self.assertNotEqual(aggregate.validate(d), [])
        # bool is not a count, even where the value would otherwise fit (min_cell=1)
        d1 = aggregate.build(entries(), generated_utc=GEN, min_cell=1)
        one = next(c for c in d1["cells"] if c["count"] == 1)
        one["count"] = True
        self.assertNotEqual(aggregate.validate(d1), [])
        self.assertNotEqual(aggregate.validate(None), [])
        self.assertNotEqual(aggregate.validate([]), [])

    def test_empty_logbook(self):
        d = aggregate.build([], generated_utc=GEN)
        self.assertIsNone(d["period"])
        self.assertEqual(sum(d["totals"].values()), 0)
        self.assertEqual(aggregate.validate(d), [])

    def test_min_cell_one_shows_everything(self):
        d = aggregate.build(entries(), generated_utc=GEN, min_cell=1)
        self.assertEqual(d["suppressed"], {"cells": 0, "entries": 0})
        for bad in (0, -1, True, 2.5):
            with self.subTest(min_cell=bad), self.assertRaises(ValueError):
                aggregate.build([], generated_utc=GEN, min_cell=bad)
        with self.assertRaises(ValueError):
            aggregate.build([], generated_utc=datetime(2027, 5, 1))

    def test_schema_file_matches(self):
        schema = json.loads((ROOT / "contracts/logbook-aggregate.v2.schema.json").read_text())
        self.assertEqual(schema["properties"]["version"]["const"], aggregate.VERSION)
        self.assertEqual(set(schema["properties"]["countries"]["required"]),
                         set(self.doc["countries"]))
        self.assertEqual(set(schema["required"]), set(self.doc))
        self.assertFalse(schema["additionalProperties"])
        self.assertIs(schema["properties"]["publication"]["properties"]["approved"]["const"],
                      False)
        self.assertEqual(set(schema["properties"]["cells"]["items"]["required"]),
                         set(self.doc["cells"][0]))
        items = schema["properties"]["cells"]["items"]["properties"]
        self.assertEqual(set(items["band"]["enum"]), aggregate.BANDS)
        self.assertEqual(set(items["mode"]["enum"]), aggregate.MODES)
        self.assertEqual(set(items["path"]["enum"]), aggregate.PATHS)


def _qso(lb, country, *, qsl=False, minute=0):
    eid = lb.add(Entry(kind=Kind.QSO_CANDIDATE, start_utc=T0 + timedelta(minutes=minute),
                       call_raw="Q2TEST", tx_mhz=144.3, rx_mhz=144.3, mode="SSB",
                       path=Path.DIRECT, country=country))
    lb.confirm_qso(eid, operator="op-1", own_call="Q9OWN", at=T0 + timedelta(hours=1))
    if qsl:
        lb.correct(eid, by="operator", reason="QSL card", qsl_rcvd=True)


class AggregateCountryTests(unittest.TestCase):
    """v2 (ADR-0009 amendment 1): countries only from operator-confirmed QSOs and only
    from the country the operator recorded."""

    def test_reached_and_qsl_by_country(self):
        lb = Logbook()
        _qso(lb, "DE", minute=0)
        _qso(lb, "DE", qsl=True, minute=1)
        _qso(lb, "AT", minute=2)
        _qso(lb, None, minute=3)
        for i, c in enumerate(("FR", "IT")):      # receptions and candidates never count
            lb.add(Entry(kind=Kind.SWL, start_utc=T0 + timedelta(minutes=10 + i),
                         call_raw="Q1TEST", rx_mhz=145.6, mode="FM", country=c))
        lb.add(Entry(kind=Kind.QSO_CANDIDATE, start_utc=T0 + timedelta(minutes=20),
                     call_raw="Q2TEST", rx_mhz=144.3, mode="SSB", country="ES"))
        d = aggregate.build(lb.entries(), generated_utc=GEN)
        self.assertEqual(d["countries"]["reached"], ["AT", "DE"])
        self.assertEqual(d["countries"]["qsl_received"], ["DE"])
        self.assertEqual(d["countries"]["qso_without_country"], 1)
        self.assertEqual(d["countries"]["qso_not_counted_code"], 0)
        self.assertEqual(aggregate.validate(d), [])
        self.assertNotIn("FR", json.dumps(d["countries"]))

    def test_a_callsign_prefix_never_gives_a_country(self):
        lb = Logbook()
        eid = lb.add(Entry(kind=Kind.QSO_CANDIDATE, start_utc=T0, call_raw="DL1ABC",
                           tx_mhz=144.3, rx_mhz=144.3, mode="SSB"))
        lb.confirm_qso(eid, operator="op-1", own_call="Q9OWN", at=T0 + timedelta(hours=1))
        d = aggregate.build(lb.entries(), generated_utc=GEN, min_cell=1)
        self.assertEqual(d["countries"]["reached"], [])
        self.assertEqual(d["countries"]["qso_without_country"], 1)
        self.assertNotIn("DL1ABC", json.dumps(d))

    def test_edge_case_code_is_counted_apart(self):
        from borg.logbook import countries
        cat = countries.load()
        edge = cat["not_counted"][0]["code"]
        lb = Logbook()
        _qso(lb, edge)
        d = aggregate.build(lb.entries(), generated_utc=GEN)
        self.assertEqual((d["countries"]["reached"], d["countries"]["qso_not_counted_code"]),
                         ([], 1))
        self.assertEqual(aggregate.validate(d), [])

    def test_catalog_mismatch_is_reported(self):
        from borg.logbook import countries
        cat = countries.load()
        d = aggregate.build([], generated_utc=GEN)
        other = dict(cat, version=cat["version"] + 1)
        self.assertNotEqual(aggregate.validate(d, catalog=other), [])
        self.assertEqual(aggregate.validate(d, catalog=cat), [])


class AggregateCliTests(unittest.TestCase):
    def test_cli_writes_valid_document(self):
        with tempfile.TemporaryDirectory() as d:
            db, out = os.path.join(d, "log.sqlite"), os.path.join(d, "agg.json")
            env = dict(os.environ, PYTHONPATH=str(ROOT / "src"))
            base = [sys.executable, "-m", "borg.logbook", "--db", db]
            for i in range(3):
                r = subprocess.run(base + ["add-swl", "--utc", f"2027-04-01T12:0{i}:00Z",
                                           "--freq-mhz", "145.6", "--mode", "FM", "--call",
                                           "Q0TEST"], capture_output=True, text=True, env=env)
                self.assertEqual(r.returncode, 0, r.stderr)
            r = subprocess.run(base + ["aggregate", "--out", out], capture_output=True,
                               text=True, env=env)
            self.assertEqual(r.returncode, 0, r.stderr)
            doc = json.loads(pathlib.Path(out).read_text())
        self.assertEqual(aggregate.validate(doc), [])
        self.assertEqual(doc["totals"]["swl"], 3)
        self.assertNotIn("Q0TEST", json.dumps(doc))

    def test_cli_unwritable_out_is_an_error_not_a_traceback(self):
        with tempfile.TemporaryDirectory() as d:
            env = dict(os.environ, PYTHONPATH=str(ROOT / "src"))
            r = subprocess.run([sys.executable, "-m", "borg.logbook", "--db",
                                os.path.join(d, "log.sqlite"), "aggregate", "--out",
                                os.path.join(d, "missing-dir", "agg.json")],
                               capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 1)
        self.assertIn("error: cannot write", r.stderr)
        self.assertNotIn("Traceback", r.stderr)


if __name__ == "__main__":
    unittest.main()
