# SPDX-FileCopyrightText: 2027 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""The bundled AD1C CTY.CSV in data/cty/ (#31, operator decision 2027-01-02): pinned, licensed
(MIT, data/cty/LICENSE.CTY), read by the strict CTY.CSV parser. Hints, never proof of location."""
import contextlib
import hashlib
import io
import pathlib
import shutil
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg import upstream as up  # noqa: E402
from borg.logbook import cty  # noqa: E402
from borg.logbook.cty import BUNDLED, CtyError, CtyTable  # noqa: E402

DIR = ROOT / "data" / "cty"


class BundledFile(unittest.TestCase):
    def test_pinned_bytes_and_licence(self):
        data = (DIR / "cty.csv").read_bytes()
        self.assertEqual(hashlib.sha256(data).hexdigest(), cty.BUNDLED_SHA256)
        blob = hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()
        self.assertEqual(blob, "50049ad16d46d57c89207800a3590b1258b80a5f")   # QLog v0.55.1 tree
        lic = (DIR / "LICENSE.CTY").read_text(encoding="utf-8")
        self.assertEqual(up.licence_text_ids(lic), [frozenset({"MIT"})])
        src = (DIR / "SOURCE.md").read_text(encoding="utf-8")
        for token in (cty.BUNDLED_SHA256, "fa8e87b770a6404d98824537a397ee323137e087",
                      "VER" + cty.BUNDLED_VERSION, "Jim Reisert AD1C"):
            self.assertIn(token, src)

    def test_registry_entry_matches_pin(self):
        e = next(x for x in up.load()["entries"] if x["id"] == "ad1c-country-files")
        self.assertTrue(up.may_integrate(e))
        self.assertEqual(e["vendored_paths"], ["data/cty"])
        self.assertEqual(e["license"]["spdx_detected"], "MIT")
        self.assertIn(cty.BUNDLED_SHA256, e["pinned_version"])
        self.assertIn("VER" + cty.BUNDLED_VERSION, e["pinned_version"])


class BundledTable(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.t = CtyTable.load(BUNDLED)

    def test_version_source_and_size(self):
        self.assertEqual(self.t.version, cty.BUNDLED_VERSION)
        self.assertIn(cty.BUNDLED_SHA256, self.t.source)
        self.assertTrue(self.t.source.startswith("CTY.CSV"))
        self.assertGreater(len(self.t), 340)

    def test_known_prefixes(self):
        for call, number, name in (("DL1AAA", 230, "Fed. Rep. of Germany"), ("F1AAA", 227, "France"),
                                   ("JA1AAA", 339, "Japan"), ("VK2AAA", 150, "Australia"),
                                   ("KH6AAA", 110, "Hawaii"), ("CT3AAA", 256, "Madeira Islands")):
            with self.subTest(call):
                h = self.t.lookup(call)
                self.assertEqual((h.dxcc_number, h.entity.name), (number, name))
                self.assertIn("not proof of location", h.basis)

    def test_lower_case_primary_prefix(self):            # 3D2/c Conway Reef, an exact entry
        h = self.t.lookup("3D2CR")
        self.assertEqual((h.entity.name, h.dxcc_number, h.exact), ("Conway Reef", 489, True))

    def test_changed_copy_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = pathlib.Path(tmp) / "cty.csv"
            shutil.copyfile(DIR / "cty.csv", p)
            with p.open("a", encoding="latin-1") as f:
                f.write("QA,Testland,901,EU,14,28,50.00,-8.00,-1.0,QA;\n")
            CtyTable.load(p)                             # as a local file it is read as usual
            with mock.patch.object(cty, "BUNDLED_PATH", p), self.assertRaisesRegex(CtyError, "pinned"):
                CtyTable.load(BUNDLED)

    def test_cli_word_bundled(self):
        sys.path.insert(0, str(ROOT / "tools"))
        import dxcc_hint
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = dxcc_hint.main(["--cty", BUNDLED, "F1AAA"])
        self.assertEqual(rc, 0)
        self.assertIn("France", out.getvalue())
        self.assertIn("20261114", err.getvalue())


if __name__ == "__main__":
    unittest.main()
