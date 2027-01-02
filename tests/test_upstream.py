# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Upstream registry (#46): shipped data valid, reuse gates enforced."""
import copy
import pathlib
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg import upstream as up  # noqa: E402

UAC = "firmware/borg-node/components/usb_host_uac"
APACHE = (ROOT / UAC / "LICENSE").read_text(encoding="utf-8")
MIT = ("Permission is hereby granted, free of charge, to any person obtaining a copy\n"
       "of this software ...\nTHE SOFTWARE IS PROVIDED \"AS IS\", WITHOUT WARRANTY OF ANY KIND\n")

APPROVED = {
    "id": "example-lib", "name": "example", "area": "sdr-dsp", "issues": [11],
    "status": "approved-for-simulation", "canonical_url": "https://example.invalid/lib",
    "license": {"spdx_detected": "MIT", "source": "upstream LICENSE", "verified": True,
                "gpl3_compatible": "compatible"},
    "pinned_version": "v1.2.3", "integration": "package",
    "evidence": [{"kind": "licence", "ref": "LICENSE at v1.2.3"},
                 {"kind": "simulation", "ref": "tests/test_example.py"}],
}
# #46: evaluated on the licence files and notices at the latest upstream tag (docs/UPSTREAM.md)
EVALUATED = {
    "wavelog-wavelog": "MIT", "w1hkj-fldigi": "GPL-3.0-or-later", "jgaeddert-liquid-dsp": "MIT",
    "pothosware-soapysdr": "BSL-1.0", "gnuradio-gnuradio": "GPL-3.0-or-later",
    "drowe67-codec2": "LGPL-2.1-only", "f4exb-sdrangel": "GPL-3.0-or-later",
    "scikit-rf-scikit-rf": "BSD-3-Clause", "nanovna-saver-nanovna-saver": "GPL-3.0-or-later",
    "qlog": "GPL-3.0-or-later",
    "w1hkj-flrig": "GPL-3.0-or-later AND GPL-3.0-only AND LGPL-3.0-or-later",
    "pyvisa-pyvisa": "MIT",
    "kj7lnw-xnec2c": "GPL-2.0-or-later AND GPL-3.0-or-later",
}


class UpstreamRegistryTests(unittest.TestCase):
    def test_shipped_registry_valid_and_only_checked_entries_integrable(self):
        reg = up.load()
        self.assertEqual(up.validate(reg), [])
        self.assertGreaterEqual(len(reg["entries"]), 25)
        for e in reg["entries"]:
            with self.subTest(e["id"]):
                if e["id"] in ("espressif-esp-idf", "espressif-esp-usb-uac"):   # #124, #23: licence checked
                    self.assertEqual(e["status"], "approved-for-simulation")
                    self.assertTrue(up.may_integrate(e))
                    self.assertEqual(e["license"]["spdx_detected"], "Apache-2.0")
                    continue
                if e["id"] == "ad1c-country-files":   # #31: bundled data, pinned by sha256
                    self.assertEqual(e["status"], "approved-for-simulation")
                    self.assertTrue(up.may_integrate(e))
                    self.assertEqual(e["vendored_paths"], ["data/cty"])
                    self.assertEqual((e["license"]["spdx_detected"], e["integration"]), ("MIT", "package"))
                    self.assertNotIn("ci", {x["kind"] for x in e["evidence"]})
                    continue
                if e["id"] == "kk7ds-chirp":     # #207: optional library, licence checked, no CI
                    self.assertEqual(e["status"], "approved-for-simulation")
                    self.assertTrue(up.may_integrate(e))
                    self.assertNotIn("ci", {x["kind"] for x in e["evidence"]})
                    continue
                if e["id"] in ("hamlib-hamlib", "wb2osz-direwolf"):   # #46: licence checked, CI pinned, CI-run PoCs
                    self.assertEqual(e["status"], "approved-for-simulation")
                    self.assertTrue(up.may_integrate(e))
                    kinds = [x["kind"] for x in e["evidence"]]
                    self.assertIn("simulation", kinds)              # the step needs it, a pin alone is not enough
                    self.assertNotIn("ci", kinds)                   # not integrated
                    self.assertNotIn("bench", kinds)                # simulation never counts as bench
                    self.assertEqual(e.get("vendored_paths", []), [])   # process boundary, nothing vendored
                    self.assertEqual(e["ci_package"]["version"], e["pinned_version"])
                    self.assertIs(e["license"]["verified"], True)
                    self.assertEqual(e["integration"], "api-cli")
                    continue
                if e["id"] == "withastro-astro":   # #25 ADR-0020 step 7: CI build, then the Pages run
                    self.assertEqual(e["status"], "integrated")
                    self.assertTrue(up.may_integrate(e))
                    self.assertEqual((e["license"]["spdx_detected"], e["license"]["gpl3_compatible"]),
                                     ("MIT", "compatible"))
                    self.assertEqual({x["kind"] for x in e["evidence"]}, {"licence", "simulation", "ci"})
                    self.assertTrue(any("53235174227" in x["ref"] for x in e["evidence"] if x["kind"] == "ci"))
                    self.assertTrue(any("site-astro" in x["ref"] for x in e["evidence"] if x["kind"] == "simulation"))
                    self.assertEqual((e["pinned_version"], e["integration"]), ("7.5.5", "package"))
                    self.assertIn("astro@7.5.5", e["license"]["source"])
                    continue
                if e["id"] in EVALUATED:          # #46: licence verified at the latest tag, not pinned
                    self.assertEqual(e["status"], "evaluated")
                    self.assertFalse(up.may_integrate(e))           # evaluated is below the reuse gate
                    self.assertIs(e["license"]["verified"], True)
                    self.assertEqual(e["license"]["spdx_detected"], EVALUATED[e["id"]])
                    self.assertEqual(e["license"]["gpl3_compatible"], "compatible")
                    self.assertEqual({x["kind"] for x in e["evidence"]}, {"licence"})
                    self.assertIsNone(e["pinned_version"])
                    self.assertRegex(e["license"]["source"], r"commit [0-9a-f]{40}")
                    self.assertRegex(e["license"]["source"], r"sha256 [0-9a-f]{64}")
                    continue
                self.assertEqual(e["status"], "discovered")
                self.assertFalse(up.may_integrate(e))
                self.assertIs(e["license"]["verified"], False)
        self.assertTrue(up.by_issue(reg, 31))

    def test_complete_approved_entry_passes_gate(self):
        self.assertEqual(up.validate_entry(APPROVED), [])
        self.assertTrue(up.may_integrate(APPROVED))

    def test_missing_evidence_blocks_gate(self):
        cases = {
            "unverified licence": lambda e: e["license"].update(verified=False),
            "NOASSERTION": lambda e: e["license"].update(spdx_detected="NOASSERTION"),
            "no compat decision": lambda e: e["license"].update(gpl3_compatible="unassessed"),
            "incompatible": lambda e: e["license"].update(gpl3_compatible="incompatible"),
            "no pin": lambda e: e.update(pinned_version=None),
            "no simulation evidence": lambda e: e.update(evidence=e["evidence"][:1]),
            "no licence evidence": lambda e: e.update(evidence=e["evidence"][1:]),
            "no integration path": lambda e: e.update(integration="unassessed"),
            "no issue": lambda e: e.update(issues=[]),
            "blank evidence ref": lambda e: e["evidence"].append({"kind": "ci", "ref": " "}),
        }
        for name, change in cases.items():
            with self.subTest(name):
                e = copy.deepcopy(APPROVED)
                change(e)
                self.assertTrue(up.validate_entry(e))
                self.assertFalse(up.may_integrate(e))

    def test_higher_statuses_need_ci_and_bench(self):
        e = copy.deepcopy(APPROVED)
        e["status"] = "integrated"
        self.assertTrue(up.validate_entry(e))
        e["evidence"].append({"kind": "ci", "ref": "CI run"})
        self.assertEqual(up.validate_entry(e), [])
        e["status"] = "bench-verified"
        self.assertIn("bench-verified needs bench evidence (simulation never counts)", up.validate_entry(e))
        e["evidence"].append({"kind": "bench", "ref": "bench log"})
        self.assertEqual(up.validate_entry(e), [])

    def test_rejected_needs_reason_and_never_integrates(self):
        e = copy.deepcopy(APPROVED)
        e["status"] = "rejected"
        self.assertTrue(up.validate_entry(e))
        e["notes"] = "licence incompatible"
        self.assertEqual(up.validate_entry(e), [])
        self.assertFalse(up.may_integrate(e))

    def test_fork_needs_update_plan(self):
        e = copy.deepcopy(APPROVED)
        e["integration"] = "fork"
        self.assertTrue(up.validate_entry(e))
        e["notes"] = "fork justified; update plan: rebase monthly on upstream releases"
        self.assertEqual(up.validate_entry(e), [])

    def test_spdx_expression_parsing(self):
        self.assertEqual(up.spdx_alternatives("MIT"), [["MIT"]])
        self.assertEqual(up.spdx_alternatives("LGPL-2.1-or-later AND GPL-2.0-or-later"),
                         [["LGPL-2.1-or-later", "GPL-2.0-or-later"]])
        self.assertEqual(up.spdx_alternatives("GPL-2.0-only OR MIT AND BSD-3-Clause"),
                         [["GPL-2.0-only"], ["MIT", "BSD-3-Clause"]])          # AND binds tighter
        self.assertEqual(up.spdx_alternatives("GPL-3.0-or-later WITH GCC-exception-3.1"),
                         [["GPL-3.0-or-later"]])
        for bad in (None, "", " MIT", "MIT\n", "(MIT OR BSD-3-Clause)", "MIT and BSD-3-Clause",
                    "MIT AND", "MIT  AND BSD-3-Clause", "NOASSERTION", "NONE", "GPL-2.0", "GPL-3.0",
                    "LGPL-2.1", "AGPL-3.0", "GPL-2.0+", "gpl-2.0", "MIT AND GPL-3.0"):
            with self.subTest(bad=bad):
                self.assertIsNone(up.spdx_alternatives(bad))

    def test_ambiguous_gnu_licence_blocks_evaluated_and_above(self):
        for st in ("evaluated", "approved-for-simulation"):
            for spdx in ("GPL-3.0", "GPL-2.0+", "LGPL-2.1 AND MIT"):
                with self.subTest(st=st, spdx=spdx):
                    e = copy.deepcopy(APPROVED)
                    e["status"] = st
                    e["license"]["spdx_detected"] = spdx
                    self.assertIn(f"{st} needs a flat SPDX expression with -only/-or-later for GNU licences",
                                  up.validate_entry(e))
                    self.assertFalse(up.may_integrate(e))
        e = copy.deepcopy(APPROVED)                       # discovered keeps the raw API detection
        e.update(status="discovered", pinned_version=None, evidence=[])
        e["license"].update(spdx_detected="GPL-3.0", verified=False, gpl3_compatible="unassessed")
        self.assertEqual(up.validate_entry(e), [])

    def test_gpl2_only_cannot_be_marked_compatible(self):
        for spdx in ("GPL-2.0-only", "MIT AND GPL-2.0-only", "gpl-2.0-only", "GPL-1.0-only",
                     "GPL-2.0-only OR GPL-1.0-only"):
            with self.subTest(spdx=spdx):
                e = copy.deepcopy(APPROVED)
                e["license"]["spdx_detected"] = spdx
                self.assertTrue(any("cannot be combined with GPL-3.0-or-later" in m
                                    for m in up.validate_entry(e)))
                self.assertFalse(up.may_integrate(e))
                e["license"]["gpl3_compatible"] = "process-boundary-only"
                self.assertEqual(up.validate_entry(e), [])
                e["license"]["gpl3_compatible"] = "incompatible"
                e["status"] = "evaluated"
                self.assertEqual(up.validate_entry(e), [])
        e = copy.deepcopy(APPROVED)                       # a compatible OR alternative suffices
        e["license"]["spdx_detected"] = "GPL-2.0-only OR GPL-3.0-or-later"
        self.assertEqual(up.validate_entry(e), [])

    def test_id_must_match_completely(self):
        for bad in ("example-lib\n", "Example", "-lib", ""):
            with self.subTest(bad=bad):
                e = copy.deepcopy(APPROVED)
                e["id"] = bad
                self.assertIn("id must be lower-case [a-z0-9._-]", up.validate_entry(e))

    def test_registry_level_errors(self):
        reg = up.load()
        self.assertTrue(up.validate({}))
        dup = copy.deepcopy(reg)
        dup["entries"].append(dup["entries"][0])
        self.assertTrue(any("duplicate" in m for m in up.validate(dup)))
        bad = copy.deepcopy(reg)
        bad["entries"][0]["status"] = "approved"
        self.assertTrue(up.validate(bad))
        self.assertFalse(up.may_integrate(bad["entries"][0]))


def _walk_files(root):
    """Files under root without git: skips .git, caches and build output. Only for the real-tree test."""
    skip = {".git", "__pycache__", "build", "managed_components", ".venv"}
    out = []
    for p in sorted(pathlib.Path(root).rglob("*")):
        rel = p.relative_to(root)
        if p.is_file() and not skip.intersection(rel.parts):
            out.append(rel.as_posix())
    return out


CI_PACKAGE = {"runner": "ubuntu-24.04", "package": "libexample-utils", "version": "1.2.3-1build2",
              "source": "Ubuntu archive"}


class CiPackageTests(unittest.TestCase):
    """#46: optional ci_package records the exact distribution package the hosted CI installs."""

    def _entry(self, **change):
        e = copy.deepcopy(APPROVED)
        e.update(pinned_version="1.2.3-1build2", ci_package=dict(CI_PACKAGE, **change))
        return e

    def test_valid_and_optional(self):
        self.assertEqual(up.validate_entry(self._entry()), [])
        epoch = self._entry(version="2:1.7+dfsg-2~bpo1")
        epoch["pinned_version"] = "2:1.7+dfsg-2~bpo1"
        self.assertEqual(up.validate_entry(epoch), [])
        self.assertNotIn("ci_package", APPROVED)
        self.assertEqual(up.validate_entry(APPROVED), [])

    def test_bad_values_refused(self):
        cases = {
            "latest runner": dict(runner="ubuntu-latest"),
            "other runner": dict(runner="windows-2022"),
            "upper-case package": dict(package="LibHamlib"),
            "version range": dict(version=">=4.5"),
            "wildcard version": dict(version="4.5.*"),
            "blank source": dict(source=" "),
            "pin mismatch": dict(version="1.2.4-1"),
        }
        for name, change in cases.items():
            with self.subTest(name):
                self.assertTrue(up.validate_entry(self._entry(**change)))
        for name, value in {"not an object": "ubuntu-24.04", "missing key": {"runner": "ubuntu-24.04"},
                            "extra key": dict(CI_PACKAGE, arch="amd64")}.items():
            with self.subTest(name):
                e = self._entry()
                e["ci_package"] = value
                self.assertTrue(up.validate_entry(e))


class CiWorkflowMatchesRegistry(unittest.TestCase):
    """#46: .github/workflows/ci.yml installs exactly the registry's ci_package pins (parsed as text)."""

    def setUp(self):
        self.ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        self.pins = [e["ci_package"] for e in up.load()["entries"] if "ci_package" in e]

    def test_hamlib_and_direwolf_pinned(self):
        self.assertEqual({c["package"] for c in self.pins}, {"libhamlib-utils", "direwolf"})

    def test_runner_matches_registry(self):
        runners = re.findall(r"^\s*runs-on:\s*(\S+)\s*$", self.ci, re.MULTILINE)
        self.assertTrue(runners)
        self.assertEqual(set(runners), {c["runner"] for c in self.pins})

    def test_apt_install_uses_exact_registry_versions(self):
        installs = [line for line in self.ci.splitlines() if "apt-get install" in line]
        self.assertEqual(len(installs), 1)
        args = installs[0].split("apt-get install", 1)[1].split()
        pkgs = dict(a.split("=", 1) if "=" in a else (a, None) for a in args if not a.startswith("-"))
        self.assertEqual(pkgs, {c["package"]: c["version"] for c in self.pins})

    def test_actions_pinned_to_commit(self):
        uses = re.findall(r"^\s*-?\s*uses:\s*(\S+)", self.ci, re.MULTILINE)
        self.assertTrue(uses)
        for u in uses:
            with self.subTest(u):
                self.assertRegex(u, r"@[0-9a-f]{40}$")


class VendoredCodeTests(unittest.TestCase):
    """Vendored third-party directories must map to an integrable entry with a matching licence."""

    def test_shipped_tree_every_vendored_directory_covered(self):
        try:
            files = up.tracked_files(ROOT)
        except (OSError, subprocess.SubprocessError):             # no git checkout (review copy, tarball)
            files = _walk_files(ROOT)
        self.assertEqual(up.vendored_dirs(files), ["data/cty", UAC])   # detection must not go silently empty
        self.assertEqual(up.check_vendored(up.load(), ROOT, files), [])
        e = next(x for x in up.load()["entries"] if x["id"] == "espressif-esp-usb-uac")
        self.assertEqual(e["vendored_paths"], [UAC])
        self.assertEqual(up.licence_text_ids(APACHE), [frozenset({"Apache-2.0"})])

    def _tree(self, files):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for rel, text in files.items():
            path = pathlib.Path(tmp.name) / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        return tmp.name, sorted(files)

    def _registry(self, **changes):
        e = copy.deepcopy(APPROVED)
        e["license"]["spdx_detected"] = "Apache-2.0"
        e["vendored_paths"] = ["fw/components/lib"]
        e.update(changes)
        return {"contract": "borg.upstream-registry", "version": 1, "entries": [e]}

    def test_detection(self):
        files = ["LICENSE", "LICENSES/MIT.txt", "src/borg/x.py", "fw/components/lib/a.c",
                 "fw/components/lib/sub/b.c", "fw/components/README.md", "tools/x/COPYING.LIB",
                 "web/vendor/NOTICE", "fw/managed/idf_component.yml", "docs/LICENSE-notes/x.md",
                 "fw/main/main.c"]
        self.assertEqual(up.vendored_dirs(files, {"ext/mod"}),
                         ["ext/mod", "fw/components/lib", "fw/managed", "tools/x", "web/vendor"])

    def test_covered_directory_passes(self):
        root, files = self._tree({"fw/components/lib/LICENSE": APACHE,
                                  "fw/components/lib/idf_component.yml": 'version: "1.0.0"\nlicense: "Apache-2.0"\n',
                                  "fw/components/lib/a.c": "/* SPDX-License-Identifier: Apache-2.0 */\n"})
        self.assertEqual(up.check_vendored(self._registry(), root, files), [])

    def test_failures(self):
        lic = {"fw/components/lib/LICENSE": APACHE}
        cases = {
            "no entry": (lic, self._registry(vendored_paths=[]), "vendored, but no registry entries"),
            "not integrable": (lic, self._registry(status="discovered", pinned_version=None),
                               "does not pass may_integrate()"),
            "licence text differs": ({"fw/components/lib/LICENSE": MIT}, self._registry(),
                                     "licence text is MIT, entry says Apache-2.0"),
            "unknown licence text": ({"fw/components/lib/LICENSE": "all rights reserved\n"},
                                     self._registry(), "licence text not recognised"),
            "no licence at all": ({"fw/components/lib/a.c": "int x;\n"}, self._registry(),
                                  "no LICENSE/COPYING file or manifest licence"),
            "manifest differs": ({**lic, "fw/components/lib/idf_component.yml": "license: MIT\n"},
                                 self._registry(), "manifest licence 'MIT' not covered"),
            "header differs": ({**lic, "fw/components/lib/x/b.c": "// SPDX-License-Identifier: GPL-2.0-only\n"},
                               self._registry(), "SPDX-License-Identifier 'GPL-2.0-only' not covered"),
            "stale path": (lic, self._registry(vendored_paths=["fw/components/lib", "fw/components/gone"]),
                           "fw/components/gone: listed in vendored_paths"),
        }
        for name, (tree, reg, msg) in cases.items():
            with self.subTest(name):
                root, files = self._tree(tree)
                problems = up.check_vendored(reg, root, files)
                self.assertTrue(any(msg in m for m in problems), problems)

    def test_two_claims_and_nested_directory(self):
        root, files = self._tree({"fw/components/lib/LICENSE": APACHE,
                                  "fw/components/lib/third/LICENSE": MIT})
        reg = self._registry()
        self.assertIn("fw/components/lib/third: vendored, but no registry entries list it in vendored_paths",
                      up.check_vendored(reg, root, files))       # nested MIT text is not the parent's licence
        twin = copy.deepcopy(reg["entries"][0])
        twin["id"] = "twin"
        reg["entries"].append(twin)
        self.assertTrue(any("already claimed by example-lib" in m for m in up.validate(reg)))
        self.assertTrue(any("vendored, but 2 registry entries" in m for m in up.check_vendored(reg, root, files)))

    def test_vendored_paths_format(self):
        for bad in ("/abs", "a/../b", "a/", "./a", "a\n", 3, ""):
            with self.subTest(bad=bad):
                e = copy.deepcopy(APPROVED)
                e["vendored_paths"] = [bad]
                self.assertIn("vendored_paths must be distinct repo-relative directory paths",
                              up.validate_entry(e))
                self.assertFalse(up.may_integrate(e))
        e = copy.deepcopy(APPROVED)
        e["vendored_paths"] = ["a/b", "a/b"]
        self.assertTrue(up.validate_entry(e))
        reg = {"contract": "borg.upstream-registry", "version": 1, "entries": [copy.deepcopy(APPROVED)]}
        reg["entries"][0]["vendored_paths"] = [["a"], "a/b"]          # unhashable value: reported, no crash
        self.assertTrue(up.validate(reg))
        self.assertTrue(up.check_vendored(reg, ROOT, []))            # a/b is stale

    def test_gnu_text_needs_explicit_choice_in_entry(self):
        gpl2 = "GNU GENERAL PUBLIC LICENSE\n   Version 2, June 1991\n"
        self.assertEqual(up.licence_text_ids(gpl2), [frozenset({"GPL-2.0-only", "GPL-2.0-or-later"})])
        root, files = self._tree({"fw/components/lib/COPYING": gpl2})
        reg = self._registry()
        reg["entries"][0]["license"]["spdx_detected"] = "GPL-2.0-or-later"
        self.assertEqual(up.check_vendored(reg, root, files), [])


class PatchedVendoredIsFork(unittest.TestCase):
    def test_patched_uac_host_is_a_fork_with_update_plan(self):
        src = (ROOT / "firmware/borg-node/components/usb_host_uac/uac_host.c").read_text(errors="replace")
        self.assertIn("BORG", src)                                # the vendored copy is modified
        e = next(x for x in up.load()["entries"] if x["id"] == "espressif-esp-usb-uac")
        self.assertEqual(e["integration"], "fork")
        self.assertIn("update plan", e["notes"].lower())
        self.assertTrue(up.may_integrate(e))

if __name__ == "__main__":
    unittest.main()
