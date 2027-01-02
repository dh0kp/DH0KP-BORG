# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Static site build (#25): manifest, Markdown converter, release rule, gate, links,
offline link and accessibility checks, no controls on the public site.

The private addresses and the tailnet host name used in the negative tests are
assembled at run time, so that this file itself passes the public gate.
"""
import contextlib
import hashlib
import io
import json
import os
import pathlib
import socket
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import build_site as B  # noqa: E402


def md(text, link_fn=None):
    return B.Converter(link_fn).convert(text)


class Repo:
    """A temporary repository root with a manifest and Markdown sources."""

    def __init__(self, files, pages):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name) / "repo"
        for rel, text in files.items():
            p = self.root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8")
        for entry in pages:  # release the approved test pages with their real hash
            if isinstance(entry, dict) and entry.get("sha256") == PLACEHOLDER and entry["source"] in files:
                entry["sha256"] = sha(files[entry["source"]])
        self.write_manifest({"version": 1, "pages": pages})
        self.out = pathlib.Path(self.tmp.name) / "out"

    def write_manifest(self, doc):
        p = self.root / B.MANIFEST
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(doc), encoding="utf-8")

    def build(self, include_pending=False):
        err = io.StringIO()
        code = B.build(self.root, self.out, include_pending, stream=err)
        return code, err.getvalue()

    def read(self, rel):
        return (self.out / rel).read_text(encoding="utf-8")

    def cleanup(self):
        self.tmp.cleanup()


PLACEHOLDER = "0" * 64


def sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def page(source, title="T", release="approved"):
    """An entry; an approved one carries a release record (Repo fills in the real hash)."""
    entry = {"source": source, "title": title, "release": release}
    if release == "approved":
        entry.update(sha256=PLACEHOLDER, approved_on="2026-12-31", approved_by="operator")
    return entry


class ManifestTest(unittest.TestCase):
    def setUp(self):
        self.repo = Repo({"README.md": "# Home\n", "docs/A.md": "# A\n"}, [page("README.md")])
        self.addCleanup(self.repo.cleanup)

    def check(self, doc):
        return B.validate_manifest(doc, self.repo.root)

    def assertInvalid(self, doc, needle):
        with self.assertRaises(B.BuildError) as ctx:
            self.check(doc)
        self.assertIn(needle, str(ctx.exception))

    def test_valid(self):
        pages = self.check({"version": 1, "pages": [page("README.md"), page("docs/A.md", release="pending")]})
        self.assertEqual([p["source"] for p in pages], ["README.md", "docs/A.md"])

    def test_top_level(self):
        self.assertInvalid([], "version")
        self.assertInvalid({"version": 2, "pages": [page("README.md")]}, "version")
        self.assertInvalid({"version": 1, "pages": [page("README.md")], "extra": 1}, "version")
        self.assertInvalid({"version": 1, "pages": []}, "non-empty")

    def test_entry_keys(self):
        self.assertInvalid({"version": 1, "pages": ["README.md"]}, "not an object")
        self.assertInvalid({"version": 1, "pages": [{"source": "README.md", "title": "T"}]}, "keys must be")
        extra = dict(page("README.md"), output="x.html")
        self.assertInvalid({"version": 1, "pages": [extra]}, "keys must be")

    def test_release_values(self):
        for bad in ("released", "", None, True, "APPROVED"):
            self.assertInvalid({"version": 1, "pages": [page("README.md", release=bad)]}, "release must be")

    def test_approved_needs_release_record(self):
        for key in ("sha256", "approved_on", "approved_by"):
            with self.subTest(missing=key):
                entry = page("README.md")
                del entry[key]
                self.assertInvalid({"version": 1, "pages": [entry]}, "for an approved entry")
        bare = {"source": "README.md", "title": "T", "release": "approved"}
        self.assertInvalid({"version": 1, "pages": [bare]}, "for an approved entry")

    def test_pending_has_no_release_record(self):
        entry = dict(page("README.md"), release="pending")
        self.assertInvalid({"version": 1, "pages": [entry]}, "for a pending entry")

    def test_release_record_values(self):
        for key, bad, needle in (
                ("sha256", "abc", "sha256"), ("sha256", "A" * 64, "sha256"), ("sha256", None, "sha256"),
                ("sha256", "0" * 63 + "g", "sha256"),
                ("approved_on", "31.12.2026", "approved_on"), ("approved_on", "2026-02-30", "approved_on"),
                ("approved_on", "2026-12-31T10:00", "approved_on"), ("approved_on", 20261231, "approved_on"),
                ("approved_by", "", "approved_by"), ("approved_by", " ", "approved_by"),
                ("approved_by", "a\nb", "approved_by"), ("approved_by", "x" * 81, "approved_by"),
                ("approved_by", None, "approved_by")):
            with self.subTest(key=key, value=bad):
                entry = dict(page("README.md"), **{key: bad})
                self.assertInvalid({"version": 1, "pages": [entry]}, needle)

    def test_missing_release_record_build_exit_2(self):
        bare = {"source": "README.md", "title": "T", "release": "approved"}
        self.repo.write_manifest({"version": 1, "pages": [bare]})
        code, err = self.repo.build()
        self.assertEqual(code, 2)
        self.assertIn("approved entry", err)
        self.assertFalse(self.repo.out.exists())

    def test_source_paths(self):
        for bad in ("/etc/x.md", "../x.md", "docs/../README.md", "./README.md", "docs\\A.md",
                    "docs/A.txt", "", 5, "docs//A.md"):
            with self.subTest(source=bad):
                self.assertInvalid({"version": 1, "pages": [page(bad)]}, "source must be")

    def test_duplicate_and_missing(self):
        self.assertInvalid({"version": 1, "pages": [page("README.md"), page("README.md")]}, "duplicate")
        self.assertInvalid({"version": 1, "pages": [page("docs/GONE.md")]}, "source missing")

    def test_symlink_out_of_repo(self):
        outside = pathlib.Path(self.repo.tmp.name) / "outside.md"
        outside.write_text("# x\n", encoding="utf-8")
        os.symlink(outside, self.repo.root / "docs" / "L.md")
        self.assertInvalid({"version": 1, "pages": [page("docs/L.md")]}, "leaves the repository")

    def test_title(self):
        for bad in ("", "  ", "a\nb", "x" * 81, None):
            self.assertInvalid({"version": 1, "pages": [page("README.md", title=bad)]}, "title")

    def test_output_paths(self):
        self.assertEqual(B.output_path("README.md"), "index.html")
        self.assertEqual(B.output_path("docs/ROADMAP.md"), "docs/ROADMAP.html")
        self.assertEqual(B.output_path("hardware/README.md"), "hardware/index.html")

    def test_build_exit_2_and_no_output(self):
        self.repo.write_manifest({"version": 1, "pages": [page("docs/GONE.md")]})
        code, err = self.repo.build()
        self.assertEqual(code, 2)
        self.assertIn("source missing", err)
        self.assertFalse(self.repo.out.exists())
        (self.repo.root / B.MANIFEST).write_text("{not json", encoding="utf-8")
        self.assertEqual(self.repo.build()[0], 2)

    def test_repository_manifest(self):
        pages = B.load_manifest(ROOT)
        self.assertTrue(pages)
        for p in pages:
            # released by the operator on 2026-12-31 (#25); load_manifest has validated the record.
            # The hash is deliberately not compared here: a changed source must fail the final
            # build (exit 3), not every unrelated test run.
            self.assertIn(p["release"], ("pending", "approved"), p["source"])
            if p["release"] == "approved":
                self.assertRegex(p["sha256"], r"\A[0-9a-f]{64}\Z")
                # the operator, or the lane under the operator's mandate of 2026-12-31 (#25)
                self.assertIn(p["approved_by"], ("dh0kp (operator)", "lane (operator mandate 2026-12-31)"))


class ConverterTest(unittest.TestCase):
    def test_headings_and_ids(self):
        out = md("# Title\n\n## Sub section (#8)\n\n## Sub section (#8)\n")
        self.assertIn('<h1 id="title">Title</h1>', out)
        self.assertIn('<h2 id="sub-section-8">Sub section (#8)</h2>', out)
        self.assertIn('<h2 id="sub-section-8-1">', out)

    def test_paragraphs_join_lines(self):
        out = md("one\ntwo\n\nthree\n")
        self.assertIn("<p>one two</p>", out)
        self.assertIn("<p>three</p>", out)

    def test_emphasis_and_code(self):
        out = md("**bold** *it* `a*b*c` snake_case_name ~~old~~\n")
        self.assertIn("<strong>bold</strong>", out)
        self.assertIn("<em>it</em>", out)
        self.assertIn("<code>a*b*c</code>", out)
        self.assertIn("snake_case_name", out)
        self.assertIn("<del>old</del>", out)

    def test_lists(self):
        out = md("Intro:\n- a\n- b\n  - b1\n  - b2\n- c\n\n1. one\n2. two\n")
        self.assertIn("<p>Intro:</p>", out)
        self.assertIn("<ul><li>a</li><li>b<ul><li>b1</li><li>b2</li></ul></li><li>c</li></ul>", out)
        self.assertIn("<ol><li>one</li><li>two</li></ol>", out)

    def test_list_continuation(self):
        out = md("- first\n  continued\n- second\n")
        self.assertIn("<li>first continued</li>", out)

    def test_table(self):
        out = md("| A | B |\n|:--|--:|\n| `x|y` | 2 |\n| 3 |\n")
        self.assertIn('<th style="text-align:left">A</th>', out)
        self.assertIn('<td style="text-align:right">2</td>', out)
        self.assertIn("<td style=\"text-align:left\"><code>x|y</code></td>", out)
        self.assertIn('<td style="text-align:right"></td>', out)  # short row padded

    def test_fenced_code(self):
        out = md("```python\nif a < b and c > d:\n    print('&')\n```\n")
        self.assertIn('<pre><code class="language-python">if a &lt; b and c &gt; d:\n    print(&#x27;&amp;&#x27;)</code></pre>', out)

    def test_hr_and_blockquote(self):
        out = md("---\n\n> quoted **text**\n")
        self.assertIn("<hr>", out)
        self.assertIn("<blockquote><p>quoted <strong>text</strong></p>\n</blockquote>", out)

    def test_raw_html_is_escaped(self):
        out = md('<script>alert(1)</script>\n\n# <b onclick="x">h</b>\n\n- <img src=x>\n')
        self.assertNotIn("<script", out)
        self.assertNotIn("<b ", out)
        self.assertNotIn("<img", out)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", out)
        self.assertIn("&lt;b onclick=&quot;x&quot;&gt;", out)

    def test_escaping_in_link_and_href(self):
        out = md('[<i>x</i>](https://example.org/?a="b"&c)\n', lambda url: url)
        self.assertIn('href="https://example.org/?a=&quot;b&quot;&amp;c"', out)
        self.assertIn("&lt;i&gt;x&lt;/i&gt;", out)
        self.assertNotIn("<i>", out)

    def test_html_comment_dropped(self):
        out = md("<!--\nSPDX-License-Identifier: CC-BY-SA-4.0\n-->\n# T\nkeep <!-- hidden --> this\n")
        self.assertNotIn("SPDX", out)
        self.assertNotIn("hidden", out)
        self.assertIn("<p>keep  this</p>", out)

    def test_comment_inside_code_kept(self):
        out = md("```\n<!-- shown -->\n```\n")
        self.assertIn("&lt;!-- shown --&gt;", out)

    def test_image_is_never_embedded(self):
        out = md("![a photo](img/x.jpg)\n", lambda url: url)
        self.assertNotIn("<img", out)
        self.assertIn("<p>a photo</p>", out)

    def test_backslash_escape(self):
        out = md(r"\*not em\* a \| b" + "\n")
        self.assertIn("<p>*not em* a | b</p>", out)

    def test_nul_removed(self):
        self.assertNotIn("\x00", md("a\x00b\n"))


class LinkTest(unittest.TestCase):
    BUILT = {"README.md": "index.html", "docs/A.md": "docs/A.html", "docs/radio/R.md": "docs/radio/R.html"}

    def test_rewrite(self):
        link = B.make_link_fn("docs/radio/R.md", self.BUILT)
        self.assertEqual(link("../A.md"), "../A.html")
        self.assertEqual(link("../A.md#part-2"), "../A.html#part-2")
        self.assertEqual(link("../../README.md"), "../../index.html")
        self.assertEqual(link("#local"), "#local")
        self.assertEqual(link("R.md"), "R.html")
        link = B.make_link_fn("README.md", self.BUILT)
        self.assertEqual(link("docs/A.md"), "docs/A.html")
        self.assertEqual(link("./docs/A.md"), "docs/A.html")

    def test_external_kept(self):
        link = B.make_link_fn("README.md", self.BUILT)
        self.assertEqual(link("https://example.org/x"), "https://example.org/x")

    def test_plain_text(self):
        link = B.make_link_fn("README.md", self.BUILT)
        for url in ("CONTRIBUTING.md", "hardware/README.md", "../../issues", "docs/B.md",
                    "javascript:alert(1)", "mailto:a@example.org", "data:text/html,x",
                    "//example.org/x", "ftp://example.org/", "", "docs/"):
            with self.subTest(url=url):
                self.assertIsNone(link(url))

    def test_rendered(self):
        link = B.make_link_fn("README.md", self.BUILT)
        out = md("[A](docs/A.md), [rules](CONTRIBUTING.md), [x](javascript:alert(1)), "
                 "[ext](https://example.org)\n", link)
        self.assertIn('<a href="docs/A.html">A</a>', out)
        self.assertIn(", rules, x, ", out)
        self.assertIn('<a href="https://example.org" rel="noopener noreferrer">ext</a>', out)
        self.assertNotIn("javascript", out)


class BuildTest(unittest.TestCase):
    FILES = {
        "README.md": "# Home\n\nSee [A](docs/A.md), [P](docs/P.md) and [other](CONTRIBUTING.md).\n",
        "docs/A.md": "# A\n\nBack [home](../README.md#home).\n",
        "docs/P.md": "# Pending\n\nnot released yet\n",
    }

    def make(self, pages=None, files=None):
        repo = Repo(files or self.FILES, pages or [
            page("README.md", "Home"), page("docs/A.md", "Page A"),
            page("docs/P.md", "Page P", release="pending")])
        self.addCleanup(repo.cleanup)
        return repo

    def test_pending_excluded(self):
        repo = self.make()
        code, err = repo.build()
        self.assertEqual(code, 0, err)
        self.assertTrue((repo.out / "index.html").is_file())
        self.assertTrue((repo.out / "docs/A.html").is_file())
        self.assertFalse((repo.out / "docs/P.html").exists())
        home = repo.read("index.html")
        self.assertNotIn("Page P", home)          # not in the navigation
        self.assertIn(", P and other.", home)  # the link to the pending page is plain text
        self.assertNotIn("P.html", home)
        self.assertNotIn(B.BANNER, home)
        self.assertNotIn("noindex", home)

    def test_links_rewritten(self):
        repo = self.make()
        self.assertEqual(repo.build()[0], 0)
        self.assertIn('<a href="docs/A.html">A</a>', repo.read("index.html"))
        a = repo.read("docs/A.html")
        self.assertIn('<a href="../index.html#home">home</a>', a)
        self.assertIn('href="../style.css"', a)
        self.assertIn('<a href="A.html" aria-current="page">Page A</a>', a)

    def test_page_frame(self):
        repo = self.make()
        self.assertEqual(repo.build()[0], 0)
        home = repo.read("index.html")
        self.assertIn('<meta name="viewport"', home)
        self.assertIn("<title>Home \u2014 DH0KP-BORG</title>", home)
        self.assertIn(B.MOTTO.replace("'", "&#x27;"), home)
        self.assertIn("CC-BY-SA-4.0", home)
        self.assertIn("GPL-3.0-or-later", home)
        css = repo.read(B.CSS_NAME)
        self.assertIn("prefers-color-scheme: dark", css)
        self.assertNotIn("http", css)  # no external assets

    def test_title_escaped(self):
        repo = self.make(pages=[page("README.md", "<b>Home</b> & co")])
        self.assertEqual(repo.build()[0], 0)
        home = repo.read("index.html")
        self.assertIn("&lt;b&gt;Home&lt;/b&gt; &amp; co", home)
        self.assertNotIn("<b>Home", home)

    def test_preview_banner(self):
        repo = self.make()
        code, err = repo.build(include_pending=True)
        self.assertEqual(code, 0, err)
        self.assertIn("PREVIEW", err)
        for rel in ("index.html", "docs/A.html", "docs/P.html"):
            text = repo.read(rel)
            self.assertIn(f'<div class="preview-banner" role="note">{B.BANNER}</div>', text)
            self.assertIn('<meta name="robots" content="noindex">', text)
        self.assertIn('<a href="docs/P.html">P</a>', repo.read("index.html"))

    def test_no_approved_page_builds_nothing(self):
        repo = self.make(pages=[page("README.md", release="pending")])
        code, err = repo.build()
        self.assertEqual(code, 0)
        self.assertIn("no approved page", err)
        self.assertFalse(repo.out.exists())

    def test_planted_private_address_fails_closed(self):
        addr = ".".join(["192", "168", "7", "23"])
        files = dict(self.FILES)
        files["docs/A.md"] = f"# A\n\nThe node sits at {addr}.\n"
        repo = self.make(files=files)
        code, err = repo.build()
        self.assertEqual(code, 1)
        self.assertIn("private-ipv4", err)
        self.assertIn("output deleted", err)
        self.assertNotIn(addr, err)  # findings are masked
        self.assertFalse(repo.out.exists())
        self.assertEqual(sorted(p.name for p in repo.out.parent.iterdir()), ["repo"])  # no staging left

    def test_failed_build_removes_earlier_output(self):
        repo = self.make()
        self.assertEqual(repo.build()[0], 0)
        addr = ".".join(["10", "1", "2", "3"])
        text = f"`{addr}`\n"
        (repo.root / "docs/A.md").write_text(text, encoding="utf-8")
        doc = json.loads((repo.root / B.MANIFEST).read_text(encoding="utf-8"))
        doc["pages"][1]["sha256"] = sha(text)  # released again, so the gate decides
        repo.write_manifest(doc)
        self.assertEqual(repo.build()[0], 1)
        self.assertFalse(repo.out.exists())

    def test_quoted_secret_in_source_fails(self):
        # Escaping turns quotes into &quot;; the raw source is gated too.
        value = "".join(["hunt", "er2", "-syn", "thetic"])
        files = dict(self.FILES)
        files["docs/A.md"] = f'```\npassword = "{value}"\n```\n'
        repo = self.make(files=files)
        code, err = repo.build()
        self.assertEqual(code, 1)
        self.assertIn("docs/A.md:2: secret-assignment", err)
        self.assertFalse(repo.out.exists())

    def test_out_dir_protection(self):
        repo = self.make()
        repo.out.mkdir()
        keep = repo.out / "important.txt"
        keep.write_text("x", encoding="utf-8")
        code, err = repo.build()
        self.assertEqual(code, 2)
        self.assertIn("not empty", err)
        self.assertTrue(keep.is_file())

    def test_rebuild_replaces_earlier_build(self):
        repo = self.make()
        self.assertEqual(repo.build(include_pending=True)[0], 0)
        self.assertTrue((repo.out / "docs/P.html").exists())
        self.assertEqual(repo.build()[0], 0)
        self.assertFalse((repo.out / "docs/P.html").exists())
        self.assertTrue((repo.out / B.MARKER).is_file())

    def test_cli(self):
        repo = self.make()
        err = io.StringIO()
        old = sys.stderr
        sys.stderr = err
        try:
            code = B.main(["--root", str(repo.root), "--out", str(repo.out)])
        finally:
            sys.stderr = old
        self.assertEqual(code, 0, err.getvalue())
        self.assertTrue((repo.out / "index.html").is_file())


class ReleaseHashTest(unittest.TestCase):
    FILES = {"README.md": "# Home\n\nSee [A](docs/A.md).\n", "docs/A.md": "# A\n\nreleased text\n"}

    def make(self):
        repo = Repo(self.FILES, [page("README.md", "Home"), page("docs/A.md", "Page A")])
        self.addCleanup(repo.cleanup)
        return repo

    def test_matching_hash_builds(self):
        repo = self.make()
        code, err = repo.build()
        self.assertEqual(code, 0, err)
        self.assertIn("released text", repo.read("docs/A.html"))
        self.assertNotIn(B.CHANGED_NOTE, repo.read("docs/A.html"))

    def test_changed_source_fails_with_no_output(self):
        repo = self.make()
        self.assertEqual(repo.build()[0], 0)  # an earlier build exists
        (repo.root / "docs/A.md").write_text("# A\n\nedited after release\n", encoding="utf-8")
        code, err = repo.build()
        self.assertEqual(code, 3)
        self.assertIn("docs/A.md: source changed since release", err)
        self.assertIn("needs a new release", err)
        self.assertNotIn("README.md:", err)  # the unchanged page is not named
        self.assertFalse(repo.out.exists())
        self.assertEqual(sorted(p.name for p in repo.out.parent.iterdir()), ["repo"])  # no staging left

    def test_byte_change_counts(self):
        repo = self.make()
        (repo.root / "docs/A.md").write_bytes(self.FILES["docs/A.md"].encode("utf-8").replace(b"\n", b"\r\n"))
        self.assertEqual(repo.build()[0], 3)

    def test_pending_page_unaffected(self):
        repo = Repo(self.FILES, [page("README.md", "Home"), page("docs/A.md", "Page A", release="pending")])
        self.addCleanup(repo.cleanup)
        (repo.root / "docs/A.md").write_text("# A\n\nedited\n", encoding="utf-8")
        self.assertEqual(repo.build()[0], 0)
        self.assertEqual(repo.build(include_pending=True)[0], 0)
        self.assertNotIn(B.CHANGED_NOTE, repo.read("docs/A.html"))

    def test_preview_notes_changed_page(self):
        repo = self.make()
        (repo.root / "docs/A.md").write_text("# A\n\nedited after release\n", encoding="utf-8")
        code, err = repo.build(include_pending=True)
        self.assertEqual(code, 0, err)
        self.assertIn("docs/A.md: source changed since release", err)
        a = repo.read("docs/A.html")
        self.assertIn(f'<div class="preview-banner" role="note">{B.BANNER}</div>', a)
        self.assertIn(f'<div class="preview-banner" role="note">{B.CHANGED_NOTE}</div>', a)
        self.assertIn("edited after release", a)
        self.assertNotIn(B.CHANGED_NOTE, repo.read("index.html"))

    def run_main(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = B.main(argv)
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue(), err.getvalue()

    def test_hash_prints_sha256_and_edits_nothing(self):
        repo = self.make()
        manifest = repo.root / B.MANIFEST
        before = manifest.read_bytes()
        code, out, err = self.run_main(["--root", str(repo.root), "--hash", "docs/A.md"])
        self.assertEqual(code, 0, err)
        self.assertEqual(out, f"{sha(self.FILES['docs/A.md'])}  docs/A.md\n")
        self.assertEqual(manifest.read_bytes(), before)
        self.assertFalse(repo.out.exists())

    def test_hash_matches_what_build_checks(self):
        repo = self.make()
        (repo.root / "docs/A.md").write_text("# A\n\nnew text\n", encoding="utf-8")
        self.assertEqual(repo.build()[0], 3)
        digest = B.source_hash(repo.root, "docs/A.md")
        doc = json.loads((repo.root / B.MANIFEST).read_text(encoding="utf-8"))
        doc["pages"][1]["sha256"] = digest
        repo.write_manifest(doc)
        self.assertEqual(repo.build()[0], 0)

    def test_hash_refuses_unlisted_or_unsafe(self):
        repo = self.make()
        (repo.root / "NOTES.md").write_text("x\n", encoding="utf-8")
        for bad in ("NOTES.md", "../repo/README.md", "/etc/hostname", "docs/GONE.md"):
            with self.subTest(source=bad):
                code, out, err = self.run_main(["--root", str(repo.root), "--hash", bad])
                self.assertEqual(code, 2)
                self.assertEqual(out, "")

    def test_hash_and_out_exclusive(self):
        repo = self.make()
        code, _out, _err = self.run_main(["--root", str(repo.root), "--hash", "README.md", "--out", str(repo.out)])
        self.assertEqual(code, 2)
        self.assertFalse(repo.out.exists())

    def test_hash_of_repository_source(self):
        p = B.load_manifest(ROOT)[0]
        self.assertEqual(B.source_hash(ROOT, p["source"]),
                         hashlib.sha256((ROOT / p["source"]).read_bytes()).hexdigest())


def frame(body, title="T", lang="en", head_extra=""):
    """A minimal page in the shape render_page produces."""
    lang_attr = f' lang="{lang}"' if lang is not None else ""
    return (f"<!doctype html>\n<html{lang_attr}>\n<head>\n<title>{title}</title>\n{head_extra}</head>\n"
            f"<body>\n<main>\n{body}\n</main>\n</body>\n</html>\n")


class CheckSiteTest(unittest.TestCase):
    """check_site on hand-written output trees: offline, nothing is fetched."""

    def site(self, files):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = pathlib.Path(tmp.name)
        for rel, text in files.items():
            p = root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8")
        return root

    def problems(self, body, **kw):
        files = {"index.html": frame(body, **kw), "style.css": "",
                 "docs/A.html": frame('<h1 id="a">A</h1>\n<h2 id="part-2">P</h2>')}
        return B.check_site(self.site(files))

    def assertProblem(self, body, needle, **kw):
        found = self.problems(body, **kw)
        self.assertTrue(any(needle in p for p in found), found)

    def test_clean_page_passes(self):
        body = ('<h1 id="t">T</h1>\n<h2 id="s">S</h2>\n<h3 id="u">U</h3>\n<h2 id="v">V</h2>\n'
                '<p><a href="#s">s</a> <a href="docs/A.html">A</a> <a href="docs/A.html#part-2">P</a> '
                '<a href="index.html#t">top</a> <a href="https://example.org/x">ext</a></p>\n'
                '<table><thead><tr><th>A</th><th></th></tr></thead><tbody><tr><td>1</td><td>2</td></tr></tbody></table>')
        self.assertEqual(self.problems(body, head_extra='<link rel="stylesheet" href="style.css">\n'), [])

    def test_internal_links(self):
        for href, needle in (("docs/B.html", "not generated"), ("docs/A.md", "not generated"),
                             ("#nope", "no matching id"), ("docs/A.html#nope", "no matching id"),
                             ("style.css#x", "not a page"), ("../x.html", "leaves the site"),
                             ("docs/../../x.html", "leaves the site"), ("docs/A.html?x=1", "query"),
                             ("docs/", "not generated")):
            with self.subTest(href=href):
                self.assertProblem(f'<h1 id="t">T</h1><a href="{href}">x</a>', needle)

    def test_relative_to_page_directory(self):
        files = {"docs/A.html": frame('<h1 id="a">A</h1><a href="../index.html#t">h</a><a href="index.html">bad</a>'),
                 "index.html": frame('<h1 id="t">T</h1>')}
        found = B.check_site(self.site(files))
        self.assertEqual(len(found), 1, found)
        self.assertIn("docs/A.html:", found[0])
        self.assertIn("not generated: index.html", found[0])

    def test_link_stylesheet_must_exist(self):
        self.assertProblem('<h1 id="t">T</h1>', "not generated: gone.css",
                           head_extra='<link rel="stylesheet" href="gone.css">\n')

    def test_external_only_https(self):
        for href, needle in (("http://example.org/", "must be https: http:"),
                             ("HTTP://example.org/", "must be https: HTTP:"),
                             ("mailto:a@example.org", "must be https: mailto:"),
                             ("javascript:alert(1)", "must be https: javascript:"),
                             ("ftp://example.org/", "must be https: ftp:"),
                             ("//example.org/x", "protocol-relative"),
                             ("https:///path", "without a host")):
            with self.subTest(href=href):
                self.assertProblem(f'<h1 id="t">T</h1><a href="{href}">x</a>', needle)
        self.assertEqual(self.problems('<h1 id="t">T</h1><a href="HTTPS://example.org/">x</a>'), [])

    def test_external_links_are_never_fetched(self):
        with mock.patch.object(socket, "socket", side_effect=AssertionError("network used")), \
                mock.patch.object(socket, "create_connection", side_effect=AssertionError("network used")), \
                mock.patch.object(socket, "getaddrinfo", side_effect=AssertionError("network used")):
            self.assertEqual(self.problems('<h1 id="t">T</h1><a href="https://example.invalid/">x</a>'), [])

    def test_lang(self):
        self.assertProblem('<h1 id="t">T</h1>', "lang", lang=None)
        self.assertProblem('<h1 id="t">T</h1>', "lang", lang="")
        self.assertProblem('<h1 id="t">T</h1>', "lang", lang="en us")
        self.assertEqual(self.problems('<h1 id="t">T</h1>', lang="de-DE"), [])

    def test_title(self):
        self.assertProblem('<h1 id="t">T</h1>', "<title>", title="")
        self.assertProblem('<h1 id="t">T</h1>', "<title>", title="  ")

    def test_exactly_one_h1(self):
        self.assertProblem('<h2 id="s">S</h2>', "exactly one <h1>, found 0")
        self.assertProblem('<h1 id="a">A</h1><h1 id="b">B</h1>', "exactly one <h1>, found 2")

    def test_skipped_heading_levels(self):
        self.assertProblem('<h1 id="t">T</h1><h2 id="s">S</h2><h4 id="u">U</h4>', "skipped: h2 to h4")
        self.assertProblem('<h1 id="t">T</h1><h3 id="u">U</h3>', "skipped: h1 to h3")
        self.assertProblem('<h2 id="s">S</h2><h1 id="t">T</h1>', "skipped: h- to h2")
        self.assertEqual(self.problems('<h1 id="t">T</h1><h2 id="a">A</h2><h3 id="b">B</h3>'
                                       '<h4 id="c">C</h4><h2 id="d">D</h2>'), [])

    def test_table_header_row(self):
        self.assertProblem('<h1 id="t">T</h1><table><tr><td>1</td></tr></table>', "table 1 has no header row")
        self.assertProblem('<h1 id="t">T</h1><table><thead><tr><td>1</td></tr></thead></table>', "no header row")
        self.assertProblem('<h1 id="t">T</h1><table><thead><tr><th> </th></tr></thead></table>', "no header row")
        self.assertProblem('<h1 id="t">T</h1><table><tbody><tr><th>A</th></tr></tbody></table>', "no header row")

    def test_link_text(self):
        self.assertProblem('<h1 id="t">T</h1><a href="#t"></a>', "link without text")
        self.assertProblem('<h1 id="t">T</h1><a href="#t">  <span> </span></a>', "link without text")
        self.assertEqual(self.problems('<h1 id="t">T</h1><a href="#t"><code>x</code></a>'), [])

    def test_duplicate_id(self):
        self.assertProblem('<h1 id="t">T</h1><h2 id="t">S</h2>', "duplicate id t")


class BuildCheckTest(unittest.TestCase):
    """The checks inside build(): exit 4, output removed, the same in a preview."""

    BASE = {"README.md": "# Home\n\nSee [A](docs/A.md).\n", "docs/A.md": "# A\n\n## Part 2\n\ntext\n"}

    def make(self, readme=None, a=None):
        files = dict(self.BASE)
        files.update({k: v for k, v in (("README.md", readme), ("docs/A.md", a)) if v is not None})
        repo = Repo(files, [page("README.md", "Home"), page("docs/A.md", "Page A")])
        self.addCleanup(repo.cleanup)
        return repo

    def assertFails(self, repo, needle, include_pending=False):
        code, err = repo.build(include_pending)
        self.assertEqual(code, 4, err)
        self.assertIn(needle, err)
        self.assertIn("link/accessibility finding(s); output deleted", err)
        self.assertFalse(repo.out.exists())
        self.assertEqual(sorted(p.name for p in repo.out.parent.iterdir()), ["repo"])  # no staging left

    def test_clean_build_passes(self):
        repo = self.make(readme="# Home\n\n[A](docs/A.md#part-2) [ext](https://example.org/)\n")
        code, err = repo.build()
        self.assertEqual(code, 0, err)

    def test_http_link_fails(self):
        repo = self.make(readme="# Home\n\n[old](http://example.org/)\n")
        self.assertFails(repo, "index.html:")
        self.assertFails(repo, "external link must be https: http:", include_pending=True)

    def test_converted_schemes_pass(self):
        # mailto: and other schemes become plain text in the converter, so nothing is left to check.
        repo = self.make(readme="# Home\n\n[m](mailto:a@example.org) [j](javascript:x)\n")
        self.assertEqual(repo.build()[0], 0)

    def test_broken_fragment_fails(self):
        repo = self.make(readme="# Home\n\nSee [A](docs/A.md#no-such-part).\n")
        self.assertFails(repo, "fragment has no matching id: docs/A.html#no-such-part")

    def test_local_fragment_fails(self):
        repo = self.make(a="# A\n\n[up](#nowhere)\n")
        self.assertFails(repo, "docs/A.html:")

    def test_skipped_heading_fails(self):
        repo = self.make(a="# A\n\n## B\n\n#### D\n")
        self.assertFails(repo, "docs/A.html: heading level skipped: h2 to h4")
        self.assertFails(repo, "heading level skipped", include_pending=True)

    def test_second_h1_fails(self):
        repo = self.make(a="# A\n\n# Again\n")
        self.assertFails(repo, "exactly one <h1>, found 2")

    def test_empty_link_text_fails(self):
        repo = self.make(readme="# Home\n\n[](docs/A.md)\n")
        self.assertFails(repo, "link without text")

    def test_failed_check_removes_earlier_output(self):
        repo = self.make()
        self.assertEqual(repo.build()[0], 0)
        text = "# A\n\n### deep\n"
        (repo.root / "docs/A.md").write_text(text, encoding="utf-8")
        doc = json.loads((repo.root / B.MANIFEST).read_text(encoding="utf-8"))
        doc["pages"][1]["sha256"] = sha(text)  # released again, so the check decides
        repo.write_manifest(doc)
        self.assertFails(repo, "h1 to h3")

    def test_gate_finding_wins_and_hides_check_messages(self):
        addr = ".".join(["192", "168", "7", "23"])
        repo = self.make(readme=f"# Home\n\n[x](http://{addr}/)\n")
        code, err = repo.build()
        self.assertEqual(code, 1)
        self.assertNotIn(addr, err)  # the check message would quote the href unmasked
        self.assertNotIn("check:", err)
        self.assertFalse(repo.out.exists())

    def test_cli_exit_4(self):
        repo = self.make(readme="# Home\n\n[old](http://example.org/)\n")
        with contextlib.redirect_stderr(io.StringIO()):
            code = B.main(["--root", str(repo.root), "--out", str(repo.out)])
        self.assertEqual(code, 4)
        self.assertFalse(repo.out.exists())


def _quad(*parts):
    return ".".join(str(x) for x in parts)


TAILNET_HOST = "example" + "." + "ts" + "." + "net"   # made up; assembled so the gate passes this file


class NoControlsTest(unittest.TestCase):
    """check_no_controls on hand-written output trees: one test per rule."""

    def site(self, files):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = pathlib.Path(tmp.name)
        for rel, data in files.items():
            p = root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            if isinstance(data, bytes):
                p.write_bytes(data)
            else:
                p.write_text(data, encoding="utf-8")
        return root

    def found(self, body, css=""):
        return B.check_no_controls(self.site({"index.html": frame(body), "style.css": css}))

    def assertRule(self, body, rule, css=""):
        found = self.found(body, css)
        self.assertTrue(any(p.endswith(": " + rule) for p in found), found)

    def assertClean(self, body, css=""):
        self.assertEqual(self.found(body, css), [])

    def test_clean_page(self):
        self.assertClean('<h1 id="t">T</h1><p><a href="docs/radio/x.html">x</a> '
                         '<a href="../radio/y.html">y</a> TX/RX and RX/TX, 145.500 MHz, '
                         'version 1.127.3, one = 1, <a href="https://example.org/docs/api/x">ext</a></p>')

    def test_script(self):
        for body in ("<script>x()</script>", "<ScRiPt src=a.js></ScRiPt>", "<SCRIPT/>",
                     "< script>", "&lt;script&gt;", "&#60;script&#62;", "%3Cscript%3E", "%253Cscript%253E"):
            with self.subTest(body=body):
                self.assertRule(body, "script")

    def test_event_handler(self):
        for body in ('<p onclick="x()">a</p>', '<img src=a.png OnError=x>', '<a href="#"onMouseOver = x>a</a>',
                     "<body\nonload=x>", "&lt;b onfocus=x&gt;"):
            with self.subTest(body=body):
                self.assertRule(body, "event-handler")

    def test_javascript_url(self):
        for body in ('<a href="javascript:x()">a</a>', '<a href="JavaScript:x">a</a>',
                     '<a href="java\tscript:x">a</a>', '<a href="javascript&#58;x">a</a>',
                     '<a href="&#106;avascript:x">a</a>', '<a href="javascript%3Ax">a</a>'):
            with self.subTest(body=body):
                self.assertRule(body, "javascript-url")

    def test_control_elements(self):
        for tag in ("form", "input", "button", "textarea", "select", "iframe", "object", "embed"):
            for body in (f"<{tag}>", f"<{tag.upper()} name=x>", f"</{tag.capitalize()}>", f"&lt;{tag}&gt;"):
                with self.subTest(body=body):
                    self.assertRule(body, "control-element")

    def test_control_element_names_need_a_boundary(self):
        self.assertClean("<p>formal input, a button and a selection</p><section>s</section>")

    def test_meta_refresh(self):
        for body in ('<meta http-equiv="refresh" content="0; url=x">', "<META HTTP-EQUIV=Refresh content=0>",
                     "<meta content=0 http-equiv='REFRESH'>", "&lt;meta http-equiv=&quot;refresh&quot;&gt;"):
            with self.subTest(body=body):
                self.assertRule(body, "meta-refresh")
        self.assertClean("<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'\">")

    def test_control_paths(self):
        for path in ("radio", "tx", "rx", "api"):
            for body in (f'<a href="/{path}/ident">a</a>', f'<a href="/{path.upper()}/x">a</a>',
                         f'<img src="/{path}/x.png" alt="x">', f'<img srcset="a.png 1x, /{path}/b.png 2x" alt="x">',
                         f'<a href="https://example.org/{path}/x">a</a>', f"<p>open /{path}/stop now</p>",
                         f'<a href="%2F{path}%2Fx">a</a>', f'<a href="&#47;{path}&#x2F;x">a</a>',
                         f'<a href="&sol;{path}&sol;">a</a>', f'<a href="%252F{path}%252F">a</a>',
                         f'<a href="/{path}?press=1">a</a>'):
                with self.subTest(body=body):
                    self.assertRule(body, "control-path")

    def test_control_path_in_css(self):
        self.assertRule("<p>x</p>", "control-path", css="a { background: url(/api/x.png); }")
        self.assertRule("<p>x</p>", "control-path", css="a { background: url('%2Ftx%2Fx'); }")

    def test_tailnet_host(self):
        for body in (f'<a href="https://{TAILNET_HOST}/">a</a>', f"<p>{TAILNET_HOST.upper()}</p>",
                     "<p>example%2Ets%2Enet</p>", "<p>example&#46;ts&period;net</p>"):
            with self.subTest(body=body):
                self.assertRule(body, "tailnet-host")

    def test_localhost_and_loopback(self):
        for body in ('<a href="https://localhost/">a</a>', "<p>LocalHost:8080</p>", "<p>local%68ost</p>"):
            with self.subTest(body=body):
                self.assertRule(body, "localhost")
        for body in (f'<a href="https://{_quad(127, 0, 0, 1)}:8080/">a</a>', f"<p>{_quad(127, 0, 1)}</p>",
                     "<p>127&#46;0&#46;0&#46;1</p>", "<p>127%2E0%2E0%2E1</p>"):
            with self.subTest(body=body):
                self.assertRule(body, "loopback")

    def test_private_and_cgnat_addresses(self):
        for addr in (_quad(10, 1, 2, 3), _quad(172, 16, 0, 9), _quad(172, 31, 255, 1), _quad(192, 168, 7, 23)):
            for body in (f'<a href="https://{addr}/">a</a>', f"<p>{addr}</p>", f"<p>{addr.replace('.', '&#46;')}</p>"):
                with self.subTest(body=body):
                    self.assertRule(body, "private-address")
        for addr in (_quad(100, 64, 0, 1), _quad(100, 127, 255, 254)):
            for body in (f"<p>{addr}</p>", f"<p>{addr.replace('.', '%2E')}</p>"):
                with self.subTest(body=body):
                    self.assertRule(body, "cgnat-address")
        self.assertClean(f"<p>{_quad(172, 32, 0, 1)} {_quad(100, 128, 0, 1)} {_quad(192, 0, 2, 1)}</p>")

    def test_websocket(self):
        for body in ("<p>ws://example.org/x</p>", "<p>WSS://example.org/x</p>", "<p>ws%3A%2F%2Fexample.org</p>"):
            with self.subTest(body=body):
                self.assertRule(body, "websocket")

    def test_file_types(self):
        root = self.site({"index.html": frame("<p>x</p>"), "style.css": "", B.MARKER: "generated\n",
                          "img/a.png": b"\x89PNG", "img/b.JPG": b"\xff\xd8", "app.js": "x()", "logo.svg": "<svg/>",
                          "data.json": "{}", "README": "x", "docs/page.htm": "x"})
        found = B.check_no_controls(root)
        self.assertEqual(sorted(p.split(":")[0] for p in found),
                         ["README", "app.js", "data.json", "docs/page.htm", "logo.svg"], found)
        self.assertTrue(all("file type not allowed" in p for p in found))
        self.assertEqual(B.ALLOWED_SUFFIXES, (".html", ".css", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".avif"))

    def test_marker_only_at_root(self):
        found = B.check_no_controls(self.site({"docs/" + B.MARKER: "x"}))
        self.assertEqual(len(found), 1, found)

    def test_symlink_and_non_utf8(self):
        root = self.site({"index.html": frame("<p>x</p>"), "bad.html": b"\xff\xfe<p>"})
        (root / "link.html").symlink_to(root / "index.html")
        found = B.check_no_controls(root)
        self.assertIn("bad.html: not UTF-8", found)
        self.assertIn("link.html: symlink not allowed", found)

    def test_finding_names_rule_and_line_not_the_match(self):
        found = self.found(f'<p>a</p>\n<p><a href="https://{TAILNET_HOST}/api/x">a</a></p>')
        self.assertIn("index.html:9: tailnet-host", found)
        self.assertIn("index.html:9: control-path", found)
        self.assertFalse(any("example" in p for p in found), found)

    def test_decode_until_stable(self):
        self.assertEqual(B.decode_fully("%25252Fapi"), "/api")
        self.assertEqual(B.decode_fully("&amp;#47;tx&amp;sol;"), "/tx/")

    def test_rendered_page_and_preview_banner_pass(self):
        pages = [page("README.md", "Home"), page("docs/radio/x.md", "Radio page", "pending")]
        body = B.Converter().convert("# Radio\n\nText.\n")
        files = {"style.css": B.CSS, B.MARKER: "generated\n"}
        for p in pages:
            files[B.output_path(p["source"])] = B.render_page(p, body, pages, preview=True, changed=True)
        self.assertIn('class="preview-banner"', files["index.html"])
        self.assertIn(".preview-banner", B.CSS)
        self.assertEqual(B.check_no_controls(self.site(files)), [])
        final = {"style.css": B.CSS, "index.html": B.render_page(pages[0], body, pages[:1], preview=False)}
        self.assertEqual(B.check_no_controls(self.site(final)), [])


class BuildNoControlsTest(unittest.TestCase):
    """check_no_controls inside build(): exit 5, output removed, the same in a preview."""

    def make(self, readme):
        repo = Repo({"README.md": readme}, [page("README.md", "Home")])
        self.addCleanup(repo.cleanup)
        return repo

    def assertFails(self, repo, needle, include_pending=False):
        code, err = repo.build(include_pending)
        self.assertEqual(code, 5, err)
        self.assertIn(needle, err)
        self.assertIn("control/station network finding(s); output deleted", err)
        self.assertNotIn("check:", err)
        self.assertFalse(repo.out.exists())
        self.assertEqual(sorted(p.name for p in repo.out.parent.iterdir()), ["repo"])  # no staging left

    def test_control_path_link_fails(self):
        repo = self.make("# Home\n\n[tx](https://example.org/tx/stop)\n")
        self.assertFails(repo, "index.html:")
        self.assertFails(repo, "control-path", include_pending=True)

    def test_plain_text_path_fails(self):
        self.assertFails(self.make("# Home\n\nThe monitor serves `/radio/ident`.\n"), "control-path")

    def test_localhost_link_fails(self):
        # The converter keeps http links; the gate does not flag localhost, this check does.
        self.assertFails(self.make("# Home\n\n[m](http://localhost:8080/)\n"), "localhost")

    def test_escaped_markup_fails(self):
        self.assertFails(self.make("# Home\n\nRaw <script>x()</script> shows as text.\n"), "script")

    def test_failed_build_removes_earlier_output(self):
        repo = self.make("# Home\n\nok\n")
        self.assertEqual(repo.build()[0], 0)
        text = "# Home\n\nsee /api/v1\n"
        (repo.root / "README.md").write_text(text, encoding="utf-8")
        doc = json.loads((repo.root / B.MANIFEST).read_text(encoding="utf-8"))
        doc["pages"][0]["sha256"] = sha(text)
        repo.write_manifest(doc)
        self.assertFails(repo, "control-path")

    def test_gate_finding_wins(self):
        repo = self.make(f"# Home\n\n[x](https://{TAILNET_HOST}/api/)\n")
        code, err = repo.build()
        self.assertEqual(code, 1, err)
        self.assertNotIn("controls:", err)
        self.assertNotIn(TAILNET_HOST, err)

    def test_controls_before_link_check(self):
        # An http link (exit 4) to a control path: exit 5, and the href is not quoted.
        repo = self.make("# Home\n\n[x](http://example.org/api/x)\n")
        self.assertFails(repo, "control-path")

    def test_cli_exit_5(self):
        repo = self.make("# Home\n\n[x](https://example.org/rx/)\n")
        with contextlib.redirect_stderr(io.StringIO()):
            code = B.main(["--root", str(repo.root), "--out", str(repo.out)])
        self.assertEqual(code, 5)
        self.assertFalse(repo.out.exists())


def tree_hash(d):
    """sha256 over "path NUL sha256(bytes)" lines of every file in ``d``, sorted."""
    d = pathlib.Path(d)
    h = hashlib.sha256()
    for dirpath, dirs, names in os.walk(d):
        dirs.sort()
        for name in sorted(names):
            p = pathlib.Path(dirpath, name)
            h.update(f"{p.relative_to(d).as_posix()}\0{hashlib.sha256(p.read_bytes()).hexdigest()}\n".encode())
    return h.hexdigest()


def run(fn, *args, **kw):
    err = io.StringIO()
    code = fn(*args, stream=err, **kw)
    return code, err.getvalue()


class StageTest(unittest.TestCase):
    """--stage DIR (ADR-0020 step 3): fragments and pages.json, approved pages only."""
    FILES = {
        "README.md": "# Home\n\nSee [A](docs/A.md), [P](docs/P.md).\n\n<b>raw</b>\n",
        "docs/A.md": "# A\n\nBack [home](../README.md#home).\n",
        "docs/P.md": "# Pending\n\nnot released yet\n",
    }

    def make(self, files=None, pages=None):
        repo = Repo(files or self.FILES, pages or [
            page("README.md", "Home"), page("docs/A.md", "Page <A>"),
            page("docs/P.md", "Page P", release="pending")])
        self.addCleanup(repo.cleanup)
        repo.stage_dir = repo.out.parent / "stage"
        return repo

    def stage(self, repo):
        return run(B.stage, repo.root, repo.stage_dir)

    def test_format(self):
        repo = self.make()
        code, err = self.stage(repo)
        self.assertEqual(code, 0, err)
        self.assertIn("2 approved page(s) staged", err)
        st = repo.stage_dir
        files = sorted(p.relative_to(st).as_posix() for p in st.rglob("*") if p.is_file())
        self.assertEqual(files, [B.STAGE_MARKER, "fragments/docs/A.html", "fragments/index.html", "pages.json"])
        text = (st / "pages.json").read_text(encoding="utf-8")
        doc = json.loads(text)
        self.assertEqual(text, json.dumps(doc, indent=2, sort_keys=True, ensure_ascii=False) + "\n")  # stable form
        self.assertEqual(set(doc), {"version", "pages"})
        self.assertEqual(doc["version"], 1)
        manifest = json.loads((repo.root / B.MANIFEST).read_text(encoding="utf-8"))["pages"]
        for nav, (rec, entry) in enumerate(zip(doc["pages"], manifest[:2])):
            self.assertEqual(set(rec), {"path", "title", "nav", "source", "sha256", "approved_on",
                                        "approved_by", "fragment", "fragment_sha256"})
            self.assertEqual(rec["nav"], nav)
            self.assertEqual(rec["path"], B.output_path(entry["source"]))
            for key in ("title", "source", "sha256", "approved_on", "approved_by"):
                self.assertEqual(rec[key], entry[key])
            self.assertEqual(rec["fragment"], "fragments/" + rec["path"])
            frag = (st / rec["fragment"]).read_bytes()
            self.assertEqual(rec["fragment_sha256"], hashlib.sha256(frag).hexdigest())
            self.assertNotIn(b"<html", frag)   # a body fragment, not a page
        self.assertEqual(doc["pages"][1]["title"], "Page <A>")  # raw data; the layout escapes it
        home = (st / "fragments/index.html").read_text(encoding="utf-8")
        self.assertIn("&lt;b&gt;raw&lt;/b&gt;", home)          # escaped by the converter
        self.assertIn('<a href="docs/A.html">A</a>', home)
        self.assertNotIn("P.html", home)                        # pending page: plain text
        self.assertNotIn("Pending", text)

    def test_fragments_are_the_build_bodies(self):
        """The same code path: the --out pages are the staged fragments in today's layout."""
        repo = self.make()
        self.assertEqual(self.stage(repo)[0], 0)
        self.assertEqual(repo.build()[0], 0)
        doc = json.loads((repo.stage_dir / "pages.json").read_text(encoding="utf-8"))
        nav = [{"source": r["source"], "title": r["title"]} for r in sorted(doc["pages"], key=lambda r: r["nav"])]
        for rec in doc["pages"]:
            body = (repo.stage_dir / rec["fragment"]).read_text(encoding="utf-8")
            page_ = {"source": rec["source"], "title": rec["title"]}
            self.assertEqual(B.render_page(page_, body, nav, preview=False), repo.read(rec["path"]))

    def test_deterministic(self):
        repo = self.make()
        self.assertEqual(self.stage(repo)[0], 0)
        first = tree_hash(repo.stage_dir)
        self.assertEqual(self.stage(repo)[0], 0)  # an earlier stage is replaced
        self.assertEqual(tree_hash(repo.stage_dir), first)

    def test_changed_source_is_never_staged(self):
        repo = self.make()
        (repo.root / "docs/A.md").write_text("# A\n\nedited\n", encoding="utf-8")
        code, err = self.stage(repo)
        self.assertEqual(code, 3)
        self.assertIn("docs/A.md: source changed since release", err)
        self.assertIn("nothing staged", err)
        self.assertFalse(repo.stage_dir.exists())
        self.assertEqual(sorted(p.name for p in repo.stage_dir.parent.iterdir()), ["repo"])  # no temp left

    def test_only_pending_stages_nothing(self):
        repo = self.make(pages=[page("README.md", release="pending")])
        code, err = self.stage(repo)
        self.assertEqual(code, 0)
        self.assertIn("nothing staged", err)
        self.assertFalse(repo.stage_dir.exists())

    def test_stage_into_refuses_pending(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(B.BuildError):
                B.stage_into(tmp, [page("README.md", release="pending")], tmp)

    def test_gate_finding_exit_1(self):
        files = dict(self.FILES)
        addr = ".".join(["192", "168", "7", "23"])
        files["docs/A.md"] = f"# A\n\nat {addr}\n"
        repo = self.make(files=files)
        code, err = self.stage(repo)
        self.assertEqual(code, 1)
        self.assertNotIn(addr, err)
        self.assertFalse(repo.stage_dir.exists())

    def test_control_finding_exit_5(self):
        files = dict(self.FILES)
        files["docs/A.md"] = "# A\n\nsee [api](https://example.org/api/x)\n"
        repo = self.make(files=files)
        code, err = self.stage(repo)
        self.assertEqual(code, 5)
        self.assertIn("build_site: controls: docs/A.html:", err)
        self.assertFalse(repo.stage_dir.exists())

    def test_dir_protection(self):
        repo = self.make()
        repo.stage_dir.mkdir()
        keep = repo.stage_dir / "important.txt"
        keep.write_text("x", encoding="utf-8")
        code, err = self.stage(repo)
        self.assertEqual(code, 2)
        self.assertIn("--stage", err)
        self.assertTrue(keep.is_file())
        # A site build is not a stage and a stage is not a site build.
        self.assertEqual(repo.build()[0], 0)
        self.assertEqual(run(B.stage, repo.root, repo.out)[0], 2)
        keep.unlink()
        self.assertEqual(self.stage(repo)[0], 0)
        self.assertEqual(run(B.build, repo.root, repo.stage_dir)[0], 2)
        self.assertTrue((repo.stage_dir / "pages.json").is_file())

    def test_cli(self):
        repo = self.make()
        with contextlib.redirect_stderr(io.StringIO()):
            code = B.main(["--root", str(repo.root), "--stage", str(repo.stage_dir)])
        self.assertEqual(code, 0)
        self.assertTrue((repo.stage_dir / "pages.json").is_file())
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            B.main(["--root", str(repo.root), "--stage", str(repo.stage_dir), "--include-pending"])
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            B.main(["--stage", str(repo.stage_dir), "--out", str(repo.out)])


class CheckDirTest(unittest.TestCase):
    """--check DIR (ADR-0020 step 2): the output checks on an existing directory."""

    def setUp(self):
        self.repo = Repo(BuildTest.FILES, [page("README.md", "Home"), page("docs/A.md", "Page A")])
        self.addCleanup(self.repo.cleanup)
        self.assertEqual(self.repo.build()[0], 0)
        self.site = self.repo.out

    def check(self, dest=None):
        return run(B.check, dest or self.site)

    def test_clean_site_passes_and_is_untouched(self):
        before = tree_hash(self.site)
        code, err = self.check()
        self.assertEqual(code, 0, err)
        self.assertIn("checks passed", err)
        self.assertEqual(tree_hash(self.site), before)

    def test_without_marker(self):
        (self.site / B.MARKER).unlink()  # an Astro output has no build marker
        self.assertEqual(self.check()[0], 0)

    def test_missing_or_not_a_directory(self):
        self.assertEqual(self.check(self.site.parent / "nope")[0], 2)
        self.assertEqual(self.check(self.site / "index.html")[0], 2)
        link = self.site.parent / "link"
        link.symlink_to(self.site, target_is_directory=True)
        code, err = self.check(link)
        self.assertEqual(code, 2)
        self.assertIn("not a directory", err)

    def test_empty_directory_fails(self):
        empty = self.site.parent / "empty"
        empty.mkdir()
        code, err = self.check(empty)
        self.assertEqual(code, 4)
        self.assertIn("no .html page", err)

    def test_symlink_fails_before_anything_is_read(self):
        secret = self.site.parent / "outside.css"
        secret.write_text("a { b: c } /* " + ".".join(["10", "1", "2", "3"]) + " */\n", encoding="utf-8")
        (self.site / "x.css").symlink_to(secret)
        code, err = self.check()
        self.assertEqual(code, 5)
        self.assertIn("build_site: controls: x.css: symlink not allowed", err)
        self.assertNotIn(".".join(["10", "1", "2", "3"]), err)  # the target was not scanned
        self.assertNotIn("outside.css", err)
        (self.site / "x.css").unlink()
        (self.site / "sub").symlink_to(self.site.parent, target_is_directory=True)
        self.assertEqual(self.check()[0], 5)

    @unittest.skipUnless(hasattr(os, "mkfifo"), "needs mkfifo")
    def test_fifo_fails_without_blocking(self):
        os.mkfifo(self.site / "pipe.html")
        code, err = self.check()
        self.assertEqual(code, 5)
        self.assertIn("pipe.html: not a regular file", err)

    def test_unexpected_suffix_fails(self):
        for name in ("app.js", "data.json", "icon.svg", "README"):
            with self.subTest(name=name):
                (self.site / name).write_text("x\n", encoding="utf-8")
                code, err = self.check()
                self.assertEqual(code, 5)
                self.assertIn(f"{name}: file type not allowed", err)
                (self.site / name).unlink()

    def test_gate_finding_exit_1_and_dir_kept(self):
        addr = ".".join(["192", "168", "7", "23"])
        p = self.site / "docs/A.html"
        p.write_text(p.read_text(encoding="utf-8").replace("</main>", f'<a href="#x">{addr}</a></main>'),
                     encoding="utf-8")
        code, err = self.check()
        self.assertEqual(code, 1)
        self.assertNotIn(addr, err)
        self.assertNotIn("build_site: check:", err)  # later stages do not run
        self.assertIn("check failed", err)
        self.assertTrue(p.is_file())  # --check never deletes

    def test_control_finding_exit_5(self):
        p = self.site / "index.html"
        p.write_text(p.read_text(encoding="utf-8").replace("</main>", "<script></script></main>"), encoding="utf-8")
        code, err = self.check()
        self.assertEqual(code, 5)
        self.assertIn("index.html:", err)
        self.assertIn(": script", err)

    def test_link_finding_exit_4(self):
        p = self.site / "index.html"
        p.write_text(p.read_text(encoding="utf-8").replace("</main>", '<p><a href="gone.html">x</a></p></main>'),
                     encoding="utf-8")
        code, err = self.check()
        self.assertEqual(code, 4)
        self.assertIn("not generated: gone.html", err)

    def test_stage_dir_is_not_a_site(self):
        st = self.site.parent / "stage"
        self.assertEqual(run(B.stage, self.repo.root, st)[0], 0)
        self.assertEqual(self.check(st)[0], 5)

    def test_cli(self):
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(B.main(["--check", str(self.site)]), 0)
            self.assertEqual(B.main(["--check", str(self.site.parent / "nope")]), 2)
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            B.main(["--check", str(self.site), "--include-pending"])


class ByteIdentityTest(unittest.TestCase):
    """--out shares convert_pages with --stage (ADR-0020 step 3). The tree hashes
    were taken with tools/build_site.py before that refactor (main at f5c3058)."""
    FILES = {
        "README.md": ("<!-- SPDX -->\n# Home\n\nSee [A](docs/A.md#list), [P](docs/P.md), [sub](docs/sub/README.md)"
                      " and [x](CONTRIBUTING.md).\n\n| a | b |\n|:--|--:|\n| `x|y` | **b** |\n"),
        "docs/A.md": ("# A\n\n## List\n\n- one\n  - two\n1. three\n\n> quoted *text* <b>raw</b>\n\n```py\n"
                      "x = '<tag>'\n```\n\n---\n\nBack [home](../README.md#home) ~~old~~.\n"),
        "docs/sub/README.md": "# Sub & more\n\nUp [A](../A.md).\n",
        "docs/P.md": "# Pending\n\nnot released yet\n",
    }
    FIXTURE = {
        "approved": "de99fc41a0ff75d2f4a6b886f918bd3a03c8b492f7afe5a25f548b42d654a913",
        "preview": "97a9f4ce1329852c7f502aa357f079a96b8af2d9d95f9e7467a71386f073ba1e",
        "preview-changed": "5330b5c7f4da1a5fcfeffd2c9addae39cae69a5ba16f1b4cd8aae7f534d296c0",
    }
    # The repository build for exactly this manifest (its sha256 binds every source).
    REPO_MANIFEST = "0b45ac0c189521c2dba1662d2772c32205d2e24fa550a93b7fead6833527b20f"
    REPO = {
        "approved": "f5e1716db4638b1845d5ce08b7c0ca95eb5961044ac55df88e69fa18a627ba01",
        "preview": "ecdd8598b735f39384ab87f768f9195a1ddfa174a903921845fd64ef78c22aea",
    }

    def test_fixture_output_unchanged(self):
        repo = Repo(dict(self.FILES), [page("README.md", "Home"), page("docs/A.md", "Page <A> & co"),
                                       page("docs/sub/README.md", "Sub"), page("docs/P.md", "Page P", "pending")])
        self.addCleanup(repo.cleanup)
        for mode, pending in (("approved", False), ("preview", True)):
            code, err = repo.build(include_pending=pending)
            self.assertEqual(code, 0, err)
            self.assertEqual(tree_hash(repo.out), self.FIXTURE[mode], mode)
        (repo.root / "docs/A.md").write_text(self.FILES["docs/A.md"] + "changed\n", encoding="utf-8")
        self.assertEqual(repo.build(include_pending=True)[0], 0)
        self.assertEqual(tree_hash(repo.out), self.FIXTURE["preview-changed"])

    def test_repository_output_unchanged(self):
        digest = hashlib.sha256((ROOT / B.MANIFEST).read_bytes()).hexdigest()
        if digest != self.REPO_MANIFEST:
            self.skipTest("site/manifest.json changed since the refactor; the fixture test still binds the output")
        with tempfile.TemporaryDirectory() as tmp:
            for mode, pending in (("approved", False), ("preview", True)):
                out = pathlib.Path(tmp) / mode
                code, err = run(B.build, ROOT, out, pending)
                self.assertEqual(code, 0, err)
                self.assertEqual(tree_hash(out), self.REPO[mode], mode)


class RepositorySiteTest(unittest.TestCase):
    def test_preview_of_repository_passes_gate(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = pathlib.Path(tmp) / "site"
            err = io.StringIO()
            code = B.build(ROOT, out, include_pending=True, stream=err)
            self.assertEqual(code, 0, err.getvalue())
            for p in B.load_manifest(ROOT):
                self.assertTrue((out / B.output_path(p["source"])).is_file())
            self.assertEqual(B.check_site(out), [])  # links and accessibility subset of the real sources
            self.assertEqual(B.check_no_controls(out), [])  # no controls, no station network reference

    def test_only_the_pages_workflow_deploys(self):
        workflows = ROOT / ".github" / "workflows"
        for wf in workflows.glob("*.y*ml"):
            if wf.name == "pages.yml":
                continue
            text = wf.read_text(encoding="utf-8")
            self.assertNotIn("deploy-pages", text, wf.name)
            self.assertNotIn("upload-pages-artifact", text, wf.name)

    def test_pages_workflow_is_safe(self):
        """Operator release 2026-12-31 (#25): only released pages, never from a pull request."""
        text = (ROOT / ".github" / "workflows" / "pages.yml").read_text(encoding="utf-8")
        on = text[text.index("\non:"):text.index("\npermissions:")]
        self.assertNotIn("pull_request", on)                      # fork code never deploys
        self.assertIn("branches: [main]", on)
        self.assertIn('python3 -I tools/build_site.py --stage "$RUNNER_TEMP/stage"', text)   # ADR-0020 step 7
        self.assertIn("python3 -I tools/build_site.py --check site/astro/dist", text)
        self.assertIn("npm ci --ignore-scripts", text)
        self.assertIn("--network=none", text.split("Astro build without network", 1)[1].split("- name:", 1)[0])
        self.assertIn("path: site/astro/dist", text)
        order = [text.index(x) for x in ("tools/public_gate.py", "--stage", "  npm ci --ignore-scripts", "/astro build",
                                          "--check site/astro/dist", "diff -r", "upload-pages-artifact")]
        self.assertEqual(order, sorted(order))                    # checked and compared before upload
        self.assertNotIn("--include-pending", text)               # never publish a preview
        self.assertIn("python3 -I tools/public_gate.py", text)
        for line in text.splitlines():
            if "uses:" in line:                                   # actions pinned to a commit
                self.assertRegex(line.strip(), r"\A(- )?uses: [\w.-]+/[\w.-]+@[0-9a-f]{40} # v[\d.]+\Z")
        top = text[text.index("\npermissions:"):text.index("\nconcurrency:")]
        self.assertIn("contents: read", top)
        self.assertNotIn("write", top)                            # write only in the deploy job
        build = text[text.index("\n  build:"):text.index("\n  deploy:")]
        self.assertNotIn("permissions:", build)                   # build job: contents: read only
        self.assertNotIn("configure-pages", text)                 # needs pages rights; base_path unused


if __name__ == "__main__":
    unittest.main()
