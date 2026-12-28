# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""BORG RF METER calibration file (#191): example values only, no hardware."""
import json
import os
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from borg.rfmeter import calfile as C  # noqa: E402
from borg.rfmeter import metrics as M  # noqa: E402
EXAMPLE = ROOT / "contracts/rf-calibration.v1.example.json"
SCHEMA = ROOT / "contracts/rf-calibration.v1.schema.json"


def example():
    return json.loads(EXAMPLE.read_text())


class CalFileTests(unittest.TestCase):
    def test_example_loads_and_selects_by_frequency(self):
        cf = C.load(EXAMPLE)
        self.assertTrue(cf.ok, cf.problems)
        self.assertEqual([r["id"] for r in cf.records], ["example-2m", "example-70cm"])
        self.assertIn("not a measurement", cf.evidence)
        rec, why = C.select(cf, 145.0e6)
        self.assertEqual((rec["id"], why), ("example-2m", None))
        r = M.measure(9.0, 1.0, freq_hz=145.0e6, cal=rec, today=date(2027, 1, 1), saturated=False)
        self.assertEqual(r["calibration"], "example-2m")
        self.assertEqual(C.select(cf, 435.0e6)[0]["id"], "example-70cm")

    def test_no_record_for_the_frequency_gives_none(self):
        cf = C.load(EXAMPLE)
        for f in (28.0e6, 146.5e6, float("nan"), "145e6", True, None):
            rec, why = C.select(cf, f)
            self.assertIsNone(rec, f)
            self.assertTrue(why)

    def test_overlap_is_not_resolved(self):
        doc = example()
        doc["records"][1].update(f_min_hz=145.5e6, f_max_hz=440e6)
        cf = C.parse(doc)
        self.assertTrue(cf.ok)
        rec, why = C.select(cf, 145.8e6)
        self.assertIsNone(rec)
        self.assertIn("overlapping", why)

    def test_bad_documents_give_no_records(self):
        bad = {
            "not an object": [],
            "unknown field": lambda d: d.update(extra=1),
            "missing evidence": lambda d: d.pop("evidence"),
            "wrong format": lambda d: d.update(format="borg.rx-policy"),
            "version as number": lambda d: d.update(version=1),
            "empty device": lambda d: d.update(device=" "),
            "bad created_on": lambda d: d.update(created_on="28.12.2026"),
            "impossible created_on": lambda d: d.update(created_on="2026-02-30"),
            "record huge int": lambda d: d["records"][0].update(f_max_hz=10 ** 400),
            "note not text": lambda d: d.update(note=5),
            "no records": lambda d: d.update(records=[]),
            "records not a list": lambda d: d.update(records={}),
            "record not an object": lambda d: d["records"].append("x"),
            "record missing field": lambda d: d["records"][0].pop("floor_w"),
            "record impossible date": lambda d: d["records"][0].update(valid_until="2027-02-30"),
            "record bool number": lambda d: d["records"][0].update(p_max_w=True),
            "record order": lambda d: d["records"][0].update(p_min_w=20.0),
            "duplicate ids": lambda d: d["records"][1].update(id="example-2m"),
        }
        for name, change in bad.items():
            if callable(change):
                doc = example()
                change(doc)
            else:
                doc = change
            cf = C.parse(doc)
            self.assertFalse(cf.ok, name)
            self.assertEqual(cf.records, (), name)
            self.assertTrue(cf.problems, name)
            self.assertEqual(C.select(cf, 145e6)[0], None, name)

    def test_one_bad_record_rejects_the_whole_file(self):
        doc = example()
        doc["records"][1]["directivity_db"] = -3
        cf = C.parse(doc)
        self.assertEqual(cf.records, ())
        self.assertTrue(any(p.startswith("record 1:") for p in cf.problems))

    def test_load_fails_safe(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            cases = {"missing": d / "none.json"}
            (d / "broken.json").write_text("{")
            cases["broken"] = d / "broken.json"
            (d / "nan.json").write_text(EXAMPLE.read_text().replace("30.0", "NaN"))
            cases["NaN constant"] = d / "nan.json"
            (d / "latin.json").write_bytes(b'{"device": "\xff"}')
            cases["not utf-8"] = d / "latin.json"
            (d / "big.json").write_text(" " * (C.MAX_BYTES + 1))
            cases["too large"] = d / "big.json"
            (d / "deep.json").write_text("[" * 100000)
            cases["deep nesting"] = d / "deep.json"
            (d / "hugeint.json").write_text(EXAMPLE.read_text().replace("146000000", "1" + "0" * 400))
            cases["huge int"] = d / "hugeint.json"
            os.symlink(EXAMPLE, d / "link.json")
            cases["symlink"] = d / "link.json"
            cases["directory"] = d
            for name, path in cases.items():
                cf = C.load(path)
                self.assertFalse(cf.ok, name)
                self.assertEqual(cf.records, (), name)
            self.assertFalse(C.load(None).ok)
            self.assertFalse(C.load("").ok)

    def test_select_needs_a_calfile(self):
        self.assertIsNone(C.select(None, 145e6)[0])
        self.assertIsNone(C.select(example(), 145e6)[0])

    def test_schema_matches_the_checker(self):
        sch = json.loads(SCHEMA.read_text())
        self.assertEqual(set(sch["properties"]), C._TOP)
        self.assertEqual(set(sch["required"]), C._REQUIRED)
        self.assertEqual(set(sch["properties"]["records"]["items"]["properties"]), M._CAL_FIELDS)
        self.assertEqual(sch["properties"]["format"]["const"], C.FORMAT)
        self.assertEqual(sch["properties"]["version"]["const"], C.VERSION)


if __name__ == "__main__":
    unittest.main()
