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

if __name__ == "__main__":
    unittest.main()
