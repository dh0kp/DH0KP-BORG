# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Static site build (#25): manifest, Markdown converter, release rule, gate, links.

The private address used in the negative test is assembled at run time, so
that this file itself passes the public gate.
"""
import io
import json
import os
import pathlib
import sys
import tempfile
import unittest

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


def page(source, title="T", release="approved"):
    return {"source": source, "title": title, "release": release}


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
            self.assertIn(p["release"], B.RELEASES)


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
        (repo.root / "docs/A.md").write_text(f"`{addr}`\n", encoding="utf-8")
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


class RepositorySiteTest(unittest.TestCase):
    def test_preview_of_repository_passes_gate(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = pathlib.Path(tmp) / "site"
            err = io.StringIO()
            code = B.build(ROOT, out, include_pending=True, stream=err)
            self.assertEqual(code, 0, err.getvalue())
            for p in B.load_manifest(ROOT):
                self.assertTrue((out / B.output_path(p["source"])).is_file())

    def test_no_deploy_workflow(self):
        workflows = ROOT / ".github" / "workflows"
        for wf in workflows.glob("*.y*ml"):
            text = wf.read_text(encoding="utf-8")
            self.assertNotIn("deploy-pages", text, wf.name)
            self.assertNotIn("upload-pages-artifact", text, wf.name)


if __name__ == "__main__":
    unittest.main()
