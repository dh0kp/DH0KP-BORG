#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Static site build from an explicit allowlist, fail closed (#25, docs/SITE.md).

    python3 tools/build_site.py --out DIR                    # approved pages only
    python3 tools/build_site.py --out DIR --include-pending  # local preview, bannered
    python3 tools/build_site.py --hash SOURCE                # sha256 for a release
    python3 tools/build_site.py --stage DIR                  # fragments + pages.json (ADR-0020)
    python3 tools/build_site.py --check DIR                  # output checks only, builds nothing

Builds only pages listed in ``site/manifest.json`` with ``"release": "approved"``.
An approved entry records the sha256 of the released source bytes; a source
that no longer matches is not built (exit 3) until it is released again.
Every source and every output file then goes through the public gate
(``borg.publicgate``); on any finding the output is deleted.
After the gate, every generated page is checked offline (``check_site``):
internal links and fragments must resolve, external links must be https and
are never fetched, plus a basic accessibility subset. Before that, every
output file is checked for control elements and for references to the
private station network (``check_no_controls``).
Exit 0: built. 1: gate findings, nothing left at DIR. 2: invalid manifest,
missing source or an unusable DIR. 3: an approved source changed since its
release, nothing left at DIR. 4: link or accessibility findings, nothing
left at DIR. 5: a control element or a station network reference, nothing
left at DIR. Publishes nothing, deploys nothing; ``--hash``
only prints and never edits the manifest.

``--stage DIR`` (ADR-0020) runs the same manifest, release and conversion
step as ``--out`` and writes the approved pages' escaped body fragments and
``pages.json`` instead of pages (exit 0, 1, 2, 3 or 5; docs/SITE.md).
``--check DIR`` builds nothing: it runs the gate, ``check_no_controls`` and
``check_site`` on an existing DIR and never changes it (exit 0, 1, 2 for a
missing DIR or a symlink, 4 or 5).
"""
import argparse
import datetime
import hashlib
import html
import ipaddress
import json
import os
import posixpath
import re
import shutil
import sys
import tempfile
import urllib.parse
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from borg import publicgate  # noqa: E402

MANIFEST = "site/manifest.json"
RELEASES = ("pending", "approved")
PAGE_KEYS = {"source", "title", "release"}
RELEASE_KEYS = {"sha256", "approved_on", "approved_by"}  # required with "approved"
MARKER = ".borg-site"
CSS_NAME = "style.css"
SITE_NAME = "DH0KP-BORG"
TAGLINE = "Open Radio Assimilation Project. Old hardware. New intelligence."
MOTTO = "Assimilate. Don't replace. / Mach flott den Schrott."
REPO_URL = "https://github.com/dh0kp/DH0KP-BORG"
CC_BY_SA_URL = "https://creativecommons.org/licenses/by-sa/4.0/"
BANNER = "PREVIEW \u2014 not released"
CHANGED_NOTE = "source changed since release \u2014 needs a new release"


class BuildError(Exception):
    """Invalid manifest, missing source or unusable output directory (exit 2)."""


class ReleaseError(Exception):
    """An approved source no longer matches its released sha256 (exit 3)."""


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


# ---------------------------------------------------------------- manifest

def load_manifest(root, rel=MANIFEST):
    """Return the list of page dicts. Raises BuildError with every problem found."""
    full = Path(root) / rel
    try:
        doc = json.loads(full.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise BuildError(f"{rel}: cannot read: {type(exc).__name__}")
    return validate_manifest(doc, root)


def validate_manifest(doc, root):
    if not isinstance(doc, dict) or set(doc) != {"version", "pages"} or doc.get("version") != 1:
        raise BuildError("manifest: need exactly the keys version (1) and pages")
    pages = doc["pages"]
    if not isinstance(pages, list) or not pages:
        raise BuildError("manifest: pages must be a non-empty list")
    problems, seen = [], set()
    root = Path(root).resolve()
    for i, p in enumerate(pages):
        where = f"page {i}"
        if not isinstance(p, dict):
            problems.append(f"{where}: not an object")
            continue
        keys = PAGE_KEYS | RELEASE_KEYS if p.get("release") == "approved" else PAGE_KEYS
        if set(p) != keys:
            kind = "an approved entry" if keys != PAGE_KEYS else "a pending entry"
            problems.append(f"{where}: keys must be exactly {', '.join(sorted(keys))} for {kind}")
            continue
        src, title, release = p["source"], p["title"], p["release"]
        if release == "approved":
            problems.extend(f"{where}: {msg}" for msg in _release_problems(p))
        if not isinstance(src, str) or not _safe_source(src):
            problems.append(f"{where}: source must be a relative .md path inside the repository")
        elif src in seen:
            problems.append(f"{where}: duplicate source {src}")
        else:
            seen.add(src)
            full = root / src
            if not full.is_file():
                problems.append(f"{where}: source missing: {src}")
            elif root not in full.resolve().parents:
                problems.append(f"{where}: source leaves the repository: {src}")
        if not isinstance(title, str) or not title.strip() or len(title) > 80 or any(c in title for c in "\r\n"):
            problems.append(f"{where}: title must be one line of 1..80 characters")
        if release not in RELEASES:
            problems.append(f"{where}: release must be one of {', '.join(RELEASES)}")
    outs = [output_path(p["source"]) for p in pages if isinstance(p, dict) and isinstance(p.get("source"), str)]
    if len(set(outs)) != len(outs) and not problems:
        problems.append("manifest: two sources map to the same output page")
    if problems:
        raise BuildError("manifest: " + "; ".join(problems))
    return pages


_HEX64 = re.compile(r"[0-9a-f]{64}")
_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


def _release_problems(p):
    """The release record of an approved entry: sha256, approved_on, approved_by."""
    out = []
    if not isinstance(p["sha256"], str) or not _HEX64.fullmatch(p["sha256"]):
        out.append("sha256 must be 64 lowercase hex digits (tools/build_site.py --hash SOURCE)")
    on = p["approved_on"]
    try:
        ok = isinstance(on, str) and bool(_ISO_DATE.fullmatch(on)) and bool(datetime.date.fromisoformat(on))
    except ValueError:
        ok = False
    if not ok:
        out.append("approved_on must be an ISO date YYYY-MM-DD")
    by = p["approved_by"]
    if not isinstance(by, str) or not by.strip() or len(by) > 80 or any(c in by for c in "\r\n"):
        out.append("approved_by must be one line of 1..80 characters")
    return out


def _safe_source(src):
    if not src or "\\" in src or src.startswith("/") or not src.endswith(".md"):
        return False
    parts = PurePosixPath(src).parts
    return all(part not in ("", ".", "..") for part in parts) and posixpath.normpath(src) == src


def output_path(source):
    """README.md -> index.html, docs/X.md -> docs/X.html (and */README.md -> */index.html)."""
    stem = source[:-3]
    if PurePosixPath(source).name == "README.md":
        stem = posixpath.join(posixpath.dirname(source), "index")
    return stem + ".html"


# ---------------------------------------------------------------- markdown

def slugify(text):
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text).lower()
    text = re.sub(r"[^\w\- ]", "", text)
    return re.sub(r"\s", "-", text.strip()) or "section"


class Converter:
    """Small Markdown subset to HTML. Every character from the source is escaped;
    raw HTML is shown as text, HTML comments are dropped."""

    def __init__(self, link_fn=None):
        # link_fn(url) -> href or None (None: render the link text without a link)
        self.link_fn = link_fn or (lambda url: None)
        self.ids = {}

    # ---- inline
    def inline(self, text):
        slots = []

        def keep(fragment):
            slots.append(fragment)
            return f"\x00{len(slots) - 1}\x00"

        out, i, n = [], 0, len(text)
        while i < n:
            c = text[i]
            if c == "\\" and i + 1 < n and text[i + 1] in "\\`*_[]()#+-.!|<>{}~":
                out.append(keep(html.escape(text[i + 1])))
                i += 2
                continue
            if c == "`":
                run = len(text[i:]) - len(text[i:].lstrip("`"))
                ticks = "`" * run
                end = text.find(ticks, i + run)
                if end != -1:
                    code = text[i + run:end].strip()
                    out.append(keep("<code>" + html.escape(code) + "</code>"))
                    i = end + run
                    continue
                out.append(ticks)
                i += run
                continue
            if c == "!" and text.startswith("![", i):
                m = self._link_at(text, i + 1)
                if m:
                    label, _url, end = m
                    out.append(keep(self.inline(label)))  # images are never embedded
                    i = end
                    continue
            if c == "[":
                m = self._link_at(text, i)
                if m:
                    label, url, end = m
                    inner = self.inline(label)
                    href = self.link_fn(url)
                    if href is None:
                        out.append(keep(inner))
                    elif href.startswith(("http://", "https://")):
                        out.append(keep(f'<a href="{html.escape(href)}" rel="noopener noreferrer">{inner}</a>'))
                    else:
                        out.append(keep(f'<a href="{html.escape(href)}">{inner}</a>'))
                    i = end
                    continue
            out.append(c)
            i += 1
        s = html.escape("".join(out), quote=True)
        s = re.sub(r"\*\*(?=\S)(.+?)(?<=\S)\*\*", r"<strong>\1</strong>", s)
        s = re.sub(r"(?<![\w])__(?=\S)(.+?)(?<=\S)__(?![\w])", r"<strong>\1</strong>", s)
        s = re.sub(r"(?<![\*\w])\*(?=[^\s*])(.+?)(?<=[^\s*])\*(?![\*\w])", r"<em>\1</em>", s)
        s = re.sub(r"(?<![\w])_(?=[^\s_])(.+?)(?<=[^\s_])_(?![\w])", r"<em>\1</em>", s)
        s = re.sub(r"~~(?=\S)(.+?)(?<=\S)~~", r"<del>\1</del>", s)
        while "\x00" in s:
            s = re.sub(r"\x00(\d+)\x00", lambda m: slots[int(m.group(1))], s)
        return s

    @staticmethod
    def _link_at(text, i):
        """At text[i] == '[': return (label, url, end) for [label](url), else None."""
        depth, j = 0, i
        while j < len(text):
            if text[j] == "\\":
                j += 2
                continue
            if text[j] == "[":
                depth += 1
            elif text[j] == "]":
                depth -= 1
                if depth == 0:
                    break
            j += 1
        else:
            return None
        if j + 1 >= len(text) or text[j + 1] != "(":
            return None
        k, depth = j + 2, 1
        while k < len(text):
            if text[k] == "(":
                depth += 1
            elif text[k] == ")":
                depth -= 1
                if depth == 0:
                    break
            k += 1
        else:
            return None
        url = text[j + 2:k].strip()
        url = url.split()[0] if url else ""
        return text[i + 1:j], url.strip("<>"), k + 1

    # ---- blocks
    def heading_id(self, inner):
        base = slugify(inner)
        count = self.ids.get(base, 0)
        self.ids[base] = count + 1
        return base if count == 0 else f"{base}-{count}"

    def convert(self, text):
        text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
        lines = _strip_comments(text.split("\n"))
        out, i = [], 0
        para = []

        def flush():
            if para:
                out.append("<p>" + self.inline(" ".join(s.strip() for s in para)) + "</p>")
                para.clear()

        while i < len(lines):
            line = lines[i]
            stripped = line.strip()
            fence = re.match(r"^\s*(`{3,}|~{3,})\s*([\w+.-]*)", line)
            if fence:
                flush()
                mark, lang = fence.group(1), fence.group(2)
                body, i = [], i + 1
                while i < len(lines) and not lines[i].strip().startswith(mark):
                    body.append(lines[i])
                    i += 1
                i += 1
                cls = f' class="language-{html.escape(lang)}"' if lang else ""
                out.append(f"<pre><code{cls}>" + html.escape("\n".join(body)) + "</code></pre>")
                continue
            if not stripped:
                flush()
                i += 1
                continue
            m = re.match(r"^(#{1,6})\s+(.*?)\s*#*\s*$", line)
            if m:
                flush()
                level, inner = len(m.group(1)), self.inline(m.group(2))
                out.append(f'<h{level} id="{self.heading_id(inner)}">{inner}</h{level}>')
                i += 1
                continue
            if re.match(r"^\s{0,3}([-*_])(\s*\1){2,}\s*$", line):
                flush()
                out.append("<hr>")
                i += 1
                continue
            if _is_table_start(lines, i):
                flush()
                i = self._table(lines, i, out)
                continue
            if _LIST.match(line):
                flush()
                i = self._list(lines, i, out)
                continue
            if stripped.startswith(">"):
                flush()
                quote = []
                while i < len(lines) and lines[i].strip().startswith(">"):
                    quote.append(re.sub(r"^\s*>\s?", "", lines[i]))
                    i += 1
                inner = Converter(self.link_fn)
                inner.ids = self.ids
                out.append("<blockquote>" + inner.convert("\n".join(quote)) + "</blockquote>")
                continue
            para.append(line)
            i += 1
        flush()
        return "\n".join(out) + "\n"

    def _table(self, lines, i, out):
        head = _cells(lines[i])
        aligns = [_align(c) for c in _cells(lines[i + 1])]
        i += 2
        rows = []
        while i < len(lines) and "|" in lines[i] and lines[i].strip():
            rows.append(_cells(lines[i]))
            i += 1

        def cell(tag, text, col):
            a = aligns[col] if col < len(aligns) else ""
            style = f' style="text-align:{a}"' if a else ""
            return f"<{tag}{style}>{self.inline(text)}</{tag}>"

        parts = ['<div class="table-wrap"><table>', "<thead><tr>"]
        parts += [cell("th", c, k) for k, c in enumerate(head)]
        parts.append("</tr></thead><tbody>")
        for r in rows:
            r = (r + [""] * len(head))[:len(head)]
            parts.append("<tr>" + "".join(cell("td", c, k) for k, c in enumerate(r)) + "</tr>")
        parts.append("</tbody></table></div>")
        out.append("".join(parts))
        return i

    def _list(self, lines, i, out):
        """Nested lists by indentation. Continuation lines join the current item."""
        items = []  # [indent, tag, [text, ...]]
        while i < len(lines):
            line = lines[i]
            m = _LIST.match(line)
            if m:
                tag = "ol" if m.group(2)[0].isdigit() else "ul"
                items.append([len(m.group(1).expandtabs(4)), tag, [m.group(3)]])
                i += 1
            elif not line.strip():
                if i + 1 < len(lines) and _LIST.match(lines[i + 1]):
                    i += 1  # a blank line between items keeps the list
                    continue
                break
            elif line.startswith((" ", "\t")) or not _block_start(line):
                items[-1][2].append(line.strip())
                i += 1
            else:
                break
        k = 0
        while k < len(items):
            html_, k = self._render_list(items, k)
            out.append(html_)
        return i

    def _render_list(self, items, k):
        indent, tag = items[k][0], items[k][1]
        parts = [f"<{tag}>"]
        while k < len(items) and items[k][0] == indent and items[k][1] == tag:
            parts.append("<li>" + self.inline(" ".join(items[k][2])))
            k += 1
            while k < len(items) and items[k][0] > indent:
                sub, k = self._render_list(items, k)
                parts.append(sub)
            parts.append("</li>")
        parts.append(f"</{tag}>")
        return "".join(parts), k


_LIST = re.compile(r"^(\s*)([-*+]|\d{1,9}[.)])\s+(.*)$")


def _block_start(line):
    s = line.strip()
    return s.startswith(("#", "```", "~~~", ">", "|")) or bool(_LIST.match(line))


def _strip_comments(lines):
    """Drop <!-- ... --> outside fenced code (the SPDX headers of the docs)."""
    out, in_fence, in_comment = [], None, False
    for line in lines:
        if in_comment:
            if "-->" in line:
                in_comment = False
                rest = line.split("-->", 1)[1]
                if rest.strip():
                    out.append(rest)
            continue
        fence = re.match(r"^\s*(`{3,}|~{3,})", line)
        if fence:
            if in_fence is None:
                in_fence = fence.group(1)
            elif line.strip().startswith(in_fence):
                in_fence = None
            out.append(line)
            continue
        if in_fence is None and "<!--" in line:
            before, after = line.split("<!--", 1)
            while "-->" in after:
                after = after.split("-->", 1)[1]
                if "<!--" in after:
                    before += after.split("<!--", 1)[0]
                    after = after.split("<!--", 1)[1]
                else:
                    before += after
                    after = None
                    break
            if after is not None:
                in_comment = True
            if before.strip():
                out.append(before)
            continue
        out.append(line)
    return out


def _cells(line):
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith("\\|"):
        s = s[:-1]
    cells, cur, in_code, k = [], [], False, 0
    while k < len(s):
        ch = s[k]
        if ch == "\\" and k + 1 < len(s) and s[k + 1] == "|":
            cur.append("\\|")
            k += 2
            continue
        if ch == "`":
            in_code = not in_code
        if ch == "|" and not in_code:
            cells.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
        k += 1
    cells.append("".join(cur).strip())
    return cells


_SEP = re.compile(r"^\s*\|?\s*:?-{1,}:?\s*(\|\s*:?-{1,}:?\s*)*\|?\s*$")


def _is_table_start(lines, i):
    return ("|" in lines[i] and i + 1 < len(lines) and "-" in lines[i + 1]
            and bool(_SEP.match(lines[i + 1])) and "|" in lines[i + 1])


def _align(sep):
    sep = sep.strip()
    if sep.startswith(":") and sep.endswith(":"):
        return "center"
    if sep.endswith(":"):
        return "right"
    if sep.startswith(":"):
        return "left"
    return ""


# ---------------------------------------------------------------- links

def make_link_fn(source, built):
    """Return url -> href for a page built from ``source``.

    ``built`` maps source path -> output path of every page in this build.
    External http(s) links stay; links to built pages are rewritten to their
    output page; everything else (other repo files, pages not in this build,
    other schemes) gives None and is rendered as plain text."""
    here = posixpath.dirname(output_path(source))

    def link(url):
        if not url:
            return None
        if url.startswith("#"):
            return url
        low = url.lower()
        if low.startswith(("http://", "https://")):
            return url
        if re.match(r"^[a-z][a-z0-9+.-]*:", low) or url.startswith("//"):
            return None  # mailto:, javascript:, data:, protocol-relative ...
        path, _, frag = url.partition("#")
        path = path.split("?", 1)[0]
        target = posixpath.normpath(posixpath.join(posixpath.dirname(source), path)) if path else source
        if target.startswith("../") or target == "..":
            return None
        if target not in built:
            return None
        href = posixpath.relpath(built[target], here or ".")
        return href + ("#" + frag if frag else "")

    return link


# ---------------------------------------------------------------- page

CSS = """\
/* SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors */
/* SPDX-License-Identifier: GPL-3.0-or-later */
:root {
  --bg: #fbfbf8; --fg: #1d1f21; --muted: #5a5f66; --line: #d8dbd2;
  --accent: #1f6f43; --code-bg: #eef0ea; --banner-bg: #ffe08a; --banner-fg: #3a2a00;
  color-scheme: light dark;
}
@media (prefers-color-scheme: dark) {
  :root {
    --bg: #15171a; --fg: #e4e6e2; --muted: #a1a7ad; --line: #33373c;
    --accent: #7bd3a0; --code-bg: #1f2226; --banner-bg: #7a5a00; --banner-fg: #fff4cc;
  }
}
* { box-sizing: border-box; }
html { -webkit-text-size-adjust: 100%; }
body {
  margin: 0; background: var(--bg); color: var(--fg);
  font: 1rem/1.6 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
}
a { color: var(--accent); }
a:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
.preview-banner {
  background: var(--banner-bg); color: var(--banner-fg); font-weight: 700;
  text-align: center; padding: .5rem 1rem; letter-spacing: .02em;
}
header, main, footer { max-width: 50rem; margin: 0 auto; padding: 0 1rem; }
header { border-bottom: 1px solid var(--line); padding-top: 1rem; padding-bottom: .5rem; }
.site-name { font-weight: 700; font-size: 1.1rem; color: var(--fg); text-decoration: none; }
nav ul { list-style: none; margin: .5rem 0 0; padding: 0; display: flex; flex-wrap: wrap; gap: .25rem 1rem; }
nav a { text-decoration: none; }
nav a[aria-current="page"] { font-weight: 700; text-decoration: underline; }
main { padding-top: 1rem; padding-bottom: 2rem; overflow-wrap: break-word; }
h1, h2, h3, h4 { line-height: 1.25; }
code { background: var(--code-bg); padding: .1em .3em; border-radius: 3px; font-size: .9em; }
pre { background: var(--code-bg); padding: .75rem; overflow-x: auto; border-radius: 4px; }
pre code { padding: 0; background: none; }
.table-wrap { overflow-x: auto; }
table { border-collapse: collapse; margin: 1rem 0; }
th, td { border: 1px solid var(--line); padding: .35rem .6rem; vertical-align: top; text-align: left; }
blockquote { margin: 1rem 0; padding-left: 1rem; border-left: 3px solid var(--line); color: var(--muted); }
footer { border-top: 1px solid var(--line); padding-top: 1rem; padding-bottom: 2rem; color: var(--muted); font-size: .9rem; }
"""


def render_page(page, body, nav_pages, preview, changed=False):
    out = output_path(page["source"])
    here = posixpath.dirname(out) or "."

    def rel(target):
        return html.escape(posixpath.relpath(target, here))

    nav = []
    for p in nav_pages:
        target = output_path(p["source"])
        cur = ' aria-current="page"' if target == out else ""
        nav.append(f'<li><a href="{rel(target)}"{cur}>{html.escape(p["title"])}</a></li>')
    banner = f'<div class="preview-banner" role="note">{html.escape(BANNER)}</div>\n' if preview else ""
    if preview and changed:
        banner += f'<div class="preview-banner" role="note">{html.escape(CHANGED_NOTE)}</div>\n'
    home = output_path(nav_pages[0]["source"])
    return (
        "<!doctype html>\n"
        '<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        "<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; style-src 'self'\">\n"
        '<meta name="referrer" content="no-referrer">\n'
        + ('<meta name="robots" content="noindex">\n' if preview else "")
        + f"<title>{html.escape(page['title'])} \u2014 {SITE_NAME}</title>\n"
        f'<link rel="stylesheet" href="{rel(CSS_NAME)}">\n</head>\n<body>\n'
        + banner
        + f'<header>\n<a class="site-name" href="{rel(home)}">{SITE_NAME}</a>\n'
        f'<nav aria-label="Pages"><ul>{"".join(nav)}</ul></nav>\n</header>\n'
        f"<main>\n{body}</main>\n"
        "<footer>\n"
        f"<p><strong>{SITE_NAME}</strong> \u2014 {html.escape(TAGLINE)}<br><em>{html.escape(MOTTO)}</em></p>\n"
        f'<p>Documentation \u00a9 2026 DH0KP-BORG contributors, <a href="{REPO_URL}" rel="noopener noreferrer">{REPO_URL}</a>, '
        f'licensed under <a href="{CC_BY_SA_URL}" rel="noopener noreferrer">CC-BY-SA-4.0</a>. '
        "Software and data: GPL-3.0-or-later; own hardware designs: CERN-OHL-S-2.0 (see LICENSING.md in the repository).</p>\n"
        "</footer>\n</body>\n</html>\n"
    )


# ---------------------------------------------------------------- build

def select_pages(pages, include_pending):
    return [p for p in pages if include_pending or p["release"] == "approved"]


def changed_since_release(page, data):
    """True for an approved page whose source bytes no longer match its sha256."""
    return page["release"] == "approved" and sha256_bytes(data) != page["sha256"]


def convert_pages(root, pages, preview):
    """The release gate and the conversion, shared by ``--out`` and ``--stage``.

    Returns one ``(page, output path, escaped body fragment, changed)`` tuple per
    page, in manifest (navigation) order. Each source is read once; the hash
    check and the fragment use the same bytes. Outside a preview, a changed
    approved source raises ReleaseError (naming every changed page) before
    anything is converted; in a preview it is marked as changed."""
    built = {p["source"]: output_path(p["source"]) for p in pages}
    data = {p["source"]: (Path(root) / p["source"]).read_bytes() for p in pages}
    changed = {p["source"] for p in pages if changed_since_release(p, data[p["source"]])}
    if changed and not preview:
        raise ReleaseError("; ".join(
            f"{src}: source changed since release (sha256 mismatch); needs a new release"
            for src in sorted(changed)))
    out = []
    for p in pages:
        try:
            text = data[p["source"]].decode("utf-8")
        except UnicodeDecodeError:
            raise BuildError(f"{p['source']}: not UTF-8")
        body = Converter(make_link_fn(p["source"], built)).convert(text)
        out.append((p, built[p["source"]], body, p["source"] in changed))
    return out


def build_into(root, pages, dest, preview):
    """Write the site into ``dest`` (an existing empty directory).
    Returns (written paths, sources changed since release; only non-empty in a preview).
    The pages come from ``convert_pages``, the same step ``--stage`` uses."""
    written, changed = [], []
    for p, rel, body, is_changed in convert_pages(root, pages, preview):
        full = Path(dest) / rel
        full.parent.mkdir(parents=True, exist_ok=True)
        full.write_text(render_page(p, body, pages, preview, is_changed), encoding="utf-8")
        written.append(rel)
        if is_changed:
            changed.append(p["source"])
    (Path(dest) / CSS_NAME).write_text(CSS, encoding="utf-8")
    (Path(dest) / MARKER).write_text("generated by tools/build_site.py (#25); not released by itself\n", encoding="utf-8")
    return written + [CSS_NAME, MARKER], sorted(changed)


# ---------------------------------------------------------------- stage

STAGE_DATA = "pages.json"
STAGE_FRAGMENTS = "fragments"
STAGE_MARKER = ".borg-stage"
STAGE_VERSION = 1


def stage_into(root, pages, dest):
    """Write the approved pages' escaped body fragments and ``pages.json`` into
    ``dest`` (an existing empty directory) for a layout renderer (ADR-0020).

    ``pages`` must hold approved pages only. The fragments come from
    ``convert_pages`` without a preview, so a changed source raises
    ReleaseError before anything is written. Returns the written paths."""
    if any(p["release"] != "approved" for p in pages):
        raise BuildError("--stage: only approved pages can be staged")
    records, written = [], []
    for nav, (p, rel, body, _changed) in enumerate(convert_pages(root, pages, preview=False)):
        data = body.encode("utf-8")
        frag = posixpath.join(STAGE_FRAGMENTS, rel)
        full = Path(dest) / frag
        full.parent.mkdir(parents=True, exist_ok=True)
        full.write_bytes(data)
        written.append(frag)
        records.append({
            "path": rel, "title": p["title"], "nav": nav, "source": p["source"],
            "sha256": p["sha256"], "approved_on": p["approved_on"], "approved_by": p["approved_by"],
            "fragment": frag, "fragment_sha256": sha256_bytes(data),
        })
    doc = {"version": STAGE_VERSION, "pages": records}
    text = json.dumps(doc, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    (Path(dest) / STAGE_DATA).write_text(text, encoding="utf-8")
    (Path(dest) / STAGE_MARKER).write_text("staged by tools/build_site.py (#25); not a site, not released by itself\n",
                                           encoding="utf-8")
    return written + [STAGE_DATA, STAGE_MARKER]


def gate(root, sources, dest):
    """Gate findings for the sources (raw text: escaping could hide a quoted
    secret) and for every file in ``dest``. No allowlist: nothing is excepted."""
    findings = []
    for src in sources:
        findings.extend(publicgate.scan_file(root, src))
    for dirpath, dirs, files in os.walk(dest):
        dirs.sort()
        for name in sorted(files):
            rel = Path(dirpath, name).relative_to(dest).as_posix()
            for f in publicgate.scan_file(dest, rel):
                f.path = "OUT/" + f.path
                findings.append(f)
    return findings


# ---------------------------------------------------------------- checks

_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*")
_LANG = re.compile(r"[A-Za-z]{2,8}(-[A-Za-z0-9]{1,8})*")
_HEADING = re.compile(r"h[1-6]")


class PageParser(HTMLParser):
    """Collects what the offline checks need from one generated page."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.lang = None
        self.ids = []
        self.headings = []      # levels in document order
        self.titles = []        # text of each <title>
        self.links = []         # (tag, href, text or None for <link>), line
        self.tables = []        # [has header row]
        self._title = None
        self._anchor = None     # [href, text parts, line]
        self._table = []        # stack: [in thead, current row tags, header seen]

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "html" and self.lang is None:
            self.lang = a.get("lang") or ""
        if a.get("id") is not None:
            self.ids.append(a["id"])
        if _HEADING.fullmatch(tag):
            self.headings.append(int(tag[1]))
        elif tag == "title":
            self._title = []
        elif tag == "a" and "href" in a:
            self._anchor = [a["href"] or "", [], self.getpos()[0]]
        elif tag == "link" and "href" in a:
            self.links.append(("link", a["href"] or "", None, self.getpos()[0]))
        elif tag == "table":
            self._table.append({"thead": False, "row": None, "header": False})
        elif self._table:
            t = self._table[-1]
            if tag == "thead":
                t["thead"] = True
            elif tag == "tr":
                t["row"] = []
            elif tag in ("th", "td") and t["row"] is not None:
                t["row"].append([tag, []])

    def handle_endtag(self, tag):
        if tag == "title" and self._title is not None:
            self.titles.append("".join(self._title))
            self._title = None
        elif tag == "a" and self._anchor is not None:
            href, text, line = self._anchor
            self.links.append(("a", href, "".join(text), line))
            self._anchor = None
        elif tag == "table" and self._table:
            self.tables.append(self._table.pop()["header"])
        elif self._table:
            t = self._table[-1]
            if tag == "thead":
                t["thead"] = False
            elif tag == "tr" and t["row"] is not None:
                row = t["row"]
                if (t["thead"] and row and all(c[0] == "th" for c in row)
                        and any("".join(c[1]).strip() for c in row)):
                    t["header"] = True
                t["row"] = None

    def handle_data(self, data):
        if self._title is not None:
            self._title.append(data)
        if self._anchor is not None:
            self._anchor[1].append(data)
        if self._table and self._table[-1]["row"]:
            self._table[-1]["row"][-1][1].append(data)


def parse_page(text):
    parser = PageParser()
    parser.feed(text)
    parser.close()
    return parser


def _page_problems(rel, doc):
    """Basic offline accessibility subset of one page (no images: no alt check)."""
    out = []
    if not doc.lang or not _LANG.fullmatch(doc.lang):
        out.append(f"{rel}: <html> has no valid lang attribute")
    if len(doc.titles) != 1 or not doc.titles[0].strip():
        out.append(f"{rel}: needs exactly one non-empty <title>")
    h1 = doc.headings.count(1)
    if h1 != 1:
        out.append(f"{rel}: needs exactly one <h1>, found {h1}")
    prev = 0
    for level in doc.headings:
        if level > prev + 1:
            out.append(f"{rel}: heading level skipped: h{prev or '-'} to h{level}")
        prev = level
    for k, has_header in enumerate(doc.tables, 1):
        if not has_header:
            out.append(f"{rel}: table {k} has no header row")
    for tag, href, text, line in doc.links:
        if tag == "a" and not text.strip():
            out.append(f"{rel}:{line}: link without text ({href or 'empty href'})")
    seen = set()
    for i in doc.ids:
        if i in seen:
            out.append(f"{rel}: duplicate id {i}")
        seen.add(i)
    return out


def _link_problem(rel, href, files, ids):
    """None if ``href`` on page ``rel`` is fine, else the problem. Never fetches."""
    head = href.split(":", 1)[0] if ":" in href else None
    if head is not None and _SCHEME.fullmatch(head):
        if head.lower() != "https":
            return f"external link must be https: {head}:"
        parts = urllib.parse.urlsplit(href)
        return None if parts.netloc else "https link without a host"
    if href.startswith("//"):
        return "protocol-relative link; external links must be https"
    path, _, frag = href.partition("#")
    if "?" in path:
        return f"internal link with a query: {href}"
    path = urllib.parse.unquote(path)
    here = posixpath.dirname(rel)
    target = posixpath.normpath(posixpath.join(here, path)) if path else rel
    if target == ".." or target.startswith("../") or target.startswith("/"):
        return f"internal link leaves the site: {href}"
    if target not in files:
        return f"internal link to a file that was not generated: {href}"
    if frag:
        if target not in ids:
            return f"fragment on a file that is not a page: {href}"
        if urllib.parse.unquote(frag) not in ids[target]:
            return f"fragment has no matching id: {href}"
    return None


def check_site(dest):
    """Offline link and accessibility checks of every generated page in ``dest``.
    Returns the list of problems (empty: all pass). Nothing is fetched."""
    dest = Path(dest)
    files, pages = set(), {}
    for dirpath, dirs, names in os.walk(dest):
        dirs.sort()
        for name in sorted(names):
            rel = Path(dirpath, name).relative_to(dest).as_posix()
            files.add(rel)
            if rel.endswith(".html"):
                pages[rel] = parse_page((dest / rel).read_text(encoding="utf-8"))
    ids = {rel: set(doc.ids) for rel, doc in pages.items()}
    problems = []
    for rel in sorted(pages):
        doc = pages[rel]
        problems.extend(_page_problems(rel, doc))
        for _tag, href, _text, line in doc.links:
            msg = _link_problem(rel, href, files, ids)
            if msg:
                problems.append(f"{rel}:{line}: {msg}")
    return problems


# ---------------------------------------------------------------- no controls

# Output files allowed on the public site, by suffix (lower case). SVG is not
# an image here: it can carry script. Anything else fails (exit 5).
ALLOWED_SUFFIXES = (".html", ".css", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".avif")
ALLOWED_NAMES = (MARKER,)  # the build marker, plain text
TEXT_SUFFIXES = (".html", ".css")

_CONTROL_PATH = r"(?:radio|tx|rx|api)(?![\w.-])"
_JS = "[\\t\\n\\r]*".join("javascript")  # browsers drop tabs and newlines inside a URL
# One rule set for the public site: (rule, pattern). Every pattern is matched
# case-insensitively against the raw text of each .html/.css output file and
# against that text decoded with html.unescape and urllib.parse.unquote until
# it no longer changes. So entity and percent-encoded variants are caught, and
# markup that a page only shows as escaped text fails as well (fail closed).
# The monitor, PTT and node control stay on the tailnet (docs/SITE.md).
NO_CONTROL_RULES = tuple((rule, re.compile(rx, re.I)) for rule, rx in (
    # Active content and controls.
    ("script", r"<\s*/?\s*script(?![\w-])"),
    ("event-handler", r"<[a-z][^>]*?[\s\"'/]on[a-z]+\s*="),
    ("javascript-url", r"(?<![\w+.-])" + _JS + r"\s*:"),
    ("control-element", r"<\s*/?\s*(?:form|input|button|textarea|select|iframe|object|embed)(?![\w-])"),
    ("meta-refresh", r"<\s*meta(?![\w-])[^>]*?http-equiv\s*=\s*[\"']?\s*refresh(?![\w-])"),
    # Monitor and control paths: root-absolute, or the path right after a URL host.
    # Relative site paths such as docs/radio/x.html do not match.
    ("control-path", r"(?:(?<![\w.~-])|//[^/\s\"'<>()]*)/" + _CONTROL_PATH),
    # The private station network.
    ("tailnet-host", r"\.ts\.net(?![\w-])"),
    ("localhost", r"(?<![\w.-])localhost(?![\w-])"),
    ("loopback", r"(?<![\w.])127\.\d{1,3}\.\d{1,3}(?:\.\d{1,3})?(?![\w.]*\d)"),
    ("websocket", r"(?<![\w+.-])wss?://"),
))
# Dotted quads are tested against these networks (built from integers, so this
# file does not carry the literals): RFC 1918 and RFC 6598 shared/CGNAT, which
# tailnets use.
_DOTTED_QUAD = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.]*\d)")
NO_CONTROL_NETWORKS = (
    ("private-address", ipaddress.IPv4Network((10 << 24, 8))),
    ("private-address", ipaddress.IPv4Network((172 << 24 | 16 << 16, 12))),
    ("private-address", ipaddress.IPv4Network((192 << 24 | 168 << 16, 16))),
    ("cgnat-address", ipaddress.IPv4Network((100 << 24 | 64 << 16, 10))),
)


def decode_fully(text, limit=16):
    """html.unescape and urllib.parse.unquote, repeated until the text is stable."""
    for _ in range(limit):
        new = urllib.parse.unquote(html.unescape(text))
        if new == text:
            return text
        text = new
    return text


def _control_findings(text):
    """Yield (rule, line) for one text view."""
    for rule, rx in NO_CONTROL_RULES:
        for m in rx.finditer(text):
            yield rule, text.count("\n", 0, m.start()) + 1
    for m in _DOTTED_QUAD.finditer(text):
        try:
            addr = ipaddress.IPv4Address(m.group(0))
        except ValueError:
            continue
        for rule, net in NO_CONTROL_NETWORKS:
            if addr in net:
                yield rule, text.count("\n", 0, m.start()) + 1


def check_no_controls(dest):
    """Reject control elements and references to the private station network in
    every output file of ``dest``. Returns ``PATH[:LINE]: rule`` strings (empty:
    all pass). The matched text is never quoted, so nothing private is printed."""
    dest = Path(dest)
    problems = []
    for dirpath, dirs, names in os.walk(dest):
        dirs.sort()
        for name in sorted(dirs + names):
            full = Path(dirpath, name)
            rel = full.relative_to(dest).as_posix()
            if full.is_symlink():
                problems.append(f"{rel}: symlink not allowed")
                continue
            if name in dirs:
                continue
            suffix = full.suffix.lower()
            if rel not in ALLOWED_NAMES and suffix not in ALLOWED_SUFFIXES:
                problems.append(f"{rel}: file type not allowed (only {', '.join(ALLOWED_SUFFIXES)})")
                continue
            if suffix not in TEXT_SUFFIXES and rel not in ALLOWED_NAMES:
                continue  # images: binary; their metadata goes through the public gate
            try:
                text = full.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                problems.append(f"{rel}: not UTF-8")
                continue
            seen = set()
            for view in (text, decode_fully(text)):
                for rule, line in _control_findings(view):
                    if (rule, line) not in seen:
                        seen.add((rule, line))
                        problems.append(f"{rel}:{line}: {rule}")
    return problems


def check_tree(dest):
    """Structure of ``dest`` before anything in it is read: no symlinks, only
    regular files and directories, only the allowed file types. Returns
    ``PATH: problem`` strings in the format of ``check_no_controls``."""
    dest = Path(dest)
    problems = []
    for dirpath, dirs, names in os.walk(dest):
        dirs.sort()
        for name in sorted(dirs + names):
            full = Path(dirpath, name)
            rel = full.relative_to(dest).as_posix()
            if full.is_symlink():
                problems.append(f"{rel}: symlink not allowed")
            elif name in dirs:
                continue
            elif not full.is_file():
                problems.append(f"{rel}: not a regular file")
            elif rel not in ALLOWED_NAMES and full.suffix.lower() not in ALLOWED_SUFFIXES:
                problems.append(f"{rel}: file type not allowed (only {', '.join(ALLOWED_SUFFIXES)})")
    return problems


def prepare_out(out, marker=MARKER, option="--out", what="site build"):
    """Refuse a non-empty DIR that is not an earlier build; remove an earlier build."""
    out = Path(out)
    if out.is_symlink() or (out.exists() and not out.is_dir()):
        raise BuildError(f"{option} {out}: not a directory")
    if out.exists():
        entries = list(out.iterdir())
        if entries and not (out / marker).is_file():
            raise BuildError(f"{option} {out}: not empty and not an earlier {what}")
        shutil.rmtree(out)


def _report(stream, problems, label, summary):
    for msg in problems:
        print(f"build_site: {label}: {msg}", file=stream)
    print(f"build_site: {len(problems)} {summary}", file=stream)


def run_checks(root, sources, dest, stream, site=True, deleted="output deleted"):
    """The output checks in their fixed order. Returns the exit code of the first
    failing stage (1 gate, 5 controls, 4 links/accessibility) or 0.

    ``site=False`` (a stage directory) runs the gate on everything and the
    control check on the fragments only; there are no pages to link-check."""
    findings = gate(root, sources, dest)
    if findings:
        # Check messages quote hrefs unmasked, so they are not printed here.
        for f in findings:
            print(f.format(), file=stream)
        print(f"build_site: {len(findings)} gate finding(s); {deleted}", file=stream)
        return 1
    # Before check_site: its messages quote hrefs, these only name the rule.
    controls = Path(dest) if site else Path(dest) / STAGE_FRAGMENTS
    problems = check_no_controls(controls)
    if problems:
        _report(stream, problems, "controls", f"control/station network finding(s); {deleted}")
        return 5
    if not site:
        return 0
    problems = check_site(dest)
    if problems:
        _report(stream, problems, "check", f"link/accessibility finding(s); {deleted}")
        return 4
    return 0


def _produce(root, out, include_pending, manifest, stream, staging):
    """``--out`` (staging=False) and ``--stage`` (staging=True): manifest, release
    gate, conversion, write into a temporary directory next to DIR, checks, rename."""
    stream = stream or sys.stderr
    root = Path(root).resolve()
    try:
        pages = select_pages(load_manifest(root, manifest), include_pending)
        if staging:
            prepare_out(out, STAGE_MARKER, "--stage", "stage")
        else:
            prepare_out(out)
    except BuildError as exc:
        print(f"build_site: {exc}", file=stream)
        return 2
    if not pages:
        what = "staged" if staging else "built"
        print(f"build_site: no approved page; nothing {what} (operator release missing)", file=stream)
        return 0
    out = Path(out).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix=".site-stage-" if staging else ".site-build-", dir=out.parent))
    changed = []
    try:
        try:
            if staging:
                stage_into(root, pages, tmp)
            else:
                changed = build_into(root, pages, tmp, include_pending)[1]
        except ReleaseError as exc:
            print(f"build_site: {exc}", file=stream)
            print(f"build_site: nothing {'staged' if staging else 'built'}; release the page again (docs/SITE.md)",
                  file=stream)
            return 3
        except BuildError as exc:
            print(f"build_site: {exc}", file=stream)
            return 2
        code = run_checks(root, [p["source"] for p in pages], tmp, stream, site=not staging)
        if code:
            return code
        tmp.rename(out)
        tmp = None
    finally:
        if tmp is not None:
            shutil.rmtree(tmp, ignore_errors=True)
    if staging:
        print(f"build_site: {len(pages)} approved page(s) staged to {out}", file=stream)
        return 0
    mode = "PREVIEW (pending pages included)" if include_pending else "approved pages only"
    for src in changed:
        print(f"build_site: PREVIEW: {src}: {CHANGED_NOTE}", file=stream)
    print(f"build_site: {len(pages)} page(s), {mode}, written to {out}", file=stream)
    return 0


def build(root, out, include_pending=False, manifest=MANIFEST, stream=None):
    """Return the exit code (0, 1, 2, 3, 4 or 5)."""
    return _produce(root, out, include_pending, manifest, stream, staging=False)


def stage(root, out, manifest=MANIFEST, stream=None):
    """``--stage DIR``: approved pages only. Return the exit code (0, 1, 2, 3 or 5)."""
    return _produce(root, out, False, manifest, stream, staging=True)


def check(dest, stream=None):
    """``--check DIR``: the output checks on an existing directory, nothing built.
    Never writes to or deletes from DIR. Return the exit code (0, 1, 2, 4 or 5)."""
    stream = stream or sys.stderr
    dest = Path(dest)
    if dest.is_symlink() or not dest.is_dir():
        print(f"build_site: --check {dest}: missing or not a directory", file=stream)
        return 2
    # Before any file is read: a symlink could point out of DIR, a FIFO would block.
    problems = check_tree(dest)
    if problems:
        _report(stream, problems, "controls", "control/station network finding(s); check failed")
        return 5
    if not any(p.suffix.lower() == ".html" for p in dest.rglob("*")):
        print(f"build_site: check: no .html page in {dest}", file=stream)
        print("build_site: 1 link/accessibility finding(s); check failed", file=stream)
        return 4
    code = run_checks(dest, [], dest, stream, site=True, deleted="check failed")
    if code == 0:
        print(f"build_site: {dest}: gate, controls and link/accessibility checks passed", file=stream)
    return code


def source_hash(root, source, manifest=MANIFEST):
    """sha256 of the exact bytes of ``source``, which must be listed in the manifest.

    Only reads: the manifest is parsed but not validated (it may be mid-edit
    during a release) and never written."""
    root = Path(root).resolve()
    try:
        doc = json.loads((root / manifest).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise BuildError(f"{manifest}: cannot read: {type(exc).__name__}")
    pages = doc.get("pages") if isinstance(doc, dict) else None
    sources = {p.get("source") for p in pages if isinstance(p, dict)} if isinstance(pages, list) else set()
    if source not in sources:
        raise BuildError(f"--hash {source}: not a source in {manifest}")
    if not _safe_source(source):
        raise BuildError(f"--hash {source}: source must be a relative .md path inside the repository")
    full = root / source
    if not full.is_file() or root not in full.resolve().parents:
        raise BuildError(f"--hash {source}: source missing or outside the repository")
    return sha256_bytes(full.read_bytes())


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--out", help="output directory (new, empty or an earlier build)")
    mode.add_argument("--hash", metavar="SOURCE",
                      help="print the sha256 of a manifest source for its release record; edits nothing")
    mode.add_argument("--stage", metavar="DIR",
                      help="write the approved pages' escaped fragments and pages.json (ADR-0020); no site")
    mode.add_argument("--check", metavar="DIR",
                      help="run the gate, the control check and the link checks on an existing DIR; builds nothing")
    ap.add_argument("--include-pending", action="store_true",
                    help="local preview only: also build pending pages, each with a PREVIEW banner")
    ap.add_argument("--root", default=str(ROOT), help="repository root (default: this checkout)")
    args = ap.parse_args(argv)
    if args.include_pending and args.out is None:
        ap.error("--include-pending needs --out")
    if args.check is not None:
        return check(args.check)
    if args.stage is not None:
        return stage(args.root, args.stage)
    if args.hash is not None:
        try:
            digest = source_hash(args.root, args.hash)
        except BuildError as exc:
            print(f"build_site: {exc}", file=sys.stderr)
            return 2
        print(f"{digest}  {args.hash}")
        return 0
    return build(args.root, args.out, args.include_pending)


if __name__ == "__main__":
    sys.exit(main())
