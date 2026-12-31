<!--
SPDX-FileCopyrightText: 2026 DH0KP-BORG contributors
SPDX-License-Identifier: CC-BY-SA-4.0
-->
# Static site build (#25)

Status: build tool only, ADR-0016 **Stage A** (development, no hardware, no RF). Nothing is published. There is no GitHub Pages workflow, no deploy step and no activation in this repository. Publishing needs an explicit operator GO (#25, sections 6 and Definition of Done 6). A successful build is not a release.

```sh
python3 tools/build_site.py --out DIR                    # approved pages only
python3 tools/build_site.py --out DIR --include-pending  # local preview only
```

Tool: `tools/build_site.py` (Python standard library only). Tests: `tests/test_build_site.py`.

## Release rule
- Only pages listed in `site/manifest.json` are built. Nothing else from the repository goes into the output.
- Each entry has `source` (a relative `.md` path inside the repository), `title` (one line, at most 80 characters) and `release`: `"pending"` or `"approved"`. No other keys are allowed.
- A normal build contains only `approved` pages. Every entry starts as `pending`. Setting an entry to `approved` is the operator's release of that page, made in a reviewed PR. Per #25 section 5 a changed source needs a new release. The tool does not detect this (it keeps no hash of the released text), so it stays a review step for every PR that changes an approved page.
- With no approved page, the build writes nothing and says so (exit 0).
- `--include-pending` is for a local preview only. It also builds the pending pages and puts a visible `PREVIEW — not released` banner and `noindex` on every page. Never publish a preview.

## Fail closed
- Exit 2: the manifest is missing, not valid JSON or not valid (unknown key, bad release value, absolute path, `..`, not `.md`, duplicate, missing source, a symlink out of the repository), or `--out` is a non-empty directory that is not an earlier build (marker file `.borg-site`). Such a directory is left untouched.
- The site is written to a staging directory next to `--out`. Then the public gate (`borg.publicgate`, docs/PUBLIC_GATE.md) scans every source page as raw text and every output file. Escaping turns quotes into `&quot;`, so the raw source is scanned as well. The repository allowlist is not applied: the build has no exceptions.
- Exit 1: any finding. The findings are printed masked, the staging directory is deleted and nothing is left at `--out`. An earlier build at `--out` is removed before the new build starts, so after a failure there is no stale site either.
- Exit 0: the staging directory is renamed to `--out`.

## Output
- `README.md` becomes `index.html`; any other `X.md` becomes `X.html` at the same path. Each page gets a navigation bar (manifest order), one shared `style.css` (light and dark mode, readable on a phone) and a footer with the project motto and the licence note (documentation CC-BY-SA-4.0 with attribution, software and data GPL-3.0-or-later, hardware CERN-OHL-S-2.0, see LICENSING.md).
- No scripts, no images, no external assets, no tracking. Each page sets a Content Security Policy that allows only the local stylesheet.

## Markdown subset
Headings (with anchor ids), paragraphs, nested bullet and numbered lists, tables with alignment, fenced and inline code, bold, italic, strikethrough, block quotes, rules and links.
- All text from the source is HTML-escaped. Raw HTML shows as text. HTML comments (the SPDX headers) are dropped.
- Links: `#anchor` and `http(s)://` links stay. A relative link to a page of the same build is rewritten to its `.html` page (with its fragment). Every other link (other repository files, pending pages in a normal build, `mailto:`, `javascript:` and other schemes) becomes plain text.
- Images are never embedded; only their alt text is shown. Photos need the separate review of #25 section 5.

## Not covered here
Astro, DE/EN pages, journal, device profiles, GitHub status snapshot, link check, accessibility checks, the editorial workflow, the per-page release record and the Pages deploy path (#25 sections 2, 3, 4 and 6) are still open. The gate does not replace the human privacy and rights review.
