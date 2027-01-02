# SPDX-FileCopyrightText: 2027 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Astro project of the public website (ADR-0020 step 4, #25): pinning, config and
layout rules, checked as text. Needs no Node: the build itself is not run here."""
import json
import pathlib
import re
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import build_site  # noqa: E402

AST = ROOT / "site" / "astro"


def version_tuple(v):
    return tuple(int(x) for x in v.split("."))


class Pinning(unittest.TestCase):
    def setUp(self):
        self.pkg = json.loads((AST / "package.json").read_text(encoding="utf-8"))
        self.lock = json.loads((AST / "package-lock.json").read_text(encoding="utf-8"))

    def test_only_astro_exact(self):
        self.assertEqual(self.pkg["dependencies"], {"astro": "7.5.5"})
        self.assertNotIn("devDependencies", self.pkg)
        self.assertNotIn("scripts", self.pkg)             # nothing runs on install or build by name
        self.assertIs(self.pkg["private"], True)

    def test_lockfile_matches(self):
        self.assertEqual(self.lock["lockfileVersion"], 3)
        root = self.lock["packages"][""]
        self.assertEqual(root["dependencies"], {"astro": "7.5.5"})
        astro = self.lock["packages"]["node_modules/astro"]
        self.assertEqual((astro["version"], astro["license"]), ("7.5.5", "MIT"))
        for name, p in self.lock["packages"].items():
            if name:
                with self.subTest(name):
                    self.assertTrue(p.get("resolved", "").startswith("https://registry.npmjs.org/"))
                    self.assertTrue(p.get("integrity", "").startswith("sha512-"))
                    self.assertTrue(p.get("license"))          # the licence check of step 5 needs it

    def test_node_pin_satisfies_astro(self):
        pin = (AST / ".node-version").read_text(encoding="ascii").strip()
        self.assertRegex(pin, r"^\d+\.\d+\.\d+$")
        need = self.lock["packages"]["node_modules/astro"]["engines"]["node"]
        m = re.fullmatch(r">=(\d+\.\d+\.\d+)", need)
        self.assertIsNotNone(m, need)
        self.assertGreaterEqual(version_tuple(pin), version_tuple(m.group(1)))
        self.assertEqual(self.pkg["engines"]["node"], need)

    def test_build_output_not_committed(self):
        ignored = (AST / ".gitignore").read_text(encoding="utf-8").split()
        for d in ("node_modules/", "dist/", ".astro/", ".npm/"):
            self.assertIn(d, ignored)


class Config(unittest.TestCase):
    def test_static_no_integrations(self):
        cfg = (AST / "astro.config.mjs").read_text(encoding="utf-8")
        for need in ('output: "static"', "integrations: []", 'inlineStylesheets: "never"',
                     "compressHTML: false", "prefetch: false", "devToolbar: { enabled: false }",
                     'format: "file"'):
            self.assertIn(need, cfg)
        for bad in ("adapter", "server:", "vite:", "markdown:", "image:"):
            self.assertNotIn(bad, cfg)

    def test_no_client_code(self):
        for f in sorted((AST / "src").rglob("*")):
            if f.is_file():
                with self.subTest(f.name):
                    text = f.read_text(encoding="utf-8")
                    self.assertNotRegex(text, r"<script|client:|transition:|is:inline|define:vars")
                    self.assertNotRegex(text, r"\bfetch\(|https?://(?!github\.com/dh0kp|creativecommons\.org)")
        public = sorted(p.relative_to(AST / "public").as_posix() for p in (AST / "public").rglob("*") if p.is_file())
        self.assertEqual(public, ["style.css"])

    def test_reads_only_the_stage(self):
        page = (AST / "src" / "pages" / "[...path].astro").read_text(encoding="utf-8")
        self.assertIn("process.env.BORG_STAGE", page)
        self.assertIn('data.version !== 1', page)
        self.assertIn("fragment_sha256", page)              # a changed fragment fails the build
        self.assertNotRegex(page, r"manifest\.json|\.\./\.\./")


class Layout(unittest.TestCase):
    def test_stylesheet_is_the_python_one(self):
        self.assertEqual((AST / "public" / "style.css").read_text(encoding="utf-8"), build_site.CSS)

    def test_layout_uses_the_python_texts(self):
        lay = (AST / "src" / "layouts" / "Page.astro").read_text(encoding="utf-8")
        for const in ("SITE_NAME", "TAGLINE", "MOTTO", "REPO_URL", "CC_BY_SA_URL"):
            self.assertIn(f'const {const} = {json.dumps(getattr(build_site, const))};', lay)
        self.assertIn("content=\\\"default-src 'none'; style-src 'self'\\\"", lay)
        self.assertIn('<html lang="en">', lay)


class CiJob(unittest.TestCase):
    """ADR-0020 step 6: the CI job builds with the pinned image, without scripts and without network."""

    def setUp(self):
        self.ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        self.job = self.ci.split("\n  site-astro:\n", 1)[1]

    def test_image_pinned_by_digest_and_same_as_the_docs(self):
        pages = (ROOT / ".github" / "workflows" / "pages.yml").read_text(encoding="utf-8")
        imgs = set(re.findall(r"node@sha256:[0-9a-f]{64}", self.ci + pages))
        self.assertEqual(len(imgs), 1)                           # CI and deploy build with one image
        site = (ROOT / "docs" / "SITE.md").read_text(encoding="utf-8")
        self.assertIn(next(iter(imgs)), site)

    def test_no_scripts_no_network_for_the_build(self):
        self.assertIn("npm ci --ignore-scripts", self.job)
        build = self.job.split("Astro build without network", 1)[1].split("- name:", 1)[0]
        self.assertIn("--network=none", build)
        self.assertIn("ASTRO_TELEMETRY_DISABLED=1", build)
        self.assertIn("/stage:ro", build)

    def test_check_and_compare_after_the_build(self):
        order = [self.job.index(x) for x in ("--stage", "npm ci", "astro build", "--check site/astro/dist",
                                              "diff -r")]
        self.assertEqual(order, sorted(order))

    def test_no_deploy_no_write_permission(self):
        self.assertNotIn("deploy", self.job.lower().replace("no deploy", ""))
        self.assertNotIn("write", self.ci)


if __name__ == "__main__":
    unittest.main()
