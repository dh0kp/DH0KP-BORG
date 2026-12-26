# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
import json
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]

class RegistryTests(unittest.TestCase):
    def test_inventory_contract(self):
        data = json.loads((ROOT / "hardware" / "registry.json").read_text())
        self.assertEqual(data["schema_version"], 1)
        devices = data["devices"]
        self.assertTrue(devices)
        self.assertEqual(len({d["id"] for d in devices}), len(devices))
        for d in devices:
            self.assertTrue(d["id"].startswith("BORG-"))
            self.assertTrue(d["model"].strip())
            self.assertTrue(d["role"].strip())
            self.assertIn(d["status"], {"available-unverified", "availability-unknown", "candidate"})

    def test_bootstrap_documents_exist(self):
        for name in ("README.md", "AGENTS.md", "CONTRIBUTING.md", "SECURITY.md",
                     "docs/ARCHITECTURE.md", "docs/ROADMAP.md", "hardware/README.md",
                     "docs/CONTRACTS.md", "docs/TESTING.md"):
            self.assertTrue((ROOT / name).is_file(), name)

    def test_licence_files_and_spdx_headers(self):
        for name in ("LICENSE", "LICENSING.md", "LICENSES/GPL-3.0-or-later.txt", "LICENSES/CERN-OHL-S-2.0.txt",
                     "LICENSES/CC-BY-SA-4.0.txt"):
            self.assertTrue((ROOT / name).is_file(), name)
        licensing = (ROOT / "LICENSING.md").read_text(encoding="utf-8")
        self.assertIn("CC-BY-SA-4.0", licensing)
        rows = [line for line in licensing.splitlines()
                if line.startswith("|") and not line.startswith("|--") and "Content" not in line]
        self.assertGreaterEqual(len(rows), 4)
        for row in rows:  # every row names an SPDX licence, none is left undecided
            with self.subTest(row=row[:40]):
                self.assertRegex(row, r"GPL-3\.0-or-later|CERN-OHL-S-2\.0|CC-BY-SA-4\.0")
                self.assertNotRegex(row.lower(), r"\b(open|pending|undecided|tbd)\b|offen")
        for top in ("src", "tests", "tools", "firmware"):  # project code only, no venv/build
            for src in sorted((ROOT / top).glob("**/*.py")):
                head = "\n".join(src.read_text(encoding="utf-8").splitlines()[:4])
                with self.subTest(str(src.relative_to(ROOT))):
                    self.assertIn("SPDX-License-Identifier: GPL-3.0-or-later", head)


if __name__ == "__main__":
    unittest.main()
