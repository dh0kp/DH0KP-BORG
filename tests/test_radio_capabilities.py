# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""UV-5R K1 capability descriptor (#207 B): fixed statuses, sourced rows, bench-verified only with evidence."""
import json
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
DESC = ROOT / "contracts" / "radio" / "uv5r-k1-capabilities.v1.json"
DOC = ROOT / "docs" / "radio" / "uv5r-k1-capabilities.md"
STATUSES = {"documented", "implemented-simulated", "bench-verified", "not-supported-per-sources", "not-evidenced"}
CLASSES = {"clone-read", "configuration-write", "live-read", "live-control", "tx"}


class Descriptor(unittest.TestCase):
    def setUp(self):
        self.d = json.loads(DESC.read_text())

    def test_header(self):
        self.assertEqual(self.d["contract"], "borg.radio.k1-capabilities")
        self.assertEqual(self.d["version"], 1)
        self.assertEqual(set(self.d["statuses"]), STATUSES)
        self.assertEqual(set(self.d["classes"]), CLASSES)

    def test_rows(self):
        ids = [f["id"] for f in self.d["functions"]]
        self.assertEqual(len(ids), len(set(ids)))
        for f in self.d["functions"]:
            with self.subTest(f["id"]):
                self.assertIn(f["status"], STATUSES)
                self.assertIn(f["class"], CLASSES)
                if f["status"] != "not-evidenced":
                    self.assertTrue(f["sources"], "a row needs a source or status not-evidenced")
                for s in f["sources"]:
                    self.assertIn(s, self.d["sources"])

    def test_bench_verified_rows_carry_evidence(self):
        # bench-verified needs a recorded bench run (#207): every such row links it, other rows have none.
        doc = DOC.read_text()
        bench = [f for f in self.d["functions"] if f["status"] == "bench-verified"]
        for f in self.d["functions"]:
            with self.subTest(f["id"]):
                if f["status"] == "bench-verified":
                    self.assertTrue(f.get("evidence"), "a bench-verified row needs an evidence link")
                    for url in f["evidence"]:
                        self.assertRegex(url, r"\Ahttps://github\.com/dh0kp/DH0KP-BORG/issues/\d+#issuecomment-\d+\Z")
                        self.assertIn(url, doc)
                else:
                    self.assertNotIn("evidence", f)
        self.assertEqual(doc.count("| bench-verified |"), len(bench))

    def test_only_reads_and_the_unchanged_upload_are_bench_verified(self):
        bench = {f["id"] for f in self.d["functions"] if f["status"] == "bench-verified"}
        self.assertEqual(bench, {"clone.ident", "clone.firmware_version", "clone.read_image", "clone.upload_unchanged"})
        by_id = {f["id"]: f for f in self.d["functions"]}
        # a write with changed content stays unverified and needs its own operator release
        self.assertEqual(by_id["clone.write_image"]["status"], "documented")

    def test_no_live_claims_and_ptt_never_supported(self):
        by_id = {f["id"]: f for f in self.d["functions"]}
        for f in self.d["functions"]:
            if f["class"] in ("live-read", "live-control"):
                with self.subTest(f["id"]):
                    self.assertIn(f["status"], {"not-supported-per-sources", "not-evidenced"})
        self.assertEqual(by_id["tx.ptt_command"]["status"], "not-supported-per-sources")

    def test_sources_are_known_kinds_and_upstream_pinned(self):
        for sid, s in self.d["sources"].items():
            with self.subTest(sid):
                self.assertIn(s["kind"], self.d["source_kinds"])
                if s["kind"] == "repo":
                    self.assertTrue((ROOT / s["url"]).is_file())
                elif "github.com/kk7ds/chirp" in s["url"]:
                    self.assertIn("fcfe966d4b2f2bcea3174370fb58afa0f3b89449", s["url"])
                else:
                    self.assertTrue(s["url"].startswith("https://"))

    def test_doc_rows_match_descriptor(self):
        doc = DOC.read_text()
        self.assertIn("contracts/radio/uv5r-k1-capabilities.v1.json", doc)
        for sid in self.d["sources"]:
            if self.d["sources"][sid]["kind"] != "repo":
                with self.subTest(sid):
                    self.assertTrue(sid in doc, f"source id {sid} missing in the doc")


if __name__ == "__main__":
    unittest.main()
