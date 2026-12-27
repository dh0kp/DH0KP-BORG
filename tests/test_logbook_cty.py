# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""CTY.DAT lookup (#31). Synthetic table only: invented entities and calls,
not a copy of the AD1C file."""
import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
from borg.logbook.cty import CtyError, CtyTable  # noqa: E402

SAMPLE = """\
Testland:                 14:  28:  EU:   50.00:    -8.00:    -1.0:  QA:
    QA,QB,QC(15)[29],=QZ9SPECIAL,=VER20261224;
Testland Island:          14:  27:  EU:   51.00:    -9.00:    -1.0:  QA0I:
    QA0I,=QA0XYZ;
Not An Entity:            15:  28:  EU:   45.00:    -7.00:    -1.0:  *QX:
    QX;
"""


class CtyTests(unittest.TestCase):
    def setUp(self):
        self.t = CtyTable.parse(SAMPLE)

    def test_longest_prefix_and_exact(self):
        self.assertEqual(self.t.lookup("QA1ABC").entity.name, "Testland")
        self.assertEqual(self.t.lookup("QA0IBC").entity.name, "Testland Island")   # longer prefix wins
        h = self.t.lookup("QA0XYZ")
        self.assertTrue(h.exact)
        self.assertEqual(h.entity.name, "Testland Island")
        self.assertEqual(self.t.lookup("qz9special").entity.name, "Testland")       # exact beats no prefix
        self.assertIn("not proof", h.basis)

    def test_zone_overrides(self):
        h = self.t.lookup("QC2AA")
        self.assertEqual((h.cq_zone, h.itu_zone), (15, 29))
        self.assertEqual((self.t.lookup("QB2AA").cq_zone, self.t.lookup("QB2AA").itu_zone), (14, 28))

    def test_portable_forms(self):
        self.assertEqual(self.t.lookup("QX1AB/P").entity.name, "Not An Entity")
        self.assertEqual(self.t.lookup("QA0I/QX1AB").entity.name, "Testland Island")  # prefix part decides
        self.assertEqual(self.t.lookup("QX1AB/QA").entity.name, "Testland")
        self.assertIsNone(self.t.lookup("QA1AB/MM"))                  # maritime mobile: no entity
        self.assertIsNone(self.t.lookup("QA1AB/AM"))                  # aeronautical mobile
        self.assertIsNone(self.t.lookup("QA1AB/QX2CD"))               # equal length: ambiguous
        self.assertEqual(self.t.lookup("QA1AB/M").entity.name, "Testland")

    def test_non_dxcc_and_unknown(self):
        self.assertFalse(self.t.lookup("QX1AB").entity.dxcc)
        self.assertIsNone(self.t.lookup("ZZ1ZZ"))
        self.assertIsNone(self.t.lookup(""))

    def test_bad_files(self):
        for bad in ("", "Name: 1: 2: EU: 0: 0: 0:", "X: a: 2: EU: 0: 0: 0: XA: XA;",
                    "Bad\tName: 1: 2: EU: 0: 0: 0: XA: XA;"):
            with self.subTest(bad), self.assertRaises(CtyError):
                CtyTable.parse(bad)
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        p = pathlib.Path(d.name) / "cty.dat"
        p.write_text(SAMPLE)
        t = CtyTable.load(p)
        h = t.lookup("QA1A")
        self.assertEqual(h.entity.prefix, "QA")
        self.assertEqual(t.version, "20261224")
        self.assertIn("version 20261224, sha256 ", h.source)
        with self.assertRaises(CtyError):
            CtyTable.load(d.name)                                     # not a regular file


class ToolTests(unittest.TestCase):
    def test_tool(self):
        import contextlib
        import io
        tools = str(pathlib.Path(__file__).resolve().parents[1] / "tools")
        sys.path.insert(0, tools)
        self.addCleanup(sys.path.remove, tools)
        import dxcc_hint
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        p = pathlib.Path(d.name) / "cty.dat"
        p.write_text(SAMPLE)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(dxcc_hint.main(["--cty", str(p), "QA1AB", "ZZ1ZZ"]), 1)
        self.assertIn("version 20261224", err.getvalue())
        err2 = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err2):
            self.assertEqual(dxcc_hint.main(["--cty", str(p) + ".missing", "QA1AB"]), 2)
        self.assertIn("not proof", err2.getvalue())
        self.assertIn("QA1AB\tTestland", out.getvalue())
        self.assertIn("ZZ1ZZ\tunknown", out.getvalue())
        self.assertIn("not proof", err.getvalue())


if __name__ == "__main__":
    unittest.main()
