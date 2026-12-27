# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Logbook counts by DXCC entity hint (#31). Synthetic table and calls only."""
import contextlib
import io
import os
import pathlib
import sys
import tempfile
import unittest
from datetime import datetime, timezone

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
from borg.logbook import Entry, Kind, Path, stats  # noqa: E402
from borg.logbook.__main__ import main  # noqa: E402
from borg.logbook.cty import CtyTable  # noqa: E402

T0 = datetime(2026, 12, 27, 18, 30, 0, tzinfo=timezone.utc)
SAMPLE = """\
Testland:                 14:  28:  EU:   50.00:    -8.00:    -1.0:  QA:
    QA,QB,=VER20261224;
Not An Entity:            15:  28:  EU:   45.00:    -7.00:    -1.0:  *QX:
    QX;
"""


def swl(call, **kw):
    base = dict(kind=Kind.SWL, call_raw=call, start_utc=T0, rx_mhz=145.5, mode="FM",
                path=Path.DIRECT)
    base.update(kw)
    return Entry(**base)


class EntityRowsTests(unittest.TestCase):
    def test_counts_by_kind_and_entity(self):
        es = [swl("QA1AB"), swl("QA1AB"), swl("QB2CD"), swl("QX1AB"), swl("ZZ1ZZ"),
              swl("QA1AB/MM"),
              Entry(kind=Kind.RX_EVENT, start_utc=T0, rx_mhz=145.5, mode="FM")]
        rows = stats.entity_rows(es, CtyTable.parse(SAMPLE))
        got = [(r.kind, r.entity, r.dxcc, r.count, r.calls) for r in rows]
        self.assertEqual(got, [
            ("rx_event", "no-call", "-", 1, 0),
            ("swl", "Not An Entity", "no", 1, 1),
            ("swl", "Testland", "yes", 3, 2),
            ("swl", "unknown", "-", 2, 2),       # no match, and /MM belongs to no entity
        ])
        self.assertEqual(rows[2].tsv(), "swl\tTestland\tEU\tyes\t3\t2")


class CliTests(unittest.TestCase):
    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(["--db", self.db, *argv])
        return code, out.getvalue(), err.getvalue()

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.db = os.path.join(d.name, "log.sqlite")
        self.cty = os.path.join(d.name, "cty.dat")
        pathlib.Path(self.cty).write_text(SAMPLE)
        for call in ("QA1AB", "ZZ1ZZ"):
            code, _, err = self.run_cli("add-swl", "--utc", "2026-12-27T18:30:00Z",
                                        "--freq-mhz", "145.5", "--mode", "FM", "--call", call)
            self.assertEqual(code, 0, err)

    def test_stats_with_cty(self):
        code, out, _ = self.run_cli("stats", "--cty", self.cty)
        self.assertEqual(code, 0)
        self.assertIn("\t".join(stats.ENTITY_HEADER), out)
        self.assertIn("swl\tTestland\tEU\tyes\t1\t1", out)
        self.assertIn("swl\tunknown\t-\t-\t1\t1", out)
        self.assertIn("not proof of location; CTY.DAT version 20261224, sha256 ", out)

    def test_stats_without_cty_unchanged(self):
        code, out, _ = self.run_cli("stats")
        self.assertEqual(code, 0)
        self.assertNotIn("entity", out)
        _, with_cty, _ = self.run_cli("stats", "--cty", self.cty)
        self.assertTrue(with_cty.startswith(out))       # --cty only appends a section

    def test_stats_bad_cty(self):
        code, out, err = self.run_cli("stats", "--cty", self.cty + ".missing")
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("error:", err)


if __name__ == "__main__":
    unittest.main()
