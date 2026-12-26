# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Backup, verify and restore of the logbook (#31)."""
import contextlib
import hashlib
import io
import os
import pathlib
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))

from borg.logbook import Entry, Kind, Logbook, LogbookError, verify  # noqa: E402
from borg.logbook.__main__ import main  # noqa: E402

AT = "2026-12-26T14:00:00Z"


def sha(p):
    return hashlib.sha256(pathlib.Path(p).read_bytes()).hexdigest()


class BackupRestoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.d = pathlib.Path(self.tmp.name)
        self.db = str(self.d / "log.sqlite")
        lb = Logbook(self.db)
        self.ids = [lb.add(Entry(kind=Kind.SWL, start_utc=AT, call_raw=c, rx_mhz=145.5, mode="FM"))
                    for c in ("DL1ABC", "DK2XY")]
        lb.correct(self.ids[0], "op", "note", notes="second revision")  # max(rev) is not a first
        lb.close()

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_roundtrip(self):
        bak, new = str(self.d / "bak.sqlite"), str(self.d / "new.sqlite")
        before = sha(self.db)
        code, out, _ = self.run_cli("--db", self.db, "backup", "--out", bak)
        self.assertEqual((code, out.strip()), (0, f"backup of 2 entries verified: {bak}"))
        self.assertEqual(sha(self.db), before)                    # source unchanged
        bak_sha = sha(bak)
        code, out, _ = self.run_cli("--db", new, "restore", "--from", bak)
        self.assertEqual((code, out.strip()), (0, f"restored 2 entries into {new}"))
        self.assertEqual(sha(bak), bak_sha)                       # backup only read
        lb = Logbook(new)
        self.addCleanup(lb.close)
        self.assertEqual(sorted(e.id for e in lb.entries()), sorted(self.ids))
        self.assertEqual(verify(new), 2)

    def test_never_overwrites(self):
        bak = self.d / "bak.sqlite"
        bak.write_bytes(b"keep")
        code, _, err = self.run_cli("--db", self.db, "backup", "--out", str(bak))
        self.assertEqual(code, 1)
        self.assertIn("never overwrites", err)
        self.assertEqual(bak.read_bytes(), b"keep")
        good = str(self.d / "good.sqlite")
        self.run_cli("--db", self.db, "backup", "--out", good)
        before = sha(self.db)
        code, _, err = self.run_cli("--db", self.db, "restore", "--from", good)
        self.assertEqual(code, 1)
        self.assertIn("only into a new file", err)
        self.assertEqual(sha(self.db), before)
        link = self.d / "link.sqlite"
        link.symlink_to(self.d / "nowhere.sqlite")                # dangling link counts too
        with self.assertRaises(LogbookError) as cm:
            Logbook.restore(good, str(link))
        self.assertIn("only into a new file", str(cm.exception))
        self.assertFalse((self.d / "nowhere.sqlite").exists())

    def test_backup_of_missing_logbook_refused(self):
        missing = str(self.d / "missing.sqlite")
        code, _, err = self.run_cli("--db", missing, "backup", "--out", str(self.d / "b.sqlite"))
        self.assertEqual(code, 1)
        self.assertIn("is not a file", err)
        self.assertFalse(os.path.exists(missing))
        self.assertFalse((self.d / "b.sqlite").exists())

    @staticmethod
    def _break_index(con):
        # The table still reads, but its index no longer matches it.
        con.execute("PRAGMA writable_schema=ON")
        con.execute("UPDATE sqlite_master SET sql=replace(sql, '(call', '(mode') "
                    "WHERE name='entries_call'")

    def test_failed_backup_leaves_no_file(self):
        bad = self.d / "bad.sqlite"
        bad.write_bytes(pathlib.Path(self.db).read_bytes())
        con = sqlite3.connect(bad)
        con.execute("UPDATE entries SET data=json_set(data, '$.id', 'other')")
        con.commit()
        con.close()
        lb = Logbook.snapshot(str(bad))
        self.addCleanup(lb.close)
        out = self.d / "out.sqlite"
        with self.assertRaises(LogbookError):
            lb.backup(str(out))
        self.assertFalse(out.exists())

    def test_backup_never_changes_the_source(self):
        empty = self.d / "empty.sqlite"
        empty.write_bytes(b"")                    # Logbook() would create the schema here
        code, out, _ = self.run_cli("--db", str(empty), "backup", "--out", str(self.d / "e.sqlite"))
        self.assertEqual(code, 0)
        self.assertIn("backup of 0 entries", out)
        self.assertEqual(empty.read_bytes(), b"")

    def test_backup_into_missing_directory(self):
        out = self.d / "missing" / "b.sqlite"
        code, _, err = self.run_cli("--db", self.db, "backup", "--out", str(out))
        self.assertEqual(code, 1)
        self.assertRegex(err, r"(?m)^error: cannot back up: ")
        self.assertFalse(out.parent.exists())

    def test_revision_after_is_always_required(self):
        # The real schema has after NOT NULL; this table does not, so the check
        # itself must refuse an empty after (review of #117).
        from borg.logbook import store
        con = sqlite3.connect(":memory:")
        self.addCleanup(con.close)
        con.execute("CREATE TABLE entries (id, data)")
        con.execute("CREATE TABLE revisions (rev, entry_id, before, after)")
        con.execute("INSERT INTO revisions VALUES (1, 'a', NULL, NULL)")
        with self.assertRaises(LogbookError) as cm:
            store._verify_rows(con, "x")
        self.assertIn("has no readable 'after'", str(cm.exception))

    def test_verify_rejects_bad_files(self):
        def variant(name, fn):
            p = self.d / name
            p.write_bytes(pathlib.Path(self.db).read_bytes())
            con = sqlite3.connect(p)
            fn(con)
            con.commit()
            con.close()
            return str(p)
        cases = {
            "schema": (variant("s.sqlite", lambda c: c.execute("PRAGMA user_version = 99")),
                       "has schema 99"),
            "old schema": (variant("o.sqlite", lambda c: c.execute("PRAGMA user_version = 0")),
                           "has schema 0"),
            "index": (variant("x.sqlite", self._break_index), "failed the integrity check"),
            "no table": (variant("t.sqlite", lambda c: c.execute("DROP TABLE revisions")),
                         "cannot read the logbook tables"),
            "revision": (variant("v.sqlite", lambda c: c.execute(
                "UPDATE revisions SET after='{' WHERE rev=(SELECT max(rev) FROM revisions)")),
                "has no readable 'after'"),
            "late empty before": (variant("lb.sqlite", lambda c: c.execute(
                "UPDATE revisions SET before=NULL WHERE rev=(SELECT max(rev) FROM revisions)")),
                "has no previous state"),
            "first with before": (variant("fb.sqlite", lambda c: c.execute(
                "UPDATE revisions SET before=after WHERE rev=(SELECT min(rev) FROM revisions)")),
                "is the first one"),
            "orphan revision": (variant("or.sqlite", lambda c: c.executescript(
                "PRAGMA foreign_keys=OFF; UPDATE revisions SET entry_id='gone' "
                "WHERE rev=2")), "belongs to no entry"),
            "no history": (variant("nh.sqlite", lambda c: c.execute(
                "DELETE FROM revisions WHERE entry_id=(SELECT max(id) FROM entries)")),
                "has no revision history"),
            "json": (variant("j.sqlite", lambda c: c.execute("UPDATE entries SET data='{'")),
                     "is invalid"),
            "rule": (variant("r.sqlite", lambda c: c.execute(
                "UPDATE entries SET data=json_set(data, '$.kind', 'qso')")), "is invalid"),
            "id": (variant("i.sqlite", lambda c: c.execute(
                "UPDATE entries SET data=json_set(data, '$.id', 'other')")), "stores id"),
        }
        junk = self.d / "junk.sqlite"
        junk.write_bytes(b"not a database at all" * 100)
        cases["junk"] = (str(junk), "not a readable SQLite logbook")
        cases["missing"] = (str(self.d / "none.sqlite"), "is not a file")
        for name, (path, expect) in cases.items():
            with self.subTest(case=name):
                before = sha(path) if os.path.exists(path) else None
                with self.assertRaises(LogbookError) as cm:
                    verify(path)
                self.assertIn(expect, str(cm.exception))
                new = str(self.d / f"restored-{name}.sqlite")
                code, _, err = self.run_cli("--db", new, "restore", "--from", path)
                self.assertEqual(code, 1)
                self.assertIn("cannot restore", err)
                self.assertFalse(os.path.exists(new))
                if before:
                    self.assertEqual(sha(path), before)


if __name__ == "__main__":
    unittest.main()
