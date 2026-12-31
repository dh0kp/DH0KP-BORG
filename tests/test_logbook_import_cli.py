# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""`import-adif` command of the logbook CLI (#31), stage A.
Synthetic ADI and CTY data with invented callsigns only."""
import contextlib
import io
import os
import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
from borg.logbook import Kind, Logbook, adif  # noqa: E402
from borg.logbook import __main__ as cli  # noqa: E402

SAMPLE_CTY = """\
Testland:                 14:  28:  EU:   50.00:    -8.00:    -1.0:  QA:
    QA,QB,=VER20261224;
"""


def adi(*records):
    out = ["synthetic\n<ADIF_VER:5>3.1.4 <EOH>\n"]
    for i, (call, extra) in enumerate(records):
        f = {"CALL": call, "QSO_DATE": "20261227", "TIME_ON": f"18{i:02d}00",
             "FREQ": "14.074", "MODE": "FT8", **extra}
        out.append(" ".join(f"<{k}:{len(v)}>{v}" for k, v in f.items()) + " <EOR>\n")
    return "".join(out)


class ImportCliTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir = pathlib.Path(d.name)
        self.db = str(self.dir / "log.sqlite")
        self.file = self.dir / "in.adi"
        self.file.write_text(adi(("Q1AAA", {}), ("Q2BBB", {"SWL": "Y"}), ("Q3CCC", {})))

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli.main(["--db", self.db, *args])
        return rc, out.getvalue(), err.getvalue()

    def rows(self, out):
        lines = out.splitlines()
        self.assertEqual(lines[0].split("\t"), list(cli.IMPORT_HEADER))
        return [x.split("\t") for x in lines[1:] if x and not x.startswith("#")
                and x.split("\t")[0].isdigit()]

    def entries(self):
        lb = Logbook(self.db)
        try:
            return lb.entries()
        finally:
            lb.close()

    def test_dry_run_writes_nothing(self):
        rc, out, err = self.run_cli("import-adif", str(self.file), "--dry-run")
        self.assertEqual(rc, 0, err)
        self.assertEqual([r[:4] for r in self.rows(out)],
                         [["1", "new", "qso_candidate", "Q1AAA"], ["2", "new", "swl", "Q2BBB"],
                          ["3", "new", "qso_candidate", "Q3CCC"]])
        self.assertIn("# new: 3  duplicate: 0  rejected: 0", out)
        self.assertIn("# dry run: nothing written", out)
        self.assertFalse(os.path.exists(self.db))        # no file created
        # Into an existing logbook: unchanged byte for byte.
        self.assertEqual(self.run_cli("import-adif", str(self.file))[0], 0)
        before = pathlib.Path(self.db).read_bytes()
        self.file.write_text(adi(("Q4DDD", {})))
        rc, out, _ = self.run_cli("import-adif", str(self.file), "--dry-run", "--cty",
                                  str(self._cty()))
        self.assertEqual(rc, 0)
        self.assertIn("# new: 1", out)
        self.assertEqual(pathlib.Path(self.db).read_bytes(), before)
        self.assertEqual(len(self.entries()), 3)

    def test_import_then_reimport_gives_duplicates(self):
        rc, out, err = self.run_cli("import-adif", str(self.file))
        self.assertEqual(rc, 0, err)
        self.assertIn("# imported 3 entries", out)
        es = self.entries()
        self.assertEqual(sorted(e.kind for e in es),
                         sorted([Kind.QSO_CANDIDATE, Kind.QSO_CANDIDATE, Kind.SWL]))
        self.assertTrue(all(e.source == "adif-import" for e in es))
        lb = Logbook(self.db)
        self.addCleanup(lb.close)
        h = lb.history(es[0].id)
        self.assertEqual((len(h), h[0]["by"], h[0]["reason"]), (1, "adif-import", "ADIF import"))
        rc, out, err = self.run_cli("import-adif", str(self.file))
        self.assertEqual(rc, 0, err)
        self.assertEqual([r[1] for r in self.rows(out)], ["duplicate"] * 3)
        self.assertIn("# new: 0  duplicate: 3  rejected: 0", out)
        self.assertEqual(len(self.entries()), 3)

    def test_duplicate_inside_the_file(self):
        text = adi(("Q1AAA", {}))
        self.file.write_text(text + text.split("<EOH>\n", 1)[1])
        rc, out, _ = self.run_cli("import-adif", str(self.file), "--dry-run")
        self.assertEqual(rc, 0)
        self.assertEqual([r[1] for r in self.rows(out)], ["new", "duplicate"])

    def test_mixed_file_imports_good_records_and_skips_rejected(self):
        # Operator decision 31.12.2026: valid records are imported, rejected ones skipped.
        self.file.write_text(adi(("Q1AAA", {}), ("Q2BBB", {"BAND": "2m"}), ("Q3CCC", {}),
                                 ("Q4DDD", {"FREQ": "abc"})))
        # Dry run: same counts, writes nothing, creates no file.
        rc, out, err = self.run_cli("import-adif", str(self.file), "--dry-run")
        self.assertEqual(rc, cli.EXIT_REJECTED)
        rows = self.rows(out)
        self.assertEqual([r[:2] for r in rows], [["1", "new"], ["2", "rejected"], ["3", "new"],
                                                 ["4", "rejected"]])
        self.assertIn("does not match frequency", rows[1][4])
        self.assertIn("# new: 2  duplicate: 0  rejected: 2", out)
        self.assertIn("# dry run: nothing written", out)
        self.assertIn("would be skipped", err)
        self.assertFalse(os.path.exists(self.db))
        # Real import: the good records in one go, the bad ones listed and skipped.
        rc, out, err = self.run_cli("import-adif", str(self.file))
        self.assertEqual(rc, cli.EXIT_REJECTED)
        self.assertEqual([r[:2] for r in self.rows(out)], [r[:2] for r in rows])
        self.assertIn("# new: 2  duplicate: 0  rejected: 2", out)
        self.assertIn("# imported 2 entries", out)
        self.assertIn("2 record(s) rejected and skipped", err)
        self.assertEqual(sorted(e.call for e in self.entries()), ["Q1AAA", "Q3CCC"])
        # Re-import: duplicates for the good ones, the same rejects.
        rc, out, _ = self.run_cli("import-adif", str(self.file))
        self.assertEqual(rc, cli.EXIT_REJECTED)
        self.assertEqual([r[:2] for r in self.rows(out)],
                         [["1", "duplicate"], ["2", "rejected"], ["3", "duplicate"],
                          ["4", "rejected"]])
        self.assertIn("# new: 0  duplicate: 2  rejected: 2", out)
        self.assertEqual(len(self.entries()), 2)
        # A dry run against the filled logbook reports the same, and changes nothing.
        before = pathlib.Path(self.db).read_bytes()
        rc, out2, _ = self.run_cli("import-adif", str(self.file), "--dry-run")
        self.assertEqual(rc, cli.EXIT_REJECTED)
        self.assertEqual(self.rows(out2), self.rows(out))
        self.assertEqual(pathlib.Path(self.db).read_bytes(), before)

    def test_bad_files(self):
        big = self.dir / "big.adi"
        with open(big, "wb") as f:
            f.truncate(cli.MAX_ADIF_BYTES + 1)
        link = self.dir / "link.adi"
        link.symlink_to(self.file)
        cases = {
            "missing": self.dir / "missing.adi",
            "symlink": link,
            "directory": self.dir,
            "too large": big,
            "not ascii": self._write("u.adi", "<CALL:5>Q1ÄAA <EOR>"),
            "not adif": self._write("t.txt", "just some notes\n"),
            "no length": self._write("h.adi", "<html><body></body></html>"),
            "truncated": self._write("x.adi", "<CALL:9>Q1AAA <EOR>"),
            "no records": self._write("e.adi", "header only <EOH>\n"),
            "empty": self._write("z.adi", ""),
        }
        for name, path in cases.items():
            with self.subTest(name):
                rc, out, err = self.run_cli("import-adif", str(path))
                self.assertEqual(rc, cli.EXIT_BAD_INPUT, (out, err))
                self.assertIn("error: ", err)
                self.assertFalse(os.path.exists(self.db))  # checked before the logbook opens

    def test_usage_errors(self):
        for args in (("import-adif",), ("import-adif", str(self.file), "--owner", "Alice"),
                     ("import-adif", str(self.file), "--bogus")):
            with self.subTest(args), self.assertRaises(SystemExit) as cm:
                self.run_cli(*args)
            self.assertEqual(cm.exception.code, 2)
        rc, _, _ = self.run_cli("import-adif", str(self.file), "--cty",
                                str(self.dir / "missing.dat"))
        self.assertEqual(rc, 2)
        self.assertFalse(os.path.exists(self.db))

    def test_owner(self):
        rc, _, err = self.run_cli("import-adif", str(self.file), "--owner", "u-trainee-1")
        self.assertEqual(rc, 0, err)
        self.assertEqual({e.owner_id for e in self.entries()}, {"u-trainee-1"})
        rc, out, _ = self.run_cli("list", "--owner", "u-trainee-1")
        self.assertEqual(len(out.splitlines()), 3)
        # Duplicates are found whatever the owner, as with add-swl.
        rc, out, _ = self.run_cli("import-adif", str(self.file), "--owner", "station")
        self.assertIn("duplicate: 3", out)
        self.file.write_text(adi(("Q5EEE", {})))
        self.assertEqual(self.run_cli("import-adif", str(self.file))[0], 0)
        unowned = [e for e in self.entries() if e.call == "Q5EEE"]
        self.assertIsNone(unowned[0].owner_id)          # counts as the station
        rc, out, _ = self.run_cli("list", "--owner", "station")
        self.assertIn("Q5EEE", out)
        self.assertNotIn("u-trainee-1", self.run_cli("export-adif")[1])  # never in ADIF

    def _cty(self):
        p = self.dir / "cty.dat"
        p.write_text(SAMPLE_CTY)
        return p

    def _write(self, name, text):
        p = self.dir / name
        p.write_bytes(text.encode("utf-8"))
        return p

    def test_cty_stores_hints_and_shows_mismatches(self):
        self.file.write_text(adi(("QA1AB", {"COUNTRY": "Otherland"}),
                                 ("QB2CD", {"COUNTRY": "testland"}), ("Q3CCC", {})))
        rc, out, err = self.run_cli("import-adif", str(self.file), "--dry-run",
                                    "--cty", str(self._cty()))
        self.assertEqual(rc, 0, err)
        self.assertIn("# DXCC hints computed: 3; ADIF DXCC/COUNTRY vs hint mismatch: 1", out)
        self.assertFalse(os.path.exists(self.db))
        rc, out, err = self.run_cli("import-adif", str(self.file), "--cty", str(self._cty()))
        self.assertEqual(rc, 0, err)
        lines = out.splitlines()
        i = lines.index("\t".join(cli.LIST_DXCC_HEADER))
        rows = [x.split("\t") for x in lines[i + 1:] if not x.startswith("#")]
        self.assertEqual([(r[2], r[3], r[7], r[8]) for r in rows],
                         [("QA1AB", "Testland", "Otherland", "mismatch"),
                          ("QB2CD", "Testland", "testland", "match"),
                          ("Q3CCC", "", "", "")])
        self.assertIn("# DXCC hints stored: 3; ADIF DXCC/COUNTRY vs hint mismatch: 1", out)
        lb = Logbook(self.db)
        self.addCleanup(lb.close)
        stored = lb.dxcc_hints()
        self.assertEqual({r[0] for r in rows}, set(stored))   # the ids of the stored rows
        self.assertEqual(sorted(h.adif_check or "" for h in stored.values()),
                         ["", "match", "mismatch"])
        rc, out, _ = self.run_cli("list-dxcc", "--check", "mismatch")
        self.assertIn("QA1AB", out)

    def test_without_cty_no_hints(self):
        self.assertEqual(self.run_cli("import-adif", str(self.file))[0], 0)
        lb = Logbook(self.db)
        self.addCleanup(lb.close)
        self.assertEqual(lb.dxcc_hints(), {})


class PlanTests(unittest.TestCase):
    def test_plan_matches_import(self):
        lb = Logbook()
        self.addCleanup(lb.close)
        text = adi(("Q1AAA", {}), ("Q2BBB", {}))
        steps = adif.plan(lb, text)
        self.assertEqual([s[1] for s in steps], ["new", "new"])
        self.assertEqual(lb.entries(), [])                    # plan writes nothing
        self.assertEqual(adif.import_into(lb, text, owner_id="u-op-2"),
                         {"added": 2, "duplicates": 0})
        self.assertEqual({e.owner_id for e in lb.entries()}, {"u-op-2"})
        self.assertEqual([s[1] for s in adif.plan(lb, text)], ["duplicate", "duplicate"])
        with self.assertRaises(ValueError):
            adif.plan(lb, text, owner_id="Alice")

    def test_import_into_default_stays_all_or_nothing(self):
        lb = Logbook()
        self.addCleanup(lb.close)
        text = adi(("Q1AAA", {}), ("Q2BBB", {"BAND": "2m"}))
        with self.assertRaisesRegex(ValueError, "ADIF record 2"):
            adif.import_into(lb, text)
        self.assertEqual(lb.entries(), [])
        self.assertEqual(adif.import_into(lb, text, skip_rejected=True),
                         {"added": 1, "duplicates": 0, "rejected": 1})
        self.assertEqual(adif.import_into(lb, text, skip_rejected=True),
                         {"added": 0, "duplicates": 1, "rejected": 1})
        with self.assertRaises(ValueError):                    # a file that does not parse
            adif.import_into(lb, "<CALL:9>Q1AAA <EOR>", skip_rejected=True)


if __name__ == "__main__":
    unittest.main()
