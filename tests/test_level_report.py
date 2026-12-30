# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline level log report (#9), synthetic logs only."""

import io
import json
import pathlib
import random
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tools"))

from borg.audio import levelreport as L  # noqa: E402
from borg.audio.segment import SquelchConfig  # noqa: E402
import level_report  # noqa: E402


def log(levels, t0=1000.0, clip_at=(), skip=(), error_at=None):
    rnd = random.Random(1)
    lines, t = [], t0
    for i, lv in enumerate(levels):
        if i in skip:
            t += 5
        rec = {"t": round(t, 1), "peak_dbfs": lv + 8, "rms_dbfs": lv + rnd.uniform(-1, 1),
               "clipped": 3 if i in clip_at else 0, "overruns": 0, "error": None}
        if i == error_at:
            rec["error"] = "OSError: [Errno 19] No such device"
        lines.append(json.dumps(rec))
        t += 1.0
    return lines


class Report(unittest.TestCase):
    def test_quiet_passages_and_candidates(self):
        lv = [-70] * 40 + [-30] * 8 + [-70] * 30 + [-28] * 5 + [-70] * 20
        rep = L.report(L.read(log(lv, clip_at={45}))[0])
        self.assertAlmostEqual(rep["quiet"]["median_dbfs"], -70, delta=1.5)
        self.assertEqual([p["seconds"] for p in rep["passages"]], [8, 5])
        self.assertEqual(rep["clipped_seconds"], 1)
        c = rep["candidates"]
        self.assertLess(rep["quiet"]["max_dbfs"], c["close_dbfs"])
        self.assertLess(c["close_dbfs"], c["open_dbfs"])
        self.assertLess(c["open_dbfs"], -31)                     # below the passages
        self.assertEqual(c["status"], "candidate, not a set value")
        SquelchConfig(open_dbfs=c["open_dbfs"], close_dbfs=c["close_dbfs"])   # a valid squelch config

    def test_small_separation_is_said(self):
        lv = [-50] * 50 + [-39] * 10 + [-50] * 10
        rep = L.report(L.read(log(lv))[0], margin_db=8)
        self.assertTrue(any("not separate them reliably" in n for n in rep["notes"]))

    def test_only_quiet_gives_no_candidates(self):
        rep = L.report(L.read(log([-70] * 60))[0])
        self.assertIsNone(rep["candidates"])
        self.assertEqual(rep["passages"], [])

    def test_gaps_errors_and_bad_lines(self):
        lines = log([-70] * 30, skip={10}, error_at=20) + ["not json", "[1,2]", ""]
        recs, bad = L.read(lines)
        self.assertEqual(bad, 2)
        rep = L.report(recs)
        self.assertEqual(len(rep["gaps"]), 1)
        self.assertEqual(rep["gaps"][0]["missing_s"], 5.0)
        self.assertEqual(rep["errors"], ["OSError: [Errno 19] No such device"])

    def test_records_without_level_are_counted_not_used(self):
        lines = log([-70] * 20) + [json.dumps({"t": 2000.0, "rms_dbfs": None, "error": "x"})]
        rep = L.report(L.read(lines)[0])
        self.assertEqual(rep["seconds"], 21)
        self.assertEqual(rep["seconds_with_level"], 20)

    def test_too_short(self):
        rep = L.report(L.read(log([-70] * 5))[0])
        self.assertIsNone(rep["quiet"])

    def test_tool_text_and_json(self):
        lv = [-70] * 40 + [-30] * 8 + [-70] * 30
        with tempfile.TemporaryDirectory() as d:
            p = pathlib.Path(d) / "lvl.jsonl"
            p.write_text("\n".join(log(lv)) + "\n")
            buf = io.StringIO()
            with redirect_stdout(buf):
                self.assertEqual(level_report.main([str(p)]), 0)
            self.assertIn("Kandidaten (keine festen Werte)", buf.getvalue())
            buf = io.StringIO()
            with redirect_stdout(buf):
                level_report.main([str(p), "--json"])
            self.assertEqual(len(json.loads(buf.getvalue())["passages"]), 1)
            self.assertEqual(level_report.main([str(pathlib.Path(d) / "missing")]), 2)


if __name__ == "__main__":
    unittest.main()
